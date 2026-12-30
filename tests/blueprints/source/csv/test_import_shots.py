import os
import tempfile
from unittest.mock import patch

from tests.base import ApiDBTestCase
from zou.app import db
from zou.app.models.comment import Comment
from zou.app.models.metadata_descriptor import MetadataDescriptor
from zou.app.models.project import ProjectTaskTypeLink
from zou.app.models.task import Task
from zou.app.models.task_type import TaskType
from zou.app.services import (
    index_service,
    persons_service,
    projects_service,
    shots_service,
)


class ImportCsvShotsTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_metadata_descriptor(entity_type="Shot")
        self.generate_fixture_task_type()

    def _tmp_csv_files(self):
        tmp_dir = self.app.application.config["TMP_DIR"]
        return {name for name in os.listdir(tmp_dir) if name.endswith(".csv")}

    def _assert_contractors(self, shots):
        """
        Each shot of shots.csv keeps the contractor of its own row. Three
        of them are named S01 and get_shots sorts on the name only, so
        their order is the one the database returns, which an index can
        change: the first listed shot is not always the first row.
        """
        self.assertEqual(
            sorted(
                (
                    shot["sequence_name"],
                    shot["name"],
                    shot["data"].get("contractor"),
                )
                for shot in shots
            ),
            [
                ("SE01", "S01", "contractor 1"),
                ("SE01", "S01", "contractor 1"),
                ("SE01", "S02", "contractor 2"),
                ("SE02", "S01", "contractor 2"),
            ],
        )

    def test_import_leaves_no_file_behind(self):
        path = f"/import/csv/projects/{self.project.id}/shots"
        self.project.update({"production_type": "tvshow"})
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots.csv")
        )
        before = self._tmp_csv_files()
        self.upload_file(path, file_path_fixture)
        self.assertEqual(self._tmp_csv_files(), before)

    def test_a_refused_import_writes_nothing(self):
        # The upload used to be saved before the permission check ran, and
        # never removed, so a 403 still cost a file in TMP_DIR.
        path = f"/import/csv/projects/{self.project.id}/shots"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots.csv")
        )
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        before = self._tmp_csv_files()
        self.upload_file(path, file_path_fixture, 403)
        self.assertEqual(self._tmp_csv_files(), before)

    def test_import_needs_managing_this_project(self):
        # Holding the manager role somewhere is not enough: the OTIO import
        # and the CSV exports both scope to the production, and
        # check_project_permissions was written for this and never wired.
        path = f"/import/csv/projects/{self.project.id}/shots"
        self.project.update({"production_type": "tvshow"})
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots.csv")
        )
        self.generate_fixture_user_manager()
        self.log_in_manager()
        self.upload_file(path, file_path_fixture, 403)

        projects_service.add_team_member(
            self.project.id, self.user_manager["id"]
        )
        self.upload_file(path, file_path_fixture)
        self.assertEqual(len(shots_service.get_shots()), 4)

    def test_import_is_refused_to_a_supervisor_of_the_project(self):
        path = f"/import/csv/projects/{self.project.id}/shots"
        self.project.update({"production_type": "tvshow"})
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots.csv")
        )
        supervisor = self.generate_fixture_user_supervisor()
        projects_service.add_team_member(self.project.id, supervisor["id"])
        self.log_in_supervisor()
        self.upload_file(path, file_path_fixture, 403)
        self.assertEqual(shots_service.get_shots(), [])

    def test_import_shots(self):
        self.assertEqual(Task.query.all(), [])
        db.session.add(
            ProjectTaskTypeLink(
                project_id=self.project_id, task_type_id=self.task_type.id
            )
        )
        db.session.add(
            ProjectTaskTypeLink(
                project_id=self.project_id,
                task_type_id=self.task_type_layout.id,
            )
        )
        path = f"/import/csv/projects/{self.project.id}/shots"
        self.project.update({"production_type": "tvshow"})

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots.csv")
        )
        self.upload_file(path, file_path_fixture)

        sequences = shots_service.get_sequences()
        self.assertEqual(len(sequences), 3)
        shots = shots_service.get_shots()
        self.assertEqual(len(shots), 4)

        tasks = Task.query.all()
        self.assertEqual(
            len(tasks),
            len(shots),
        )

        self._assert_contractors(shots)

        # nb_frames is derived from the imported frame range (all fixture
        # rows cover 100-frame ranges).
        for shot in shots:
            self.assertEqual(shot["nb_frames"], 101)

        self.assertEqual(
            set(str(task.entity_id) for task in tasks),
            set(shot["id"] for shot in shots),
        )

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots_no_metadata.csv")
        )
        self.upload_file(f"{path}?update=true", file_path_fixture)

        shots = shots_service.get_shots()
        self.assertEqual(len(shots), 4)

        # The second file has no contractor column: the update keeps them.
        self._assert_contractors(shots)

    def test_import_shots_assignations(self):
        db.session.add(
            ProjectTaskTypeLink(
                project_id=self.project_id,
                task_type_id=self.task_type_animation.id,
            )
        )
        self.generate_fixture_person()
        path = f"/import/csv/projects/{self.project.id}/shots"
        self.project.update({"production_type": "tvshow"})

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots_assignations.csv")
        )
        self.upload_file(path, file_path_fixture)

        tasks = {
            shots_service.get_shot(str(task.entity_id))["name"]: task
            for task in Task.query.all()
        }
        self.assertEqual(
            sorted(str(person.id) for person in tasks["S01"].assignees),
            sorted([str(self.person.id), self.user["id"]]),
        )
        self.assertEqual(tasks["S02"].assignees, [])
        # Assignations alone must not post a comment at the default status.
        self.assertEqual(Comment.query.all(), [])

        # Re-importing the same file must not duplicate the assignations.
        self.upload_file(f"{path}?update=true", file_path_fixture)
        task = Task.get(tasks["S01"].id)
        self.assertEqual(len(task.assignees), 2)

    def test_a_shared_full_name_is_the_one_of_the_active_person(self):
        self.generate_fixture_person()
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_animation.id
        )
        self.spare_fixtures_from_rollbacks()
        homonym = persons_service.create_person(
            "john.doe.2@gmail.com", b"", "John", "Doe", active=False
        )
        path = f"/import/csv/projects/{self.project.id}/shots"
        with tempfile.NamedTemporaryFile("w", suffix=".csv") as file:
            file.write(
                "Sequence,Name,Animation assignations\nSE01,S01,John Doe\n"
            )
            file.flush()
            self.upload_file(path, file.name)
            (task,) = Task.query.all()
            self.assertEqual(
                [str(person.id) for person in task.assignees],
                [str(self.person.id)],
            )

            persons_service.update_person(homonym["id"], {"active": True})
            result = self.upload_file(f"{path}?update=true", file.name, 400)
        self.assertIn("use the email", result["message"])

    def test_import_shots_unknown_assignation_fails(self):
        db.session.add(
            ProjectTaskTypeLink(
                project_id=self.project_id,
                task_type_id=self.task_type_animation.id,
            )
        )
        path = f"/import/csv/projects/{self.project.id}/shots"
        self.project.update({"production_type": "tvshow"})

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots_assignations_unknown.csv")
        )
        self.upload_file(path, file_path_fixture, 400)

    def test_import_shots_empty_boolean_descriptor(self):
        MetadataDescriptor.create(
            project_id=self.project.id,
            name="Delivery",
            data_type="boolean",
            field_name="delivery",
            choices=[],
            entity_type="Shot",
        )
        path = f"/import/csv/projects/{self.project.id}/shots"
        self.project.update({"production_type": "tvshow"})

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots_boolean_metadata.csv")
        )
        self.upload_file(path, file_path_fixture)

        shots = {s["name"]: s for s in shots_service.get_shots()}
        self.assertEqual(shots["BS01"]["data"]["delivery"], "true")
        # An empty boolean cell must not fail the import.
        self.assertEqual(shots["BS02"]["data"]["delivery"], "")

    def test_import_shots_frame_range_is_normalized(self):
        path = f"/import/csv/projects/{self.project.id}/shots"
        self.project.update({"production_type": "tvshow"})

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots_frame_range.csv")
        )
        self.upload_file(path, file_path_fixture)

        shots = {s["name"]: s for s in shots_service.get_shots()}

        # An empty frame value must not be stored as "": the key stays absent
        # so it reads as None, consistently with a shot never given one.
        empty = shots["FS01"]
        self.assertNotIn("frame_in", empty["data"])
        self.assertNotIn("frame_out", empty["data"])

        # A provided frame value is stored as an int, not the raw CSV string.
        filled = shots["FS02"]
        self.assertEqual(filled["data"]["frame_in"], 1001)
        self.assertEqual(filled["data"]["frame_out"], 1100)
        self.assertIsInstance(filled["data"]["frame_in"], int)
        self.assertIsInstance(filled["data"]["frame_out"], int)

    def test_import_shots_rejects_a_line_without_name(self):
        # A spreadsheet total row and a sequence placeholder line used to
        # create a sequence named "" and shots without a name.
        path = f"/import/csv/projects/{self.project.id}/shots"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots_missing_name.csv")
        )
        result = self.upload_file(path, file_path_fixture, 400)

        self.assertEqual(result["line_number"], 3)
        self.assertEqual(result["message"], "Name cannot be empty")
        self.assertEqual(result["imported_rows"], 1)
        self.assertEqual(
            [shot["name"] for shot in shots_service.get_shots()], ["SH01"]
        )
        # The line is rejected before its sequence is created.
        self.assertEqual(
            [sequence["name"] for sequence in shots_service.get_sequences()],
            ["SQ01"],
        )

    def test_import_shots_rejects_a_line_without_episode(self):
        path = f"/import/csv/projects/{self.project.id}/shots"
        self.project.update({"production_type": "tvshow"})
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots_missing_episode.csv")
        )
        result = self.upload_file(path, file_path_fixture, 400)

        self.assertEqual(result["line_number"], 3)
        self.assertEqual(result["message"], "Episode cannot be empty")
        self.assertEqual(
            [episode["name"] for episode in shots_service.get_episodes()],
            ["E01"],
        )

    def test_import_shots_creates_the_tasks_of_rows_before_a_failure(self):
        # The tasks were created once the whole file was imported: a
        # rejected line left the shots imported before it without them,
        # and a new import does not create them.
        db.session.add(
            ProjectTaskTypeLink(
                project_id=self.project_id,
                task_type_id=self.task_type_layout.id,
            )
        )
        path = f"/import/csv/projects/{self.project.id}/shots"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots_missing_name.csv")
        )
        self.upload_file(path, file_path_fixture, 400)

        shots = shots_service.get_shots()
        self.assertEqual([shot["name"] for shot in shots], ["SH01"])
        self.assertEqual(
            [
                (str(task.entity_id), str(task.task_type_id))
                for task in Task.query.all()
            ],
            [(shots[0]["id"], str(self.task_type_layout.id))],
        )

    def test_import_shots_skips_blank_lines(self):
        path = f"/import/csv/projects/{self.project.id}/shots"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots_blank_lines.csv")
        )
        self.upload_file(path, file_path_fixture)

        shots = {shot["name"]: shot for shot in shots_service.get_shots()}
        self.assertEqual(sorted(shots), ["SH01", "SH02"])
        self.assertEqual(shots["SH02"]["nb_frames"], 20)

    def test_import_shots_indexes_them_in_one_call(self):
        # Waiting on the indexer for every row made a 1100-row import last
        # longer than the 60 s Kitsu waited for its answer.
        path = f"/import/csv/projects/{self.project.id}/shots"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots_blank_lines.csv")
        )
        with patch.object(index_service, "index_shot") as index_shot:
            with patch.object(index_service, "index_shots") as index_shots:
                self.upload_file(path, file_path_fixture)
                self.upload_file(f"{path}?update=true", file_path_fixture)

        index_shot.assert_not_called()
        shot_ids = {shot["id"] for shot in shots_service.get_shots()}
        self.assertEqual(index_shots.call_count, 2)
        for call in index_shots.call_args_list:
            self.assertEqual({str(id) for id in call.args[0]}, shot_ids)

    def test_import_shots_indexes_the_rows_imported_before_a_failure(self):
        path = f"/import/csv/projects/{self.project.id}/shots"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots_missing_name.csv")
        )
        with patch.object(index_service, "index_shots") as index_shots:
            self.upload_file(path, file_path_fixture, 400)

        (shot,) = shots_service.get_shots()
        index_shots.assert_called_once()
        self.assertEqual(
            [str(id) for id in index_shots.call_args.args[0]], [shot["id"]]
        )

    def test_only_a_missing_episode_gets_its_tasks(self):
        """
        E01 exists before the import: it keeps the tasks it has, none here,
        so a task removed on purpose does not come back.
        """
        self.project.update({"production_type": "tvshow"})
        task_type = TaskType.create(
            name="Script",
            short_name="sc",
            color="#FFFFFF",
            for_entity="Episode",
        )
        projects_service.add_task_type_setting(self.project.id, task_type.id)
        shots_service.create_episode(self.project.id, "E01")
        path = f"/import/csv/projects/{self.project.id}/shots"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "shots.csv")
        )
        self.upload_file(path, file_path_fixture)

        episode_ids = {
            episode["name"]: episode["id"]
            for episode in shots_service.get_episodes()
        }
        self.assertEqual(
            [
                (str(task.entity_id), task.task_type_id)
                for task in Task.query.all()
            ],
            [(episode_ids["E02"], task_type.id)],
        )

    def test_import_shots_priority(self):
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_animation.id
        )
        path = f"/import/csv/projects/{self.project.id}/shots"
        for priority in (2, 0):
            with tempfile.NamedTemporaryFile("w", suffix=".csv") as file:
                file.write(
                    f"Sequence,Name,Animation priority\nSE01,S01,{priority}\n"
                )
                file.flush()
                self.upload_file(f"{path}?update=true", file.name)
            self.assertEqual(Task.query.one().priority, priority)
