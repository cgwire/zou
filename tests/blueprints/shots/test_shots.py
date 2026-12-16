from freezegun import freeze_time

from tests.base import ApiDBTestCase
from zou.app.models.entity import Entity
from zou.app.services import (
    concepts_service,
    projects_service,
    shots_service,
    tasks_service,
)
from zou.app.utils import date_helpers


class ShotTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.project_id = str(self.project.id)
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot("SH01")
        self.shot_dict = self.shot.serialize(obj_type="Shot")
        self.shot_dict["project_name"] = self.project.name
        self.shot_dict["sequence_name"] = self.sequence.name
        self.serialized_shot = self.shot.serialize(obj_type="Shot")
        self.shot_id = str(self.shot.id)
        self.shot_01 = self.shot
        self.serialized_sequence = self.sequence.serialize(obj_type="Sequence")
        self.serialized_episode = self.episode.serialize(obj_type="Episode")
        self.serialized_project = self.project.serialize()

        shot_02 = self.generate_fixture_shot("SH02")
        self.shot_02 = shot_02
        self.shot_02_id = str(shot_02.id)
        self.shot_03 = self.generate_fixture_shot("SH03")
        self.generate_fixture_asset()

    def test_get_shots(self):
        shots = self.get("data/shots/all")
        self.assertEqual(len(shots), 3)
        self.assertEqual(shots[0]["id"], self.shot_dict["id"])
        self.assertEqual(shots[0]["project_name"], self.project.name)
        self.assertEqual(shots[0]["sequence_name"], self.sequence.name)

    def test_remove_shot(self):
        self.generate_fixture_asset()
        path = f"data/shots/{self.shot.id}"
        shots = shots_service.get_shots()
        self.assertEqual(len(shots), 3)
        self.delete(path)
        shots = shots_service.get_shots()
        self.assertEqual(len(shots), 2)

    def test_get_shot(self):
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_department()
        self.generate_fixture_task_status()
        self.generate_fixture_task_type()
        self.generate_fixture_shot_task()

        shot = self.get(f"data/shots/{self.shot.id}")

        expected = {
            "id": str(self.shot.id),
            "name": self.shot.name,
            "sequence_name": self.serialized_sequence["name"],
            "sequence_id": self.serialized_sequence["id"],
            "episode_name": self.serialized_episode["name"],
            "episode_id": self.serialized_episode["id"],
            "project_name": self.serialized_project["name"],
        }
        self.assertEqual({key: shot[key] for key in expected}, expected)
        self.assertEqual(len(shot["tasks"]), 1)

    def test_get_shot_with_invalid_id(self):
        self.get_404("data/shots/undefined")

    def test_get_shot_by_name(self):
        shots = self.get(f"data/shots/all?name={self.shot.name.lower()}")
        self.assertEqual(shots[0]["id"], str(self.shot.id))

    def test_get_shot_by_name_with_vendor(self):
        shot_name = self.shot.name.lower()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_department()
        self.generate_fixture_task_status()
        self.generate_fixture_task_type()
        self.generate_fixture_shot_task()
        self.generate_fixture_user_vendor()
        sequence_id = str(self.sequence.id)
        project_id = str(self.shot_task.project_id)
        task_id = str(self.shot_task.id)
        shot_id = str(self.shot.id)
        vendor_id = str(self.user_vendor["id"])
        self.log_in_vendor()
        self.get(f"data/shots?sequence_id={sequence_id}&name={shot_name}", 403)
        projects_service.add_team_member(project_id, vendor_id)
        shots = self.get(
            f"data/shots?sequence_id={sequence_id}&name={shot_name}"
        )
        self.assertEqual(shots, [])
        tasks_service.assign_task(task_id, vendor_id)
        shots = self.get(
            f"data/shots?sequence_id={sequence_id}&name={shot_name}"
        )
        self.assertEqual(shots[0]["id"], shot_id)

    def test_remove_shot_with_tasks(self):
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_department()
        self.generate_fixture_task_status()
        self.generate_fixture_task_type()
        self.generate_fixture_shot_task()

        path = f"data/shots/{self.shot.id}"
        self.delete(path)
        shots = shots_service.get_shots()
        self.assertEqual(len(shots), 3)
        self.assertEqual(shots[2]["canceled"], True)

    def test_create_shot(self):
        shot_name = "NSH01"
        project_id = str(self.project.id)
        sequence_id = str(self.sequence.id)
        data = {
            "name": shot_name,
            "sequence_id": sequence_id,
            "data": {"frame_in": 10, "frame_out": 20},
        }
        shot = self.post(f"data/projects/{project_id}/shots", data)
        shot = self.get(f"data/shots/{shot['id']}")
        self.assertEqual(shot["name"], shot_name)
        self.assertEqual(shot["sequence_id"], sequence_id)
        self.assertDictEqual(shot["data"], data["data"])

    def test_get_shots_for_project(self):
        self.generate_fixture_sequence_standard()
        self.generate_fixture_shot_standard("SH01")
        self.generate_fixture_shot_standard("SH02")
        shots = self.get(f"data/projects/{self.project.id}/shots")
        self.assertEqual(len(shots), 3)
        self.assertEqual(shots[0]["id"], self.serialized_shot["id"])

    def test_get_shots_for_project_404(self):
        self.get("data/projects/unknown/shots", 404)

    def test_get_shots_by_project_and_name(self):
        self.get("data/shots/all?project_id=undefined&name=SH01", 400)
        shots = self.get(
            f"data/shots/all?project_id={self.project_id}&name=SH02"
        )
        self.assertEqual(shots[0]["id"], str(self.shot_02_id))

        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        shots = self.get(
            f"data/shots/all?project_id={self.project_id}&name=SH01", 403
        )

    def test_set_frames_from_task_type_previews(self):
        self.generate_fixture_department()
        self.generate_fixture_task_status()
        self.generate_fixture_task_type()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        project_id = str(self.project.id)
        task_type = self.task_type_animation
        task_type_id = str(task_type.id)
        self.shot = self.shot_01
        self.shot_02.delete()
        self.shot_03.delete()

        (
            episode_01,
            episode_02,
            sequence_01,
            sequence_02,
            shot_01,
            shot_02,
            shot_03,
            shot_e201,
            task_shot_01,
            task_shot_02,
            task_shot_03,
            task_shot_e201,
            preview_01,
            preview_02,
            preview_03,
            preview_e201,
        ) = self.generate_fixture_shot_tasks_and_previews(task_type_id)

        self.post(
            f'actions/projects/{"wrong-id"}/task-types/{task_type_id}/set-shot-nb-frames?episode_id={str(episode_01.id)}',
            {},
            400,
        )
        self.post(
            f'actions/projects/{project_id}/task-types/{"wrong-id"}/set-shot-nb-frames?episode_id={str(episode_01.id)}',
            {},
            400,
        )

        self.post(
            f'actions/projects/{project_id}/task-types/{task_type_id}/set-shot-nb-frames?episode_id={"wrong-id"}',
            {},
            400,
        )
        self.post(
            f"actions/projects/{project_id}/task-types/{task_type_id}/set-shot-nb-frames?episode_id={str(episode_01.id)}",
            {},
            200,
        )
        shot_01 = shots_service.get_shot(shot_01.id)
        shot_02 = shots_service.get_shot(shot_02.id)
        shot_03 = shots_service.get_shot(shot_03.id)
        shot_e201 = shots_service.get_shot(shot_e201.id)
        self.assertEqual(shot_01["nb_frames"], 750)
        self.assertEqual(shot_02["nb_frames"], 500)
        self.assertEqual(shot_03["nb_frames"], 250)
        self.assertEqual(shot_e201["nb_frames"], 0)

        self.post(
            f"actions/projects/{project_id}/task-types/{task_type_id}/set-shot-nb-frames?episode_id=",
            {},
            200,
        )
        shot_e201 = shots_service.get_shot(shot_e201["id"])
        self.assertEqual(shot_e201["nb_frames"], 1000)

    def _freeze_time(self):
        # From the current second on: an earlier time would put the token of
        # the logged in user in the future. For the same reason, a token
        # issued within the block cannot be used after it.
        return freeze_time(
            date_helpers.get_utc_now_datetime().replace(microsecond=0)
        )

    def _update_shot(self, data, shot_id=None):
        self.put(f"data/entities/{shot_id or self.shot_id}", data)

    def _set_frame_out(self, frame_out, shot_id=None):
        self._update_shot({"data": {"frame_out": frame_out}}, shot_id)

    def _get_versions(self, shot_id=None):
        return self.get(f"data/shots/{shot_id or self.shot_id}/versions")

    def _get_frame_outs(self, shot_id=None):
        return [
            version["data"]["frame_out"]
            for version in self._get_versions(shot_id)
        ]

    def _get_names_and_frame_outs(self):
        return [
            (version["name"], version["data"]["frame_out"])
            for version in self._get_versions()
        ]

    def test_a_shot_cannot_take_the_name_of_another_one(self):
        self.generate_fixture_shot("Taken")
        self.spare_fixtures_from_rollbacks()
        self.put(f"data/shots/{self.shot_id}", {"name": "Taken"}, 400)

    def test_update_shot_checks_the_typed_columns(self):
        # The body used to reach the model as is: a frame count that is not
        # a number failed on the database, as a 500.
        self.put(f"data/shots/{self.shot_id}", {"nb_frames": "abc"}, 400)
        self.put(f"data/shots/{self.shot_id}", {"name": ""}, 400)
        # Other columns of the entity still pass through.
        shot = self.put(
            f"data/shots/{self.shot_id}",
            {"nb_frames": "12", "description": "A shot", "id": "ignored"},
        )
        self.assertEqual(shot["nb_frames"], 12)
        self.assertEqual(shot["description"], "A shot")
        self.assertEqual(shot["id"], self.shot_id)

    def test_update_shot_refuses_concept_links_of_a_bad_shape(self):
        # The route lets the other columns of the entity through, so a bad
        # value reached the model: it emptied the links, or answered a 500.
        concept = concepts_service.create_concept(self.project_id, "Concept")
        self.put(
            f"data/shots/{self.shot_id}",
            {"entity_concept_links": [concept["id"]]},
        )
        self.spare_fixtures_from_rollbacks()
        for value in ("", {}, {concept["id"]: 1}, [{"id": None}], [5]):
            with self.subTest(value=value):
                result = self.put(
                    f"data/shots/{self.shot_id}",
                    {"entity_concept_links": value},
                    400,
                )
                self.assertIn("entity_concept_links", result["message"])
                shot = Entity.get(self.shot_id)
                self.assertEqual(
                    [str(link.id) for link in shot.entity_concept_links],
                    [concept["id"]],
                )

    def test_update_shot_frame_out_saves_a_version(self):
        self._set_frame_out(120)
        versions = self._get_versions()
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["entity_id"], self.shot_id)
        self.assertEqual(versions[0]["person_id"], self.user["id"])
        self.assertEqual(versions[0]["name"], "SH01")
        self.assertEqual(
            versions[0]["data"], {"fps": 25, "frame_in": 0, "frame_out": 120}
        )

    def test_update_shot_frame_in_saves_a_version(self):
        self._update_shot({"data": {"frame_in": 10}})
        versions = self._get_versions()
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["data"]["frame_in"], 10)

    def test_update_shot_name_saves_a_version(self):
        self._update_shot({"name": "SH01B"})
        versions = self._get_versions()
        self.assertEqual(len(versions), 1)
        # A version keeps the name the shot had before the change.
        self.assertEqual(versions[0]["name"], "SH01")

    def test_update_shot_description_saves_no_version(self):
        self._update_shot({"description": "Reviewed"})
        self.assertEqual(self._get_versions(), [])

    def test_update_shot_metadata_saves_no_version(self):
        self._update_shot({"data": {"fps": 24}})
        self.assertEqual(self._get_versions(), [])

    def test_update_shot_same_frame_out_saves_no_version(self):
        self._set_frame_out(100)
        self.assertEqual(self._get_versions(), [])

    def test_update_shot_frames_twice_within_a_minute_updates_the_version(
        self,
    ):
        with self._freeze_time() as frozen_time:
            self._set_frame_out(120)
            first = self._get_versions()[0]
            frozen_time.tick(30)
            self._set_frame_out(130)
        versions = self._get_versions()
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["id"], first["id"])
        # The version keeps the date of the first change of the burst.
        self.assertEqual(versions[0]["created_at"], first["created_at"])
        self.assertEqual(versions[0]["data"]["frame_out"], 130)

    def test_update_shot_frame_in_then_frame_out_saves_one_version(self):
        with self._freeze_time() as frozen_time:
            self._update_shot({"data": {"frame_in": 10}})
            frozen_time.tick(5)
            self._set_frame_out(120)
        versions = self._get_versions()
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["data"]["frame_in"], 10)
        self.assertEqual(versions[0]["data"]["frame_out"], 120)

    def test_update_shot_frames_a_minute_after_the_version_updates_it(self):
        with self._freeze_time() as frozen_time:
            self._set_frame_out(120)
            frozen_time.tick(60)
            self._set_frame_out(130)
        self.assertEqual(self._get_frame_outs(), [130])

    def test_update_shot_frames_later_than_a_minute_saves_a_version(self):
        with self._freeze_time() as frozen_time:
            self._set_frame_out(120)
            frozen_time.tick(61)
            self._set_frame_out(130)
        self.assertEqual(self._get_frame_outs(), [130, 120])

    def test_update_shot_frames_in_a_slow_burst_updates_the_version(self):
        # The minute runs from the last change folded into the version.
        with self._freeze_time() as frozen_time:
            for frame_out in [110, 120, 130]:
                self._set_frame_out(frame_out)
                frozen_time.tick(50)
        self.assertEqual(self._get_frame_outs(), [130])

    def test_update_shot_frames_for_over_five_minutes_saves_a_version(self):
        with self._freeze_time() as frozen_time:
            for frame_out in range(101, 109):
                self._set_frame_out(frame_out)
                frozen_time.tick(50)
        # 107 is set 300 s after the first change, 108 at 350 s.
        self.assertEqual(self._get_frame_outs(), [108, 107])

    def test_update_shot_frames_updates_the_last_version_only(self):
        with self._freeze_time() as frozen_time:
            self._set_frame_out(110)
            frozen_time.tick(120)
            self._set_frame_out(120)
            frozen_time.tick(10)
            self._set_frame_out(130)
        self.assertEqual(self._get_frame_outs(), [130, 110])

    def test_update_shot_frames_after_another_edit_saves_a_version(self):
        # The window runs from the last version, not from the last update:
        # an update that recorded nothing does not extend it.
        with self._freeze_time() as frozen_time:
            self._set_frame_out(120)
            frozen_time.tick(120)
            self._update_shot({"description": "Reviewed"})
            frozen_time.tick(10)
            self._set_frame_out(130)
        self.assertEqual(self._get_frame_outs(), [130, 120])

    def test_update_shot_frames_after_a_rename_saves_a_version(self):
        # Folding would pair the name from before the rename with the new
        # range: the shot never had them together.
        with self._freeze_time() as frozen_time:
            self._update_shot({"name": "SH01B"})
            frozen_time.tick(10)
            self._set_frame_out(120)
        self.assertEqual(
            self._get_names_and_frame_outs(),
            [("SH01B", 120), ("SH01", 100)],
        )

    def test_update_shot_name_and_frames_after_a_rename_saves_a_version(
        self,
    ):
        # The edit form sends the name and the frames together. As the change
        # sets the frame range, the version must hold the name the shot had
        # before it, SH01B, but it holds the one from before the first
        # rename.
        with self._freeze_time() as frozen_time:
            self._update_shot({"name": "SH01B"})
            frozen_time.tick(10)
            self._update_shot({"name": "SH01C", "data": {"frame_out": 120}})
        self.assertEqual(
            self._get_names_and_frame_outs(),
            [("SH01B", 120), ("SH01", 100)],
        )

    def test_update_shot_name_twice_within_a_minute_updates_the_version(
        self,
    ):
        # A typo fixed right away stays out of the history.
        with self._freeze_time() as frozen_time:
            self._update_shot({"name": "SH0B"})
            frozen_time.tick(10)
            self._update_shot({"name": "SH01B"})
        self.assertEqual(self._get_names_and_frame_outs(), [("SH01", 100)])

    def test_update_shot_name_after_frames_updates_the_version(self):
        # The version already holds the shot as it was before the rename,
        # but not its new name: the next frame change is a new version.
        with self._freeze_time() as frozen_time:
            self._set_frame_out(120)
            frozen_time.tick(10)
            self._update_shot({"name": "SH01B"})
            self.assertEqual(self._get_names_and_frame_outs(), [("SH01", 120)])
            frozen_time.tick(10)
            self._set_frame_out(130)
        self.assertEqual(
            self._get_names_and_frame_outs(),
            [("SH01B", 130), ("SH01", 120)],
        )

    def test_update_shot_frames_after_an_unversioned_change_saves_a_version(
        self,
    ):
        # PUT data/shots/<id> and the OTIO import go through update_shot,
        # which records no version: its change must not land in the last one.
        with self._freeze_time() as frozen_time:
            self._set_frame_out(120)
            frozen_time.tick(10)
            shots_service.update_shot(
                self.shot_id,
                {"data": {"fps": 25, "frame_in": 10, "frame_out": 120}},
            )
            frozen_time.tick(10)
            self._set_frame_out(130)
        versions = self._get_versions()
        self.assertEqual(
            [
                (v["data"]["frame_in"], v["data"]["frame_out"])
                for v in versions
            ],
            [(10, 130), (0, 120)],
        )

    def test_update_shot_frames_compares_the_values_left_alone_only(self):
        # A keystroke whose request read the shot before the previous one
        # was saved sees another frame out than the version: it still folds.
        with self._freeze_time() as frozen_time:
            self._set_frame_out(120)
            frozen_time.tick(10)
            shots_service.update_shot(
                self.shot_id,
                {"data": {"fps": 25, "frame_in": 0, "frame_out": 125}},
            )
            frozen_time.tick(10)
            self._set_frame_out(130)
        self.assertEqual(self._get_frame_outs(), [130])

    def test_update_shot_frames_by_another_person_saves_a_version(self):
        self._set_frame_out(120)
        self.generate_fixture_user_manager()
        projects_service.add_team_member(
            self.project_id, self.user_manager["id"]
        )
        self.log_in_manager()
        self._set_frame_out(130)
        versions = self._get_versions()
        self.assertEqual(
            sorted((v["data"]["frame_out"], v["person_id"]) for v in versions),
            [(120, self.user["id"]), (130, self.user_manager["id"])],
        )

    def test_update_shot_frames_after_another_person_saves_a_version(self):
        # An older version of mine is not folded into once someone else
        # recorded one: the history stays in order.
        self.generate_fixture_user_manager()
        projects_service.add_team_member(
            self.project_id, self.user_manager["id"]
        )
        with self._freeze_time() as frozen_time:
            self._set_frame_out(110)
            frozen_time.tick(10)
            self.log_in_manager()
            self._set_frame_out(120)
            frozen_time.tick(10)
            self.log_in_admin()
            self._set_frame_out(130)
            versions = self._get_versions()
        self.assertEqual(
            [(v["data"]["frame_out"], v["person_id"]) for v in versions],
            [
                (130, self.user["id"]),
                (120, self.user_manager["id"]),
                (110, self.user["id"]),
            ],
        )

    def test_update_two_shots_saves_a_version_each(self):
        self._set_frame_out(120)
        self._set_frame_out(130, self.shot_02_id)
        self.assertEqual(self._get_frame_outs(), [120])
        self.assertEqual(self._get_frame_outs(self.shot_02_id), [130])
