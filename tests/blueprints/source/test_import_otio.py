import os
import tempfile
from io import BytesIO
from unittest.mock import patch

from tests.base import ApiDBTestCase
from zou.app.models.task import Task
from zou.app.services import index_service, projects_service, shots_service

# (name, nb_frames, frame_in, frame_out) of the first two cuts both edl
# fixtures describe.
FIRST_TWO_CUTS = [("sc010", 130, 0, 129), ("sc020", 73, 130, 202)]


class ImportOTIOEdlTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project(name="TestProject")
        self.project.update({"fps": "25"})

    def set_fps(self, fps):
        # The project is memoized: drop it so the next import reads the fps.
        self.project.update({"fps": fps})
        projects_service.clear_project_cache(str(self.project.id))

    def import_edl(self, edl_filename, code=201):
        path = f"/import/otio/projects/{self.project.id}"
        file_path = self.get_fixture_file_path(
            os.path.join("edl", edl_filename)
        )
        return self.upload_file(path, file_path, code)

    def imported_cuts(self):
        """
        The imported shots as (name, nb_frames, frame_in, frame_out), in
        timeline order.
        """
        shots = sorted(
            shots_service.get_shots(), key=lambda s: s["data"]["frame_in"]
        )
        return [
            (
                shot["name"],
                shot["nb_frames"],
                shot["data"]["frame_in"],
                shot["data"]["frame_out"],
            )
            for shot in shots
        ]

    def test_import_edl_no_offset(self):
        self.import_edl("no_offset.edl")

        self.assertEqual(len(shots_service.get_sequences()), 2)
        self.assertEqual(self.imported_cuts()[:2], FIRST_TWO_CUTS)

    def test_a_timecode_offset_is_rebased_to_zero(self):
        """
        tc_offset.edl holds the same cuts, starting at a timecode that is
        not zero. The importer rebases them, so the shots come out with the
        same frame numbers as the offset free file.
        """
        self.import_edl("tc_offset.edl")

        self.assertEqual(len(shots_service.get_sequences()), 2)
        self.assertEqual(self.imported_cuts()[:2], FIRST_TWO_CUTS)

    def test_import_edl_creates_sequences(self):
        self.import_edl("tc_offset.edl")

        sequences = shots_service.get_sequences()
        sequence_names = {s["name"] for s in sequences}
        self.assertEqual(sequence_names, {"SQ010", "SQ020"})

    def test_import_edl_at_29_97_fps(self):
        """
        A production at 30000/1001 fps stores 29.97, a rate OTIO refuses to
        read timecodes at: every edl import of such a production answered a
        400. Non-drop-frame timecodes count 30 frames a second at that rate:
        the first cut lasts 00:00:05:10, that is 5 * 30 + 10 frames.
        """
        self.set_fps("29.97")
        self.import_edl("ntsc.edl")

        self.assertEqual(
            self.imported_cuts(),
            [("sc010", 160, 0, 159), ("sc020", 72, 160, 231)],
        )

    def test_import_edl_at_59_94_fps(self):
        # The same cuts at 60000/1001 fps count 60 frames a second.
        self.set_fps("59.94")
        self.import_edl("ntsc.edl")

        self.assertEqual(
            self.imported_cuts(),
            [("sc010", 310, 0, 309), ("sc020", 132, 310, 441)],
        )

    def test_import_edl_at_23_976_fps(self):
        # The same cuts at 24000/1001 fps count 24 frames a second.
        for fps in ("23.976", "23.98"):
            with self.subTest(fps=fps):
                self.set_fps(fps)
                self.import_edl("ntsc.edl")

                self.assertEqual(
                    self.imported_cuts(),
                    [("sc010", 130, 0, 129), ("sc020", 60, 130, 189)],
                )

    def test_import_edl_reads_drop_frame_timecodes_at_29_97_fps(self):
        """
        Drop-frame timecodes exist at the exact NTSC rate only: OTIO refuses
        them at 30 fps. 00:01:00;02 is the frame 1800, since the frame
        numbers 00:01:00;00 and 00:01:00;01 are skipped.
        """
        self.set_fps("29.97")
        self.import_edl("df.edl")

        self.assertEqual(
            self.imported_cuts(),
            [("sc010", 1800, 0, 1799), ("sc020", 300, 1800, 2099)],
        )

    def test_import_edl_reads_drop_frame_timecodes_at_59_94_fps(self):
        # At 60000/1001 fps, 00:01:00;04 is the frame 3600: the minute skips
        # 4 frame numbers.
        self.set_fps("59.94")
        self.import_edl("df_59_94.edl")

        self.assertEqual(
            self.imported_cuts(),
            [("sc010", 3600, 0, 3599), ("sc020", 600, 3600, 4199)],
        )

    def test_import_edl_refuses_drop_frame_without_semicolons(self):
        """
        OTIO skips the FCM line and reads a drop-frame timecode written with
        ':' as non-drop-frame, 18 frames off every 10 minutes at 29.97 fps:
        the import refuses such a file rather than store wrong frames. OTIO
        reads an indented FCM line as well.
        """
        with open(
            self.get_fixture_file_path(os.path.join("edl", "df_colon.edl"))
        ) as edl_file:
            indented_edl = edl_file.read().replace("FCM:", "  FCM:")
        for fps in ("29.97", "59.94"):
            self.set_fps(fps)
            with self.subTest(fps=fps):
                result = self.import_edl("df_colon.edl", 400)
                self.assertIn("drop frame", result["message"])
            with self.subTest(fps=fps, fcm="indented"):
                result = self._upload_content(".edl", indented_edl)
                self.assertIn("drop frame", result["message"])

        self.assertEqual(shots_service.get_shots(), [])

    def test_import_edl_refuses_a_rate_far_from_every_timecode_rate(self):
        # Reading the edl at the nearest timecode rate, 24000/1001 fps for
        # 20, 30000/1001 for 29.9 and 60 fps for 120, would store frames
        # counted at another rate. A drop-frame edl is refused for that
        # rate too, not for its separators.
        for fps in ("20", "29.9", "120"):
            self.set_fps(fps)
            for edl_filename in ("ntsc.edl", "df_colon.edl"):
                with self.subTest(fps=fps, edl=edl_filename):
                    result = self.import_edl(edl_filename, 400)

                    self.assertIn(
                        "Failed to parse OTIO file", result["message"]
                    )
                    self.assertNotIn("drop frame", result["message"])
                    self.assertEqual(shots_service.get_shots(), [])

    def _upload_content(self, suffix, content, code=400):
        path = f"/import/otio/projects/{self.project.id}"
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=suffix, delete=False
        ) as bad_file:
            bad_file.write(content)
        try:
            return self.upload_file(path, bad_file.name, code)
        finally:
            os.remove(bad_file.name)

    def test_import_unsupported_file_type(self):
        # A file OTIO has no adapter for (e.g. a csv) is a user error: clean
        # 400 with an explicit message, not a logged server error.
        result = self._upload_content(".csv", "shot;frame_in;frame_out\n")
        self.assertIn("Unsupported file type '.csv'", result["message"])
        self.assertIn("edl", result["message"])

    def test_a_nameless_clip_is_named_after_its_media_reference(self):
        """
        EDL and XML exports often leave the clip name empty and only fill
        the media reference. Deriving the name from it used to unpack a
        string into two variables and fail the whole import. The media
        follows the default naming convention, as every clip must.
        """
        import opentimelineio as otio

        clip = otio.schema.Clip(
            name="",
            media_reference=otio.schema.ExternalReference(
                target_url="/renders/TestProject_SQ010-sc010.mov"
            ),
            source_range=otio.opentime.TimeRange(
                otio.opentime.RationalTime(0, 25),
                otio.opentime.RationalTime(10, 25),
            ),
        )
        clip.media_reference.name = "TestProject_SQ010-sc010.mov"
        track = otio.schema.Track(kind=otio.schema.TrackKind.Video)
        track.append(clip)
        timeline = otio.schema.Timeline(name="cut")
        timeline.tracks.append(track)

        path = f"/import/otio/projects/{self.project.id}"
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".otio", delete=False
        ) as otio_file:
            otio_file.write(otio.adapters.write_to_string(timeline))
        try:
            self.upload_file(path, otio_file.name)
        finally:
            os.remove(otio_file.name)

        self.assertEqual(
            [shot["name"] for shot in shots_service.get_shots()], ["sc010"]
        )

    def test_a_clip_present_twice_creates_one_shot_and_one_task(self):
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        projects_service.create_project_task_type_link(
            self.project.id, self.task_type_animation.id, 1
        )
        result = self._upload_content(
            ".edl",
            "TITLE: cut\n"
            "001 AX V C 00:00:00:00 00:00:01:00 00:00:00:00 00:00:01:00\n"
            "* FROM CLIP NAME: TestProject_SQ010-sc010.mov\n"
            "002 AX V C 00:00:00:00 00:00:01:00 00:00:01:00 00:00:02:00\n"
            "* FROM CLIP NAME: TestProject_SQ010-sc010.mov\n",
            201,
        )
        self.assertEqual(len(result["created_shots"]), 1)
        self.assertEqual(Task.query.count(), 1)

    def test_import_unparseable_file(self):
        result = self._upload_content(".edl", "this is not an edl\n")
        self.assertIn("Failed to parse OTIO file", result["message"])

    def test_import_ignores_uploaded_file_name(self):
        # The temporary file is named from a uuid, so an uploaded name
        # holding an absolute path (or a "../" prefix) leaves the file it
        # points at alone.
        path = f"/import/otio/projects/{self.project.id}"
        with tempfile.TemporaryDirectory() as target_dir:
            canary_path = os.path.join(target_dir, "canary.edl")
            with open(canary_path, "w") as canary:
                canary.write("keep me")

            response = self.app.post(
                path,
                data={"file": (BytesIO(b"not an edl\n"), canary_path)},
                headers=self.base_headers,
            )
            self.assertEqual(response.status_code, 400)

            self.assertTrue(os.path.exists(canary_path))
            with open(canary_path) as canary:
                self.assertEqual(canary.read(), "keep me")

    def test_a_shot_without_sequence_does_not_stop_the_import(self):
        self.generate_fixture_asset_type()
        self.generate_fixture_sequence()
        self.generate_fixture_shot("ORPHAN")
        self.shot.update({"parent_id": None})
        self.import_edl("no_offset.edl")

    def test_import_edl_updates_existing_shots(self):
        self.import_edl("no_offset.edl")
        shots = shots_service.get_shots()
        self.assertEqual(len(shots), 3)

        self.import_edl("no_offset.edl")
        shots = shots_service.get_shots()
        self.assertEqual(len(shots), 3)

    def test_import_edl_into_an_episode(self):
        """
        The episode variant of the route. A series cuts one edl per episode,
        and the sequences it creates have to hang from that episode instead
        of from the production root.
        """
        self.project.update({"production_type": "tvshow"})
        # generate_fixture_episode calls generate_fixture_project, which
        # repoints self.project at Cosmos Landromat since this class named
        # its own: hold the production under test in a local.
        project_id = str(self.project.id)
        episode = self.generate_fixture_episode("E01", project_id)
        path = f"/import/otio/projects/{project_id}/episodes/{episode.id}"
        # The episode route defaults to a four part convention that carries
        # the episode name. The fixture edl names clips with three, so the
        # convention travels with the upload.
        self.upload_file(
            path,
            self.get_fixture_file_path(os.path.join("edl", "no_offset.edl")),
            extra_fields={
                "naming_convention": (
                    "${project_name}_${sequence_name}-${shot_name}"
                )
            },
        )

        sequences = shots_service.get_sequences()
        self.assertEqual(len(sequences), 2)
        self.assertEqual(
            {sequence["parent_id"] for sequence in sequences},
            {str(episode.id)},
        )

    def test_the_naming_convention_is_not_a_regular_expression(self):
        result = self.upload_file(
            f"/import/otio/projects/{self.project.id}",
            self.get_fixture_file_path(os.path.join("edl", "no_offset.edl")),
            code=400,
            extra_fields={
                "naming_convention": ".*${sequence_name}-${shot_name}"
            },
        )
        self.assertIn("No matched value", result["message"])
        self.assertEqual(shots_service.get_shots(), [])

    def test_import_edl_refuses_an_episode_of_another_project(self):
        """
        The episode route must not import into the episode of another
        production: the import would change the frames of its shots.
        """
        self.project.update({"production_type": "tvshow"})
        project_id = str(self.project.id)
        # generate_fixture_episode creates and selects another project.
        other_episode = self.generate_fixture_episode("E01")
        sequence = self.generate_fixture_sequence(
            "SQ010", episode_id=other_episode.id
        )
        shot = self.generate_fixture_shot("sc010", sequence_id=sequence.id)
        path = (
            f"/import/otio/projects/{project_id}/episodes/{other_episode.id}"
        )
        self.upload_file(
            path,
            self.get_fixture_file_path(os.path.join("edl", "no_offset.edl")),
            code=400,
            extra_fields={
                "naming_convention": (
                    "${project_name}_${sequence_name}-${shot_name}"
                )
            },
        )

        other_shot = shots_service.get_shot(str(shot.id))
        self.assertEqual(other_shot["nb_frames"], 0)
        self.assertEqual(other_shot["data"]["frame_out"], 100)
        self.assertEqual(
            len(shots_service.get_sequences_for_episode(other_episode.id)), 1
        )

    def test_import_edl_needs_a_manager_of_the_project(self):
        """
        The import rewrites the frames of the shots: a manager of another
        production and a supervisor of this one are refused.
        """
        self.generate_fixture_user_manager()
        supervisor = self.generate_fixture_user_supervisor()
        projects_service.add_team_member(self.project.id, supervisor["id"])
        for role, log_in in [
            ("manager", self.log_in_manager),
            ("supervisor", self.log_in_supervisor),
        ]:
            with self.subTest(role=role):
                log_in()
                self.import_edl("no_offset.edl", 403)
                self.assertEqual(shots_service.get_shots(), [])

    def test_import_edl_indexes_the_shots_in_one_call(self):
        # Waiting on the indexer for every clip made a long timeline last
        # longer than Kitsu waited for its answer.
        with patch.object(index_service, "index_shot") as index_shot:
            with patch.object(
                index_service, "remove_shot_index"
            ) as remove_shot_index:
                with patch.object(index_service, "index_shots") as index_shots:
                    self.import_edl("no_offset.edl")
                    self.import_edl("no_offset.edl")

        index_shot.assert_not_called()
        remove_shot_index.assert_not_called()
        shot_ids = {shot["id"] for shot in shots_service.get_shots()}
        self.assertEqual(len(shot_ids), 3)
        self.assertEqual(index_shots.call_count, 2)
        for call in index_shots.call_args_list:
            self.assertEqual({str(id) for id in call.args[0]}, shot_ids)

    def test_import_edl_indexes_the_shots_saved_before_a_failure(self):
        # The third clip does not follow the naming convention.
        path = f"/import/otio/projects/{self.project.id}"
        file_path = self.get_fixture_file_path(
            os.path.join("edl", "unmatched_clip.edl")
        )
        with patch.object(index_service, "index_shots") as index_shots:
            self.upload_file(path, file_path, 400)

        shot_ids = {shot["id"] for shot in shots_service.get_shots()}
        self.assertEqual(len(shot_ids), 2)
        index_shots.assert_called_once()
        self.assertEqual(
            {str(id) for id in index_shots.call_args.args[0]}, shot_ids
        )

    def test_import_edl_creates_the_tasks_of_clips_before_a_failure(self):
        # The tasks were created once the whole timeline was imported: a
        # failing clip left the shots saved before it without them, and a
        # new import does not create them.
        self.generate_fixture_task_type()
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_layout.id
        )
        path = f"/import/otio/projects/{self.project.id}"
        file_path = self.get_fixture_file_path(
            os.path.join("edl", "unmatched_clip.edl")
        )
        self.upload_file(path, file_path, 400)

        shot_ids = {shot["id"] for shot in shots_service.get_shots()}
        self.assertEqual(len(shot_ids), 2)
        self.assertEqual(
            {
                (str(task.entity_id), str(task.task_type_id))
                for task in Task.query.all()
            },
            {(shot_id, str(self.task_type_layout.id)) for shot_id in shot_ids},
        )
