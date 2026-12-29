import os
import tempfile

from tests.base import ApiDBTestCase
from zou.app.models.comment import Comment
from zou.app.models.metadata_descriptor import MetadataDescriptor
from zou.app.models.task import Task
from zou.app.models.task_status import TaskStatus
from zou.app.services import (
    edits_service,
    projects_service,
    shots_service,
    task_types_service,
)


class ImportCsvEditsTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.path = f"/import/csv/projects/{self.project.id}/edits"

    def write_csv(self, content):
        descriptor, file_path = tempfile.mkstemp(suffix=".csv")
        self.addCleanup(os.remove, file_path)
        with os.fdopen(descriptor, "w", newline="", encoding="utf-8") as f:
            f.write(content)
        return file_path

    def test_import_edits(self):
        self.upload_file(
            self.path,
            self.write_csv("Name,Description\nOpening,The first edit\n"),
        )

        edits = edits_service.get_edits_for_project(str(self.project.id))
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["name"], "Opening")
        self.assertEqual(edits[0]["description"], "The first edit")

    def test_import_creates_the_missing_episode_of_a_tv_show(self):
        """
        On a tv show the Episode column names where the edit belongs, and an
        episode that does not exist yet is created along the way, so a studio
        can seed a season from one file.
        """
        self.project.update({"production_type": "tvshow"})
        self.upload_file(
            self.path,
            self.write_csv("Name,Episode\nOpening,E01\nEnding,E01\n"),
        )

        episodes = shots_service.get_episodes({"project_id": self.project.id})
        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes[0]["name"], "E01")

        edits = edits_service.get_edits_for_episode(episodes[0]["id"])
        self.assertEqual(
            sorted(edit["name"] for edit in edits), ["Ending", "Opening"]
        )

    def test_an_empty_episode_cell_means_no_episode(self):
        # DictReader reads an empty cell as "", which used to create an
        # episode named "".
        self.project.update({"production_type": "tvshow"})
        self.upload_file(
            self.path,
            self.write_csv("Name,Episode\nOpening,E01\nTeaser,\n"),
        )
        episodes = shots_service.get_episodes({"project_id": self.project.id})
        self.assertEqual([episode["name"] for episode in episodes], ["E01"])
        edits = {
            edit["name"]: edit
            for edit in edits_service.get_edits_for_project(
                str(self.project.id)
            )
        }
        self.assertEqual(edits["Opening"]["parent_id"], episodes[0]["id"])
        self.assertIsNone(edits["Teaser"]["parent_id"])

    def test_episode_column_is_refused_outside_a_tv_show(self):
        """
        A short has no episode to hang an edit from, so the column is a
        mistake worth reporting rather than a value to ignore.
        """
        self.upload_file(
            self.path,
            self.write_csv("Name,Episode\nOpening,E01\n"),
            code=400,
        )
        self.assertEqual(
            edits_service.get_edits_for_project(str(self.project.id)), []
        )

    def test_import_creates_the_tasks_of_rows_before_a_failure(self):
        # The tasks were created once the whole file was imported: a
        # rejected line left the edits imported before it without them,
        # and a new import does not create them.
        self.generate_fixture_task_type()
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_edit.id
        )
        self.upload_file(
            self.path,
            self.write_csv("Name,Edit\nOpening,\nEnding,Unknown\n"),
            code=400,
        )

        edits = edits_service.get_edits_for_project(str(self.project.id))
        self.assertEqual([edit["name"] for edit in edits], ["Opening"])
        self.assertEqual(
            [
                (str(task.entity_id), str(task.task_type_id))
                for task in Task.query.all()
            ],
            [(edits[0]["id"], str(self.task_type_edit.id))],
        )

    def test_an_existing_edit_changes_with_the_update_option_only(self):
        self.upload_file(
            self.path, self.write_csv("Name,Description\nOpening,First\n")
        )
        self.upload_file(
            self.path, self.write_csv("Name,Description\nOpening,Second\n")
        )
        edits = edits_service.get_edits_for_project(str(self.project.id))
        self.assertEqual([edit["description"] for edit in edits], ["First"])

        self.upload_file(
            f"{self.path}?update=true",
            self.write_csv("Name,Description\nOpening,Third\n"),
        )
        edits = edits_service.get_edits_for_project(str(self.project.id))
        self.assertEqual(
            [(edit["name"], edit["description"]) for edit in edits],
            [("Opening", "Third")],
        )

    def test_import_reads_the_metadata_columns(self):
        self.generate_fixture_metadata_descriptor(entity_type="Edit")
        self.upload_file(
            self.path, self.write_csv("Name,Contractor\nOpening,value 1\n")
        )
        edits = edits_service.get_edits_for_project(str(self.project.id))
        self.assertEqual(edits[0]["data"], {"contractor": "value 1"})

    def test_import_sets_the_task_status_with_its_comment(self):
        self.generate_fixture_task_type()
        self.generate_fixture_task_status_wip()
        self.generate_fixture_task_status_done()
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_edit.id
        )
        self.upload_file(self.path, self.write_csv("Name,Edit\nOpening,wip\n"))
        task = Task.query.one()
        self.assertEqual(task.task_status_id, self.task_status_wip.id)
        self.assertEqual(Comment.query.count(), 1)

        # The same status again posts nothing.
        self.upload_file(
            f"{self.path}?update=true",
            self.write_csv("Name,Edit\nOpening,wip\n"),
        )
        self.assertEqual(Comment.query.count(), 1)

        self.upload_file(
            f"{self.path}?update=true",
            self.write_csv("Name,Edit,Edit comment\nOpening,Done,Approved\n"),
        )
        task = Task.get(task.id)
        self.assertEqual(task.task_status_id, self.task_status_done.id)
        self.assertEqual(
            sorted(comment.text for comment in Comment.query.all()),
            ["", "Approved"],
        )

    def generate_namesake_task_statuses(self):
        """
        Create an edit with its task, and statuses that share a name, the
        wrong ones first: the database returns them in this order. Return the
        IDs of the statuses by short name.
        """
        self.enable_edit_tasks()
        self.upload_file(self.path, self.write_csv("Name\nOpening\n"))
        task_statuses = {
            short_name: TaskStatus.create(
                name=name, short_name=short_name, color="#FFFFFF", **values
            )
            for name, short_name, values in (
                ("Approved", "approved", {"for_concept": True}),
                ("Retake", "retake", {"archived": True}),
                ("WIP", "IN", {"archived": True}),
                ("OK", "okay", {}),
                ("Delivered", "ok", {}),
                ("READY", "ready", {}),
                ("Retake", "RTK", {}),
                ("Done", "OK", {}),
                ("Wip", "wip", {}),
                ("Approved", "APP", {}),
                ("Ready", "RDY", {}),
                ("Review", "REV", {}),
                ("Review", "REV2", {}),
            )
        }
        # The statuses older than these columns hold no value in them.
        task_statuses["wip"].update({"archived": None, "for_concept": None})
        task_types_service.clear_task_status_cache(
            str(task_statuses["wip"].id)
        )
        return {
            short_name: str(task_status.id)
            for short_name, task_status in task_statuses.items()
        }

    def import_status(self, task_status_id, cell, comment=""):
        """
        Give the status to the task, then import the two cells with the update
        option. Return the short name of the status that the task gets.
        """
        task = Task.query.one()
        task.update({"task_status_id": task_status_id})
        self.upload_file(
            f"{self.path}?update=true",
            self.write_csv(
                f"Name,Edit,Edit comment\nOpening,{cell},{comment}\n"
            ),
        )
        return TaskStatus.get(Task.get(task.id).task_status_id).short_name

    def test_a_status_cell_finds_the_active_status_among_namesakes(self):
        task_statuses = self.generate_namesake_task_statuses()
        for current, cell, expected in (
            ("wip", "Retake", "RTK"),
            ("wip", "retake", "RTK"),
            ("retake", "Retake", "RTK"),
            ("RTK", "WIP", "wip"),
            # An archived status that has no active namesake.
            ("wip", "IN", "IN"),
            # The status of the concepts has the short name.
            ("wip", "approved", "APP"),
            # The short name of a status is the name of another one, and the
            # short name of a third one in another case.
            ("wip", "OK", "OK"),
            # Another status has this name and this short name in another case.
            ("ready", "Ready", "RDY"),
        ):
            with self.subTest(current=current, cell=cell):
                self.assertEqual(
                    self.import_status(task_statuses[current], cell), expected
                )

    def test_a_status_cell_finds_a_status_of_the_production_first(self):
        task_statuses = self.generate_namesake_task_statuses()
        for short_name in ("retake", "RTK"):
            projects_service.add_task_status_setting(
                self.project.id, task_statuses[short_name]
            )
            self.assertEqual(
                self.import_status(task_statuses["wip"], "Retake"), short_name
            )

        # The production lists a status of the concepts for its concepts only.
        projects_service.add_task_status_setting(
            self.project.id, task_statuses["approved"]
        )
        self.assertEqual(
            self.import_status(task_statuses["wip"], "Approved"), "APP"
        )

        # The task type has its own list.
        projects_service.set_task_type_task_statuses(
            self.project.id,
            str(self.task_type_edit.id),
            [task_statuses["retake"]],
        )
        self.assertEqual(
            self.import_status(task_statuses["wip"], "Retake"), "retake"
        )

    def test_a_task_keeps_the_status_that_its_cell_stands_for(self):
        task_statuses = self.generate_namesake_task_statuses()
        for short_name, cell in (
            # The exports write the short name.
            ("retake", "retake"),
            ("approved", "approved"),
            ("RTK", "RTK"),
            ("wip", "wip"),
            # Two active statuses have this name.
            ("REV", "Review"),
            ("REV2", "Review"),
        ):
            with self.subTest(short_name=short_name, cell=cell):
                self.assertEqual(
                    self.import_status(task_statuses[short_name], cell),
                    short_name,
                )
        self.assertEqual(Comment.query.all(), [])

        # A comment does not move the task either.
        self.assertEqual(
            self.import_status(task_statuses["retake"], "retake", "Too dark"),
            "retake",
        )
        self.assertEqual(
            [comment.text for comment in Comment.query.all()], ["Too dark"]
        )

    def test_a_status_not_available_for_the_task_type_stops_the_import(self):
        self.generate_fixture_task_type()
        self.generate_fixture_task_status_wip()
        self.generate_fixture_task_status_done()
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_edit.id
        )
        projects_service.set_task_type_task_statuses(
            self.project.id,
            str(self.task_type_edit.id),
            [str(self.task_status_wip.id)],
        )
        result = self.upload_file(
            self.path,
            self.write_csv("Name,Edit\nOpening,wip\nEnding,Done\n"),
            code=400,
        )
        self.assertEqual(result["line_number"], 3)
        self.assertEqual(result["imported_rows"], 1)
        self.assertIn("not available", result["message"])
        self.assertEqual(Comment.query.count(), 1)

    def test_import_assigns_the_people_of_the_assignations_column(self):
        self.generate_fixture_task_type()
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_edit.id
        )
        self.generate_fixture_person()
        csv_path = self.write_csv(
            'Name,Edit,Edit assignations\nOpening,,"John Doe, John Did"\n'
            "Ending,,\n"
        )
        self.upload_file(self.path, csv_path)

        tasks = {
            edits_service.get_edit(str(task.entity_id))["name"]: task
            for task in Task.query.all()
        }
        self.assertEqual(
            sorted(str(person.id) for person in tasks["Opening"].assignees),
            sorted([str(self.person.id), self.user["id"]]),
        )
        self.assertEqual(tasks["Ending"].assignees, [])
        # Assignations alone post no comment at the default status.
        self.assertEqual(Comment.query.all(), [])

        # The people already assigned are not assigned again.
        assigned = self.capture_events("task:assign")
        self.upload_file(f"{self.path}?update=true", csv_path)
        self.assertEqual(assigned, [])
        self.assertEqual(len(Task.get(tasks["Opening"].id).assignees), 2)

    def test_an_unknown_assignee_stops_the_import(self):
        self.generate_fixture_task_type()
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_edit.id
        )
        result = self.upload_file(
            self.path,
            self.write_csv(
                "Name,Edit assignations\nOpening,\nEnding,Jane Roe\n"
            ),
            code=400,
        )
        self.assertEqual(result["line_number"], 3)
        self.assertEqual(result["message"], "Person not found for Jane Roe")
        self.assertEqual(result["imported_rows"], 1)

    def test_a_line_without_name_is_refused(self):
        # It created an edit named "".
        result = self.upload_file(
            self.path,
            self.write_csv("Name,Description\nOpening,First\n ,Second\n"),
            code=400,
        )
        self.assertEqual(result["line_number"], 3)
        self.assertEqual(result["message"], "Name cannot be empty")
        self.assertEqual(result["imported_rows"], 1)
        self.assertEqual(
            [
                edit["name"]
                for edit in edits_service.get_edits_for_project(
                    str(self.project.id)
                )
            ],
            ["Opening"],
        )

    def test_a_line_without_name_creates_no_episode(self):
        self.project.update({"production_type": "tvshow"})
        self.upload_file(
            self.path, self.write_csv("Name,Episode\n,E01\n"), code=400
        )
        self.assertEqual(
            shots_service.get_episodes({"project_id": self.project.id}), []
        )

    def test_a_line_of_an_existing_edit_is_not_read_without_update(self):
        # Kitsu shows such a line as one that changes nothing: an assignee
        # renamed since the export used to stop the import there.
        self.generate_fixture_task_type()
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_edit.id
        )
        self.upload_file(
            self.path, self.write_csv("Name,Description\nOpening,First\n")
        )

        self.upload_file(
            self.path,
            self.write_csv("Name,Edit assignations\nOpening,Nobody Known\n"),
        )

        self.assertEqual(
            [
                edit["name"]
                for edit in edits_service.get_edits_for_project(
                    str(self.project.id)
                )
            ],
            ["Opening"],
        )

    def test_an_empty_comment_cell_at_the_same_status_posts_no_comment(self):
        self.generate_fixture_task_type()
        self.generate_fixture_task_status_todo()
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_edit.id
        )
        self.upload_file(
            self.path,
            self.write_csv("Name,Edit,Edit comment\nOpening,todo,\n"),
        )

        task = Task.query.one()
        self.assertEqual(str(task.task_status_id), self.task_status_todo["id"])
        self.assertEqual(Comment.query.all(), [])

    def test_an_empty_comment_cell_posts_no_comment(self):
        self.generate_fixture_task_type()
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_edit.id
        )
        self.generate_fixture_person()
        self.upload_file(
            self.path,
            self.write_csv(
                "Name,Edit,Edit comment,Edit assignations\n"
                "Opening,,,John Doe\n"
            ),
        )

        task = Task.query.one()
        self.assertEqual(
            [str(person.id) for person in task.assignees],
            [str(self.person.id)],
        )
        self.assertEqual(Comment.query.all(), [])

    def enable_edit_tasks(self):
        self.generate_fixture_task_type()
        projects_service.add_task_type_setting(
            self.project.id, self.task_type_edit.id
        )

    def get_priorities(self):
        """
        Return the priority of each task, by the name of its edit.
        """
        return {
            edits_service.get_edit(str(task.entity_id))["name"]: task.priority
            for task in Task.query.all()
        }

    def test_a_new_edit_gets_the_priority_of_its_line(self):
        self.enable_edit_tasks()
        self.upload_file(
            self.path,
            self.write_csv("Name,Edit priority\nOpening,2\nEnding,\n"),
        )

        self.assertEqual(self.get_priorities(), {"Opening": 2, "Ending": 0})
        # A priority alone posts no comment at the default status.
        self.assertEqual(Comment.query.all(), [])

    def test_a_priority_reads_spaces_and_the_decimal_form_of_pandas(self):
        self.enable_edit_tasks()
        self.upload_file(
            self.path,
            self.write_csv("Name,Edit priority\nOpening, 3 \nEnding,2.0\n"),
        )

        self.assertEqual(self.get_priorities(), {"Opening": 3, "Ending": 2})

    def test_a_priority_that_is_not_from_0_to_3_stops_the_import(self):
        self.enable_edit_tasks()
        for value in (
            "High",
            "4",
            "-1",
            "2.5",
            "2,0",
            "nan",
            "inf",
            "1e0",
        ):
            with self.subTest(value=value):
                result = self.upload_file(
                    self.path,
                    self.write_csv(
                        f'Name,Edit priority\nOpening,1\nEnding,"{value}"\n'
                    ),
                    code=400,
                )
                self.assertEqual(result["line_number"], 3)
                self.assertEqual(result["imported_rows"], 1)
                self.assertEqual(
                    result["message"],
                    f"Invalid value in column 'Edit priority': '{value}' "
                    "(expected a whole number from 0 to 3)",
                )
                self.assertEqual(
                    [
                        edit["name"]
                        for edit in edits_service.get_edits_for_project(
                            str(self.project.id)
                        )
                    ],
                    ["Opening"],
                )

    def test_an_update_overwrites_the_priority(self):
        self.enable_edit_tasks()
        self.upload_file(self.path, self.write_csv("Name\nOpening\n"))

        for priority in (3, 0):
            self.upload_file(
                f"{self.path}?update=true",
                self.write_csv(f"Name,Edit priority\nOpening,{priority}\n"),
            )
            self.assertEqual(self.get_priorities(), {"Opening": priority})

    def test_an_empty_priority_cell_keeps_the_priority(self):
        self.enable_edit_tasks()
        self.upload_file(self.path, self.write_csv("Name\nOpening\n"))
        updated = self.capture_events("task:update")

        for priority in (3, 0, None):
            Task.query.one().update({"priority": priority})
            for content in (
                "Name,Edit priority\nOpening,\n",
                "Name,Description\nOpening,First\n",
            ):
                self.upload_file(
                    f"{self.path}?update=true", self.write_csv(content)
                )
                self.assertEqual(self.get_priorities(), {"Opening": priority})
        self.assertEqual(updated, [])

    def test_a_zero_writes_nothing_on_a_null_priority(self):
        self.enable_edit_tasks()
        self.upload_file(self.path, self.write_csv("Name\nOpening\n"))
        Task.query.one().update({"priority": None})
        updated = self.capture_events("task:update")
        self.upload_file(
            f"{self.path}?update=true",
            self.write_csv("Name,Edit priority\nOpening,0\n"),
        )

        self.assertEqual(self.get_priorities(), {"Opening": None})
        self.assertEqual(updated, [])

    def test_the_same_priority_again_updates_no_task(self):
        self.enable_edit_tasks()
        csv_path = self.write_csv("Name,Edit priority\nOpening,2\nEnding,0\n")
        self.upload_file(self.path, csv_path)
        updated = self.capture_events("task:update")
        self.upload_file(f"{self.path}?update=true", csv_path)

        self.assertEqual(self.get_priorities(), {"Opening": 2, "Ending": 0})
        self.assertEqual(updated, [])

    def test_a_priority_changes_nothing_without_update(self):
        self.enable_edit_tasks()
        self.upload_file(
            self.path, self.write_csv("Name,Edit priority\nOpening,1\n")
        )
        for value in ("3", "High"):
            self.upload_file(
                self.path,
                self.write_csv(f"Name,Edit priority\nOpening,{value}\n"),
            )

        self.assertEqual(self.get_priorities(), {"Opening": 1})

    def test_a_priority_alone_does_not_create_a_missing_task(self):
        self.generate_fixture_task_status_wip()
        self.upload_file(self.path, self.write_csv("Name\nOpening\nEnding\n"))
        self.enable_edit_tasks()

        self.upload_file(
            f"{self.path}?update=true",
            self.write_csv("Name,Edit priority\nOpening,2\nEnding,1\n"),
        )
        self.assertEqual(Task.query.all(), [])

        # A status or a comment creates it.
        self.upload_file(
            f"{self.path}?update=true",
            self.write_csv(
                "Name,Edit,Edit comment,Edit priority\n"
                "Opening,wip,,2\n"
                "Ending,,First pass,1\n"
            ),
        )
        self.assertEqual(self.get_priorities(), {"Opening": 2, "Ending": 1})

    def test_a_metadata_column_wins_over_a_priority_of_the_same_name(self):
        self.enable_edit_tasks()
        MetadataDescriptor.create(
            project_id=self.project.id,
            name="Edit priority",
            data_type="string",
            field_name="edit_priority",
            entity_type="Edit",
        )
        self.upload_file(
            self.path,
            self.write_csv("Name,Edit priority\nOpening,High\nEnding,2\n"),
        )

        self.assertEqual(
            {
                edit["name"]: edit["data"]
                for edit in edits_service.get_edits_for_project(
                    str(self.project.id)
                )
            },
            {
                "Opening": {"edit_priority": "High"},
                "Ending": {"edit_priority": "2"},
            },
        )
        self.assertEqual(self.get_priorities(), {"Opening": 0, "Ending": 0})
