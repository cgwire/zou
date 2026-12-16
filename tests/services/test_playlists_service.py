from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch

from sqlalchemy import event

from tests.base import ApiDBTestCase
from zou.app import db
from zou.app.exceptions import (
    PlaylistLockTimeoutException,
    PlaylistNotFoundException,
)
from zou.app.models.playlist import Playlist
from zou.app.services import (
    entities_service,
    playlists_service,
    projects_service,
)
from zou.app.utils import fields


class PlaylistsServiceTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.generate_fixture_project_standard()
        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.episode_2 = self.generate_fixture_episode("E02")
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.sequence_dict = self.sequence.serialize()

    def generate_fixture_preview_files(self):
        self.generate_fixture_department()
        self.generate_fixture_task_status()
        self.generate_fixture_task_type()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.task = self.generate_fixture_shot_task()
        self.preview_file_1 = self.generate_fixture_preview_file(revision=1)
        # The latest revision, and the one self.preview_file points at.
        self.preview_file_2 = self.generate_fixture_preview_file(revision=2)

    def generate_fixture_playlists(self):
        Playlist.create(
            name="Playlist 1",
            shots={},
            project_id=self.project.id,
            episode_id=self.episode.id,
        )
        Playlist.create(
            name="Playlist 2", shots={}, project_id=self.project_standard.id
        )
        Playlist.create(
            name="Playlist 3",
            shots={},
            project_id=self.project.id,
            episode_id=self.episode_2.id,
        )
        self.playlist = Playlist.create(
            name="Playlist 4",
            shots={},
            project_id=self.project.id,
            episode_id=self.episode_2.id,
        )
        return self.playlist.serialize()

    def test_all_playlists_for_project_is_scoped_to_its_production(self):
        self.generate_fixture_playlists()

        playlists = playlists_service.all_playlists_for_project(
            self.project.id
        )

        self.assertEqual(
            sorted(playlist["name"] for playlist in playlists),
            ["Playlist 1", "Playlist 3", "Playlist 4"],
        )

    def test_all_playlists_for_project_holds_the_ones_for_clients(self):
        self.generate_fixture_playlists()
        self.playlist.update({"for_client": True})

        playlists = playlists_service.all_playlists_for_project(
            self.project.id, True
        )

        self.assertEqual(
            [playlist["name"] for playlist in playlists], ["Playlist 4"]
        )

    def test_all_playlists_for_episode(self):
        self.generate_fixture_playlists()

        playlists = playlists_service.all_playlists_for_episode(
            self.project.id, self.episode_2.id
        )

        self.assertEqual(
            sorted(playlist["name"] for playlist in playlists),
            ["Playlist 3", "Playlist 4"],
        )

    def test_all_playlists_for_episode_is_scoped_to_its_production(self):
        # An episode belongs to one production, but the caller names both
        # and the pair has to agree.
        self.generate_fixture_playlists()
        elsewhere = Playlist.create(
            name="Elsewhere",
            shots={},
            project_id=self.project_standard.id,
            episode_id=self.episode_2.id,
        )

        playlists = playlists_service.all_playlists_for_episode(
            self.project_standard.id, self.episode_2.id
        )

        self.assertEqual(
            [playlist["name"] for playlist in playlists], [elsewhere.name]
        )

    def test_the_main_pack_holds_what_belongs_to_no_episode(self):
        self.generate_fixture_playlists()
        self.generate_fixture_playlist("Test main pack", for_entity="asset")
        self.generate_fixture_playlist(
            "Test all playlist", for_entity="asset", is_for_all=True
        )

        playlists = playlists_service.all_playlists_for_episode(
            self.project.id, "main"
        )

        self.assertEqual(
            [playlist["name"] for playlist in playlists], ["Test main pack"]
        )

    def test_the_main_pack_holds_the_playlists_that_predate_the_flag(self):
        """
        is_for_all was added to an existing table, nullable and without a
        server default: every playlist made before that migration carries
        null rather than false, and belongs in the main pack.
        """
        older = self.generate_fixture_playlist(
            "Older than the flag", for_entity="asset"
        )
        db.session.execute(
            db.text("UPDATE playlist SET is_for_all = NULL WHERE id = :id"),
            {"id": older["id"]},
        )
        db.session.commit()

        playlists = playlists_service.all_playlists_for_episode(
            self.project.id, "main"
        )

        self.assertEqual(
            [playlist["name"] for playlist in playlists],
            ["Older than the flag"],
        )

    def test_the_all_pack_holds_what_is_meant_for_every_episode(self):
        self.generate_fixture_playlists()
        self.generate_fixture_playlist("Test main pack", for_entity="asset")
        self.generate_fixture_playlist(
            "Test all playlist", for_entity="asset", is_for_all=True
        )
        # A playlist of one episode is not for every episode, whatever the
        # flag on it says. generate_fixture_playlist repointed self.playlist
        # on its way, so the row is read back by name.
        Playlist.get_by(name="Playlist 4").update({"is_for_all": True})

        playlists = playlists_service.all_playlists_for_episode(
            self.project.id, "all"
        )

        self.assertEqual(
            [playlist["name"] for playlist in playlists],
            ["Test all playlist"],
        )

    def test_generate_temp_playlist(self):
        self.generate_fixture_preview_files()
        self.preview_file.update({"original_name": "SH010_animation"})
        task_id = self.task.id
        task_type_id = str(self.task.task_type_id)
        shots = playlists_service.generate_temp_playlist([task_id])
        self.assertEqual(len(shots), 1)
        self.assertEqual(str(self.shot.id), shots[0]["id"])
        self.assertEqual(len(shots[0]["preview_files"][task_type_id]), 2)
        shot = shots[0]
        self.assertEqual(shot["preview_file_original_name"], "SH010_animation")

    def test_generate_temp_playlist_without_annotations(self):
        """
        A temporary playlist carries no annotation, like a saved one: the web
        client loads those of the preview it shows. With them, each entry
        carries those of every preview of its entity, and the answer for a
        large selection can get too long for a browser to read.
        """
        self.generate_fixture_preview_files()
        # A second file of the latest revision.
        extra_file = self.generate_fixture_preview_file(
            revision=2, name="extra", position=2
        )
        annotations = [{"time": 0, "drawing": {"objects": [{"id": "s1"}]}}]
        preview_files = [self.preview_file_1, self.preview_file_2, extra_file]
        for preview_file in preview_files:
            preview_file.update({"annotations": annotations})
        task_type_id = str(self.task.task_type_id)

        shot = playlists_service.generate_temp_playlist([self.task.id])[0]

        revisions = shot["preview_files"][task_type_id]
        self.assertEqual(
            [preview["revision"] for preview in revisions], [2, 1]
        )
        self.assertEqual(
            [preview["id"] for preview in revisions[0]["previews"]],
            [str(extra_file.id)],
        )
        self.assertNotIn("preview_file_annotations", shot)
        for preview in revisions + revisions[0]["previews"]:
            self.assertNotIn("annotations", preview)

    def test_generate_temp_playlist_with_annotations(self):
        """
        On demand, the entries of some tasks keep their annotations, for the
        users who cannot load them. The other entries come without.
        """
        self.generate_fixture_preview_files()
        annotations = [{"time": 0, "drawing": {"objects": [{"id": "s1"}]}}]
        self.preview_file_2.update({"annotations": annotations})
        annotated_task = self.task
        other_task = self.generate_fixture_shot_task(
            shot_id=self.generate_fixture_shot("SH02").id
        )
        self.generate_fixture_preview_file(task_id=other_task.id).update(
            {"annotations": annotations}
        )

        annotated, other = playlists_service.generate_temp_playlist(
            [annotated_task.id, other_task.id],
            sort=False,
            annotated_task_ids={annotated_task.id},
        )

        self.assertEqual(annotated["preview_file_annotations"], annotations)
        task_type_id = str(annotated_task.task_type_id)
        self.assertEqual(
            annotated["preview_files"][task_type_id][0]["annotations"],
            annotations,
        )
        self.assertNotIn("preview_file_annotations", other)
        other_type_id = str(other_task.task_type_id)
        self.assertNotIn(
            "annotations", other["preview_files"][other_type_id][0]
        )

    def test_get_entity_previews_by_task_type_with_annotations(self):
        """
        The previews of an entity keep their annotations unless the caller
        leaves them out: the comparison of the task panel draws them.
        """
        self.generate_fixture_preview_files()
        annotations = [{"time": 0, "drawing": {"objects": [{"id": "s1"}]}}]
        self.preview_file_2.update({"annotations": annotations})
        task_type_id = str(self.task.task_type_id)

        previews = playlists_service.get_entity_previews_by_task_type(
            str(self.shot.id)
        )

        self.assertEqual(previews[task_type_id][0]["annotations"], annotations)

    def test_generate_temp_playlist_sorted_by_sequence(self):
        """
        Shots of several sequences sort by sequence first, then by name:
        never all the SH010 of every sequence in a row.
        """
        self.generate_fixture_preview_files()
        sequence_1 = self.sequence
        sequence_2 = self.generate_fixture_sequence("S02")
        shot_ids = [
            str(self.generate_fixture_shot(name, sequence_id=sequence_id).id)
            for sequence_id, name in [
                (sequence_2.id, "SH010"),
                (sequence_1.id, "SH020"),
                (sequence_2.id, "SH020"),
                (sequence_1.id, "SH010"),
            ]
        ]
        task_ids = [
            self.generate_fixture_shot_task("Master", shot_id=shot_id).id
            for shot_id in shot_ids
        ]
        entities = playlists_service.generate_temp_playlist(task_ids)
        self.assertEqual(
            [(e["sequence_name"], e["name"]) for e in entities],
            [
                ("S01", "SH010"),
                ("S01", "SH020"),
                ("S02", "SH010"),
                ("S02", "SH020"),
            ],
        )

    def test_generate_temp_playlist_query_count_does_not_grow(self):
        # A large selection must not run queries or cache reads per task.
        self.generate_fixture_preview_files()
        task_ids = [self.task.id] + [
            self.generate_fixture_shot_task(
                "Master", shot_id=self.generate_fixture_shot(name).id
            ).id
            for name in ["SH020", "SH030", "SH040"]
        ]

        def count_queries(task_ids):
            statements = []

            def collect(conn, cursor, statement, *args, **kwargs):
                statements.append(statement)

            engine = db.session.get_bind()
            event.listen(engine, "before_cursor_execute", collect)
            try:
                entities = playlists_service.generate_temp_playlist(task_ids)
            finally:
                event.remove(engine, "before_cursor_execute", collect)
            self.assertEqual(len(entities), len(task_ids))
            return len(statements)

        # The first build also fills the cache of the shared lookups.
        one_task = count_queries(task_ids[:1])
        self.assertLessEqual(count_queries(task_ids), one_task)

    def test_get_playlist_task_id_for_entity(self):
        """
        An entity contributes its most recently reviewed task, among the ones
        holding a preview.
        """
        self.generate_fixture_preview_files()
        layout_task = self.generate_fixture_shot_task(
            "Layout", task_type_id=self.task_type_layout.id
        )
        layout_preview = self.generate_fixture_preview_file(
            task_id=layout_task.id
        )
        self.task.update(
            {
                "last_preview_file_id": self.preview_file_2.id,
                "last_comment_date": datetime(2026, 1, 1),
            }
        )
        layout_task.update(
            {
                "last_preview_file_id": layout_preview.id,
                "last_comment_date": datetime(2026, 2, 1),
            }
        )
        # More recent, but nothing to show.
        self.generate_fixture_shot_task(
            "Animation", task_type_id=self.task_type_animation.id
        ).update({"last_comment_date": datetime(2026, 3, 1)})

        self.assertEqual(
            playlists_service.get_playlist_task_id_for_entity(
                str(self.shot.id)
            ),
            str(layout_task.id),
        )

    def test_get_playlist_task_id_for_entity_without_preview(self):
        """
        An entity no task of which holds a preview contributes nothing.
        """
        self.generate_fixture_preview_files()

        self.assertIsNone(
            playlists_service.get_playlist_task_id_for_entity(
                str(self.shot.id)
            )
        )

    def test_generate_temp_playlist_with_edit_task(self):
        self.generate_fixture_edit_task()
        entities = playlists_service.generate_temp_playlist(
            [self.edit_task.id]
        )
        self.assertEqual(len(entities), 1)
        self.assertEqual(str(self.edit.id), entities[0]["id"])
        self.assertEqual(entities[0]["parent_name"], "")

        self.generate_fixture_edit("Edit E01", parent_id=self.episode.id)
        edit_task = self.generate_fixture_edit_task("Edit E01 task")
        entities = playlists_service.generate_temp_playlist([edit_task.id])
        self.assertEqual(len(entities), 1)
        self.assertEqual(str(self.edit.id), entities[0]["id"])
        self.assertEqual(entities[0]["episode_name"], self.episode.name)
        self.assertEqual(entities[0]["parent_name"], self.episode.name)

    def test_get_playlist_with_preview_file_revisions(self):
        self.generate_fixture_preview_files()
        self.preview_file_1.update({"original_name": "SH010_animation_v001"})
        self.preview_file_2.update(
            {"status": "processing", "original_name": "SH010_animation_v002"}
        )
        # On the older revision: the entry reads its own file, not the
        # newest one.
        playlist = Playlist.create(
            name="Playlist with shot",
            project_id=self.project.id,
            shots=[
                {
                    "entity_id": str(self.shot.id),
                    "preview_file_id": str(self.preview_file_1.id),
                }
            ],
        )
        result = playlists_service.get_playlist_with_preview_file_revisions(
            playlist.id
        )
        self.assertEqual(len(result["shots"]), 1)
        shot = result["shots"][0]
        task_type_id = str(self.task.task_type_id)
        revisions = shot["preview_files"][task_type_id]
        self.assertEqual(shot["preview_file_id"], str(self.preview_file_1.id))
        # The code of the status, as every other route sends it, not its
        # label ("Ready").
        self.assertEqual(shot["preview_file_status"], "ready")
        self.assertEqual(
            [revision["status"] for revision in revisions],
            ["processing", "ready"],
        )
        self.assertEqual(
            shot["preview_file_original_name"], "SH010_animation_v001"
        )
        self.assertEqual(
            [revision["original_name"] for revision in revisions],
            ["SH010_animation_v002", "SH010_animation_v001"],
        )

    def test_get_playlist_without_the_annotations(self):
        """
        The web client loads the annotations later: neither the shot nor
        its revisions carry them.
        """
        self.generate_fixture_preview_files()
        playlist = Playlist.create(
            name="Playlist with shot",
            project_id=self.project.id,
            shots=[
                {
                    "entity_id": str(self.shot.id),
                    "preview_file_id": str(self.preview_file.id),
                }
            ],
        )

        result = playlists_service.get_playlist_with_preview_file_revisions(
            playlist.id, with_annotations=False
        )

        shot = result["shots"][0]
        self.assertEqual(shot["preview_file_id"], str(self.preview_file.id))
        self.assertNotIn("preview_file_annotations", shot)
        for revisions in shot["preview_files"].values():
            for revision in revisions:
                self.assertNotIn("annotations", revision)

    def test_get_playlist_with_an_empty_preview_status(self):
        """
        The preview file route stores an empty status as it is: such a
        file cannot make the whole playlist fail.
        """
        self.generate_fixture_preview_files()
        self.preview_file.update({"status": ""})
        playlist = Playlist.create(
            name="Playlist with shot",
            project_id=self.project.id,
            shots=[
                {
                    "entity_id": str(self.shot.id),
                    "preview_file_id": str(self.preview_file.id),
                }
            ],
        )
        result = playlists_service.get_playlist_with_preview_file_revisions(
            playlist.id
        )
        self.assertEqual(result["shots"][0]["preview_file_status"], "")

    def test_generate_playlisted_entities_from_tasks(self):
        self.generate_fixture_preview_files()
        task_id = self.task.id
        task_type_id = str(self.task.task_type_id)
        for_entity = entities_service.get_for_entity_from_task(
            self.task.serialize()
        )
        task_type_links = projects_service.get_task_type_links(
            self.task.project_id, for_entity
        )
        shot = playlists_service.generate_playlisted_entities_from_tasks(
            [task_id], task_type_links
        )[0]
        self.assertEqual(str(self.shot.id), shot["id"])
        self.assertEqual(shot["parent_name"], "S01")
        self.assertEqual(len(shot["preview_files"][task_type_id]), 2)

        self.task = self.generate_fixture_task()
        task_id = self.task.id
        task_type_links = projects_service.get_task_type_links(
            self.task.project_id, for_entity
        )
        asset = playlists_service.generate_playlisted_entities_from_tasks(
            [task_id], task_type_links
        )[0]
        self.assertEqual(str(self.asset.id), asset["id"])
        self.assertEqual(asset["parent_name"], "Props")
        self.assertEqual(asset["preview_files"], {})

    def test_build_playlist_dict(self):
        playlist = Playlist.create(
            name="Playlist 1",
            shots={},
            project_id=self.project.id,
            episode_id=self.episode.id,
        )

        playlist_dict = playlists_service.build_playlist_dict(playlist)

        # The shots column can hold megabytes and the listing never shows
        # them.
        self.assertNotIn("shots", playlist_dict)
        self.assertEqual(playlist_dict["name"], "Playlist 1")
        self.assertEqual(playlist_dict["type"], "Playlist")

    def test_build_playlist_dict_of_a_playlist_older_than_for_entity(self):
        # for_entity was added to an existing table with no server default,
        # so an older row carries null and is a shot playlist.
        playlist = Playlist.create(
            name="Older", shots={}, project_id=self.project.id
        )
        db.session.execute(
            db.text("UPDATE playlist SET for_entity = NULL WHERE id = :id"),
            {"id": str(playlist.id)},
        )
        db.session.commit()

        playlist_dict = playlists_service.build_playlist_dict(
            Playlist.get(playlist.id)
        )

        self.assertEqual(playlist_dict["for_entity"], "shot")

    def test_set_preview_files_skips_empty_entity_ids(self):
        self.generate_fixture_preview_files()
        playlist_dict = {
            "shots": [
                {"id": ""},
                {"shot_id": ""},
                {"entity_id": None},
                {},
                {"id": str(self.shot.id)},
            ]
        }
        result, _ = playlists_service.set_preview_files_for_entities(
            playlist_dict
        )
        self.assertEqual(len(result["shots"]), 5)
        self.assertEqual(result["shots"][-1]["id"], str(self.shot.id))

    def test_set_preview_files_for_entities(self):
        """
        Previews grouped by entity then by task type. The task types come
        by descending priority and then by name, the previews newest
        revision first.
        """
        self.generate_fixture_preview_files()
        # Layout is created second and named after Animation, so only the
        # priority can put it first.
        self.task_type_animation.update({"priority": 1})
        self.task_type_layout.update({"priority": 2})
        layout_task = self.generate_fixture_shot_task(
            name="layout", task_type_id=self.task_type_layout.id
        )
        self.generate_fixture_preview_file(revision=1, task_id=layout_task.id)
        self.generate_fixture_preview_file(revision=2, task_id=layout_task.id)

        result, _ = playlists_service.set_preview_files_for_entities(
            {"shots": [{"id": str(self.shot.id)}]}
        )

        previews = result["shots"][0]["preview_files"]
        self.assertEqual(
            list(previews.keys()),
            [str(self.task_type_layout.id), str(self.task_type_animation.id)],
        )
        for task_type_id, entries in previews.items():
            self.assertEqual(
                [entry["revision"] for entry in entries], [2, 1], task_type_id
            )

    def test_get_playlists_for_project(self):
        """
        Every playlist of one production, whatever episode it belongs to.
        The other production keeps its own.
        """
        self.generate_fixture_playlists()
        Playlist.create(
            name="Elsewhere", shots={}, project_id=self.project_standard.id
        )

        playlists = playlists_service.get_playlists_for_project(
            str(self.project.id)
        )

        names = sorted(playlist["name"] for playlist in playlists)
        self.assertEqual(names, ["Playlist 1", "Playlist 3", "Playlist 4"])

    def test_an_entity_is_added_with_the_preview_it_names(self):
        self.generate_fixture_preview_files()
        playlist = Playlist.create(
            name="Playlist", shots=[], project_id=self.project.id
        )

        playlists_service.add_entity_to_playlist(
            str(playlist.id), str(self.shot.id), str(self.preview_file.id)
        )

        self.assertEqual(
            Playlist.get(playlist.id).shots,
            [
                {
                    "entity_id": str(self.shot.id),
                    "preview_file_id": str(self.preview_file.id),
                }
            ],
        )

    def test_an_entity_is_added_again_under_another_preview(self):
        """
        A playlist entry is the couple (entity, preview): a reviewer lines
        up two revisions of the same shot to compare them. Adding them one
        at a time reads the same way as adding them together.
        """
        self.generate_fixture_preview_files()
        first = str(self.preview_file_2.id)
        second = str(self.preview_file_1.id)
        playlist = Playlist.create(
            name="Playlist", shots=[], project_id=self.project.id
        )

        playlists_service.add_entity_to_playlist(
            str(playlist.id), str(self.shot.id), first
        )
        playlists_service.add_entity_to_playlist(
            str(playlist.id), str(self.shot.id), second
        )
        # The same couple a second time stays one entry.
        playlists_service.add_entity_to_playlist(
            str(playlist.id), str(self.shot.id), first
        )

        self.assertEqual(
            [
                shot["preview_file_id"]
                for shot in Playlist.get(playlist.id).shots
            ],
            [first, second],
        )

    def test_an_entity_added_alone_carries_its_latest_preview(self):
        self.generate_fixture_preview_files()
        playlist = Playlist.create(
            name="Playlist", shots=[], project_id=self.project.id
        )

        playlists_service.add_entity_to_playlist(
            str(playlist.id), str(self.shot.id)
        )

        self.assertEqual(
            Playlist.get(playlist.id).shots,
            [
                {
                    "entity_id": str(self.shot.id),
                    "preview_file_id": str(self.preview_file_2.id),
                }
            ],
        )

    def test_the_entities_added_at_once_carry_their_latest_preview(self):
        """
        A couple with no preview is completed with the latest revision of
        the entity, restricted to the task type of the playlist when it has
        one.
        """
        self.generate_fixture_preview_files()
        playlist = Playlist.create(
            name="Playlist", shots=[], project_id=self.project.id
        )

        playlists_service.add_entities_to_playlist(
            str(playlist.id), [{"entity_id": str(self.shot.id)}]
        )

        self.assertEqual(
            Playlist.get(playlist.id).shots,
            [
                {
                    "entity_id": str(self.shot.id),
                    "preview_file_id": str(self.preview_file.id),
                }
            ],
        )

    def test_the_latest_preview_is_the_first_of_its_revision(self):
        self.generate_fixture_preview_files()
        main_id = str(self.preview_file.id)
        self.generate_fixture_preview_file(
            revision=2, name="extra", position=2
        )
        shot_id = str(self.shot.id)
        self.assertEqual(
            playlists_service.get_latest_preview_file_ids_for_entities(
                [shot_id]
            ),
            {shot_id: main_id},
        )

    def test_the_same_couple_is_added_once(self):
        self.generate_fixture_preview_files()
        playlist = Playlist.create(
            name="Playlist", shots=[], project_id=self.project.id
        )
        couple = {
            "entity_id": str(self.shot.id),
            "preview_file_id": str(self.preview_file.id),
        }

        playlists_service.add_entities_to_playlist(
            str(playlist.id), [couple, couple]
        )
        playlists_service.add_entities_to_playlist(str(playlist.id), [couple])

        self.assertEqual(Playlist.get(playlist.id).shots, [couple])

    def test_an_entity_is_not_added_without_the_lock(self):
        """
        The shots column is rewritten whole, so two adds that are not
        serialized lose one another's entry. The lock only answers false
        under genuine contention: going ahead then is the lost update it
        exists to prevent.
        """
        self.generate_fixture_preview_files()
        playlist = Playlist.create(
            name="Playlist", shots=[], project_id=self.project.id
        )

        @contextmanager
        def unavailable_lock(*args, **kwargs):
            yield False

        with patch(
            "zou.app.services.playlists_service.with_playlist_lock",
            side_effect=unavailable_lock,
        ):
            self.assertRaises(
                PlaylistLockTimeoutException,
                playlists_service.add_entity_to_playlist,
                str(playlist.id),
                str(self.shot.id),
            )
            self.assertRaises(
                PlaylistLockTimeoutException,
                playlists_service.add_entities_to_playlist,
                str(playlist.id),
                [{"entity_id": str(self.shot.id)}],
            )

        self.assertEqual(Playlist.get(playlist.id).shots, [])


class PlaylistsServiceSmallTestCase(ApiDBTestCase):
    """
    Tests that need one production and little more.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project()

    def test_all_playlists_for_episode_holds_the_ones_for_clients(self):
        episode = self.generate_fixture_episode()
        self.generate_fixture_playlist("Internal", episode_id=episode.id)
        self.generate_fixture_playlist(
            "For client", episode_id=episode.id, for_client=True
        )

        playlists = playlists_service.all_playlists_for_episode(
            self.project.id, episode.id, for_client=True
        )

        self.assertEqual(
            [playlist["name"] for playlist in playlists], ["For client"]
        )

    def test_all_playlists_for_episode_of_one_task_type(self):
        episode = self.generate_fixture_episode()
        self.generate_fixture_task_type()
        self.generate_fixture_playlist(
            "Shaders", episode_id=episode.id, task_type_id=self.task_type.id
        )
        self.generate_fixture_playlist(
            "Animation",
            episode_id=episode.id,
            task_type_id=self.task_type_animation.id,
        )
        self.generate_fixture_playlist("No task type", episode_id=episode.id)

        playlists = playlists_service.all_playlists_for_episode(
            self.project.id, episode.id, task_type_id=str(self.task_type.id)
        )

        self.assertEqual(
            [playlist["name"] for playlist in playlists], ["Shaders"]
        )

    def test_the_listing_gives_the_preview_of_the_first_shot(self):
        episode = self.generate_fixture_episode()
        preview_file_id = str(fields.gen_uuid())
        Playlist.create(
            name="With shots",
            project_id=self.project.id,
            episode_id=episode.id,
            shots=[
                {"entity_id": str(fields.gen_uuid()), "preview_file_id": None},
                {
                    "entity_id": str(fields.gen_uuid()),
                    "preview_file_id": str(fields.gen_uuid()),
                },
            ],
        )
        Playlist.create(
            name="First shot with preview",
            project_id=self.project.id,
            episode_id=episode.id,
            shots=[
                {
                    "entity_id": str(fields.gen_uuid()),
                    "preview_file_id": preview_file_id,
                }
            ],
        )

        playlists = {
            playlist["name"]: playlist
            for playlist in playlists_service.all_playlists_for_episode(
                self.project.id, episode.id
            )
        }

        self.assertEqual(
            playlists["First shot with preview"]["first_preview_file_id"],
            preview_file_id,
        )
        self.assertNotIn("first_preview_file_id", playlists["With shots"])

    def test_build_playlist_dict_reads_the_first_shot_on_the_model(self):
        preview_file_id = str(fields.gen_uuid())
        playlist = Playlist.create(
            name="Playlist",
            project_id=self.project.id,
            shots=[
                {
                    "entity_id": str(fields.gen_uuid()),
                    "preview_file_id": preview_file_id,
                }
            ],
        )

        playlist_dict = playlists_service.build_playlist_dict(playlist)

        self.assertEqual(
            playlist_dict["first_preview_file_id"], preview_file_id
        )

    def test_get_an_unknown_playlist_with_its_revisions(self):
        self.assertRaises(
            PlaylistNotFoundException,
            playlists_service.get_playlist_with_preview_file_revisions,
            fields.gen_uuid(),
        )

    def test_get_a_playlist_without_shots_with_its_revisions(self):
        playlist = Playlist.create(
            name="Empty", project_id=self.project.id, shots=None
        )

        result = playlists_service.get_playlist_with_preview_file_revisions(
            playlist.id
        )

        self.assertEqual(result["shots"], [])

    def test_get_a_playlist_with_its_build_jobs(self):
        """
        The client reads the build jobs on the playlist to know if a movie
        is available.
        """
        self.generate_fixture_playlist("Playlist")
        jobs = [
            self.generate_fixture_build_job(datetime(2026, 1, day))
            for day in (1, 2)
        ]

        result = playlists_service.get_playlist_with_preview_file_revisions(
            self.playlist.id
        )

        self.assertEqual(
            {job["id"] for job in result["build_jobs"]},
            {job["id"] for job in jobs},
        )

    def test_playlist_previews_keeps_the_known_previews_in_order(self):
        """
        Entries that are not dicts, without preview, with a blank or an
        unknown preview ID give nothing. only_movies keeps the mp4 files.
        """
        self.generate_fixture_task()
        picture = self.generate_fixture_preview_file(revision=1)
        picture.update({"extension": "png"})
        movie = self.generate_fixture_preview_file(revision=2)
        shots = [
            "not a shot",
            {"entity_id": str(self.asset.id)},
            {"preview_file_id": "  "},
            {"preview_file_id": fields.gen_uuid()},
            {"preview_file_id": str(picture.id)},
            {"preview_file_id": str(movie.id)},
        ]

        self.assertEqual(
            playlists_service.playlist_previews(shots),
            [
                {"id": str(picture.id), "extension": "png"},
                {"id": str(movie.id), "extension": "mp4"},
            ],
        )
        self.assertEqual(
            playlists_service.playlist_previews(shots, only_movies=True),
            [{"id": str(movie.id), "extension": "mp4"}],
        )

    def test_generate_temp_playlist_without_tasks(self):
        self.assertEqual(playlists_service.generate_temp_playlist([]), [])

    def test_a_sequence_entry_is_placed_under_its_episode(self):
        # The production has no episode yet: the sequence has no parent.
        orphan_task = self.generate_fixture_sequence_task()
        orphan = playlists_service.generate_playlisted_entities_from_tasks(
            [orphan_task.id], []
        )[0]
        self.assertEqual(orphan["id"], str(self.sequence.id))
        self.assertEqual(orphan["parent_name"], "")
        self.assertEqual(orphan["episode_name"], "")

        episode = self.generate_fixture_episode()
        sequence = self.generate_fixture_sequence("S02", episode_id=episode.id)
        task = self.generate_fixture_sequence_task("S02 task")
        entry = playlists_service.generate_playlisted_entities_from_tasks(
            [task.id], []
        )[0]
        self.assertEqual(entry["id"], str(sequence.id))
        self.assertEqual(entry["parent_name"], "E01")
        self.assertEqual(entry["episode_id"], str(episode.id))
        self.assertEqual(entry["episode_name"], "E01")

    def test_an_episode_entry_has_no_parent(self):
        task = self.generate_fixture_episode_task()

        entry = playlists_service.generate_playlisted_entities_from_tasks(
            [task.id], []
        )[0]

        self.assertEqual(entry["id"], str(self.episode.id))
        self.assertEqual(entry["name"], "E01")
        self.assertEqual(entry["parent_name"], "")
        self.assertEqual(entry["episode_name"], "")

    def test_an_entry_falls_back_on_a_task_type_with_previews(self):
        """
        When the task has no preview, the entry takes the preview of the
        first task type of the project that has one for the entity.
        """
        task = self.generate_fixture_shot_task()
        layout_task = self.generate_fixture_shot_task(
            "Layout", task_type_id=self.task_type_layout.id
        )
        self.task = layout_task
        preview = self.generate_fixture_preview_file()
        task_type_links = [
            {"task_type_id": str(self.task_type_animation.id)},
            {"task_type_id": str(self.task_type_layout.id)},
        ]

        entry = playlists_service.generate_playlisted_entities_from_tasks(
            [task.id], task_type_links
        )[0]

        self.assertEqual(entry["preview_file_id"], str(preview.id))
