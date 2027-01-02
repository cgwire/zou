import datetime
import json
from unittest import mock

from sqlalchemy.exc import IntegrityError

from tests.base import ApiDBTestCase
from zou.app import app
from zou.app.models.comment import Comment
from zou.app.models.person import Person
from zou.app.models.task import Task
from zou.app.models.task_type import TaskType
from zou.app.models.time_spent import TimeSpent
from zou.app.services import (
    concepts_service,
    deletion_service,
    projects_service,
    tasks_service,
)
from zou.app.utils import fields


class TaskTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_person()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.assigner = Person(first_name="Ema", last_name="Peel")
        self.assigner.save()
        self.tasks = self.generate_data(
            Task,
            3,
            entities_out=[],
            project_id=self.project.id,
            task_type_id=self.task_type.id,
            task_status_id=self.task_status.id,
            entity_id=self.asset.id,
            assignees=[self.person],
            assigner_id=self.assigner.id,
        )

    def test_get_tasks(self):
        tasks = self.get("data/tasks")
        self.assertEqual(len(tasks), 3)

    def test_get_task(self):
        task = self.get_first("data/tasks?relations=true")
        task_again = self.get(f"data/tasks/{task['id']}")
        self.assertEqual(task, task_again)
        self.get_404(f"data/tasks/{fields.gen_uuid()}")

    def test_a_page_has_each_task_one_time_for_a_vendor_of_another_project(
        self,
    ):
        artist_id = self.generate_fixture_user_cg_artist()["id"]
        projects_service.add_team_member(self.project.id, artist_id)
        other_project = self.generate_fixture_project("Other")
        projects_service.add_team_member(other_project.id, artist_id, "vendor")
        self.log_in_cg_artist()
        page = self.get("data/tasks?page=1&limit=3")
        self.assertEqual(len(page["data"]), 3)
        self.assertEqual(page["total"], 3)

    def test_get_tasks_follows_the_role_held_on_the_project(self):
        artist_id = self.generate_fixture_user_cg_artist()["id"]
        projects_service.add_team_member(self.project.id, artist_id, "vendor")
        self.log_in_cg_artist()
        self.assertEqual(self.get("data/tasks"), [])
        tasks_service.assign_task(self.tasks[0].id, artist_id)
        self.assertEqual(len(self.get("data/tasks")), 1)

        projects_service.update_team_member_role(
            self.project.id, artist_id, "client"
        )
        tasks = self.get("data/tasks")
        self.assertEqual(len(tasks), 3)
        self.assertEqual({task["assigner_id"] for task in tasks}, {None})
        for query in ["estimation=0", f"assignees={artist_id}"]:
            self.get(f"data/tasks?{query}", 400)
        self.assertEqual(
            len(self.get(f"data/tasks?project_id={self.project.id}")), 3
        )

    def test_create_task(self):
        data = {
            "name": "Modeling arbre",
            "project_id": self.project.id,
            "task_type_id": self.task_type.id,
            "task_status_id": self.task_status.id,
            "entity_id": self.asset.id,
            "assignees": [str(self.person.id)],
            "assigner_id": self.assigner.id,
        }
        self.task = self.post("data/tasks", data)
        self.assertIsNotNone(self.task["id"])
        self.assertEqual(str(self.person.id), self.task["assignees"][0])

        self.assertEqual(len(self.get("data/tasks")), 4)

        # A body carrying no assignees is accepted, the task just has none.
        del data["assignees"]
        data["name"] = "Task without assignees"
        task = self.post("data/tasks", data)
        self.assertEqual(task["assignees"], [])
        self.assertEqual(len(self.get("data/tasks")), 5)

    def test_create_task_without_name_defaults_to_main(self):
        data = {
            "project_id": self.project.id,
            "task_type_id": self.task_type.id,
            "task_status_id": self.task_status.id,
            "entity_id": self.asset.id,
            "assigner_id": self.assigner.id,
        }
        task = self.post("data/tasks", data)
        self.assertEqual(task["name"], "main")

    def test_create_task_refuses_an_incomplete_body(self):
        data = {
            "project_id": self.project.id,
            "task_status_id": self.task_status.id,
            "entity_id": self.asset.id,
        }
        self.post("data/tasks", data, 400)
        data["task_type_id"] = self.task_type.id
        del data["entity_id"]
        self.post("data/tasks", data, 400)
        data["entity_id"] = self.asset.id
        data["assignees"] = str(self.person.id)
        self.post("data/tasks", data, 400)

    def test_create_task_with_bad_references(self):
        """
        Assignees that are not IDs used to give a 500, and every database
        refusal, a missing status included, answered "Task already exists."
        """
        data = {
            "name": "Modeling arbre",
            "task_type_id": self.task_type.id,
            "task_status_id": self.task_status.id,
            "entity_id": self.asset.id,
            "assignees": ["abc"],
        }
        result = self.post("data/tasks", data, 400)
        self.assertEqual(
            result["message"], "assignees must be a list of person IDs."
        )
        del data["assignees"]
        data["task_status_id"] = fields.gen_uuid()
        result = self.post("data/tasks", data, 400)
        self.assertEqual(
            result["message"],
            "The change conflicts with records referencing this one.",
        )

    def test_create_task_refuses_a_bad_date(self):
        data = {
            "task_type_id": self.task_type.id,
            "task_status_id": self.task_status.id,
            "entity_id": self.asset.id,
            "due_date": "infinity",
        }
        result = self.post("data/tasks", data, 400)
        self.assertIn("Invalid date format", result["message"])
        self.assertEqual(len(self.get("data/tasks")), 3)

    def test_create_task_twice(self):
        data = {
            "name": "Modeling arbre",
            "task_type_id": self.task_type.id,
            "task_status_id": self.task_status.id,
            "entity_id": self.asset.id,
        }
        self.post("data/tasks", data)
        result = self.post("data/tasks", data, 400)
        self.assertEqual(result["message"], "Task already exists.")

    def test_create_task_requires_a_manager_of_the_entity_project(self):
        data = {
            "task_type_id": self.task_type.id,
            "task_status_id": self.task_status.id,
            "entity_id": self.asset.id,
        }
        self.generate_fixture_user_manager()
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            self.project.id, self.user_cg_artist["id"]
        )
        self.log_in_manager()
        self.post("data/tasks", data, 403)
        self.log_in_cg_artist()
        self.post("data/tasks", data, 403)

        projects_service.add_team_member(
            self.project.id, self.user_manager["id"]
        )
        self.log_in_manager()
        project_id = str(self.project.id)
        data["project_id"] = self.generate_fixture_project("Other").id
        task = self.post("data/tasks", data)
        self.assertEqual(task["project_id"], project_id)

    def test_update_task(self):
        task = self.get_first("data/tasks")
        data = {"name": "Modeling arbre 2"}
        self.put(f"data/tasks/{task['id']}", data)
        task_again = self.get(f"data/tasks/{task['id']}")
        self.assertEqual(data["name"], task_again["name"])
        self.put_404(f"data/tasks/{fields.gen_uuid()}", data)

    def test_a_task_stays_on_its_entity(self):
        foreign = self.generate_fixture_sequence_standard()
        path = f"data/tasks/{self.tasks[0].id}"
        self.put(path, {"entity_id": str(foreign.id)})
        self.assertEqual(self.get(path)["entity_id"], str(self.asset.id))

    def test_a_status_set_on_the_task_sets_its_dates(self):
        done_status = self.generate_fixture_task_status_done()
        path = f"data/tasks/{self.tasks[0].id}"
        self.put(path, {"done_date": None, "end_date": None})
        received = self.capture_events("task:status-changed")
        # gazu sends the whole task back.
        task = self.put(
            path, {**self.get(path), "task_status_id": str(done_status.id)}
        )
        self.assertIsNotNone(task["done_date"])
        self.assertEqual(len(received), 1)

        task = self.put(
            path, {**task, "task_status_id": str(self.task_status.id)}
        )
        self.assertIsNone(task["done_date"])
        self.assertIsNone(task["end_date"])

    def test_update_task_refuses_an_assignee_without_id(self):
        task_id = str(self.tasks[0].id)
        tasks_service.assign_task(task_id, str(self.person.id))
        self.spare_fixtures_from_rollbacks()
        for assignee in ({}, {"id": None}, {"id": {}}, 5, True, ["x"]):
            with self.subTest(assignee=assignee):
                result = self.put(
                    f"data/tasks/{task_id}", {"assignees": [assignee]}, 400
                )
                self.assertIn("assignees", result["message"])
                task = self.get(f"data/tasks/{task_id}?relations=true")
                self.assertEqual(task["assignees"], [str(self.person.id)])

    def test_update_task_refuses_assignees_that_are_not_a_list(self):
        task_id = str(self.tasks[0].id)
        tasks_service.assign_task(task_id, str(self.person.id))
        self.spare_fixtures_from_rollbacks()
        for assignees in ({}, "", {"id": str(self.person.id)}):
            with self.subTest(assignees=assignees):
                result = self.put(
                    f"data/tasks/{task_id}", {"assignees": assignees}, 400
                )
                self.assertIn("assignees", result["message"])
                task = self.get(f"data/tasks/{task_id}?relations=true")
                self.assertEqual(task["assignees"], [str(self.person.id)])

    def test_delete_task(self):
        tasks = self.get("data/tasks")
        self.assertEqual(len(tasks), 3)
        task = tasks[0]
        self.delete(f"data/tasks/{task['id']}")
        tasks = self.get("data/tasks")
        self.assertEqual(len(tasks), 2)
        self.delete_404(f"data/tasks/{fields.gen_uuid()}")

    def test_delete_task_with_time_spents_without_force(self):
        """
        Without force, the database refuses to delete a task with time
        spents: the answer says to force the deletion, with no SQL.
        """
        task_id = str(self.tasks[0].id)
        TimeSpent.create(
            task_id=task_id,
            person_id=self.person.id,
            date=datetime.date(2024, 1, 1),
            duration=60,
        )
        result = json.loads(self.delete(f"data/tasks/{task_id}", 400))
        self.assertEqual(
            result["message"],
            "The task has comments, files, or other related data. "
            "Pass force=true to delete them with the task.",
        )

    def test_refused_task_deletion_says_to_force_it(self):
        """
        Without force, the database refuses to delete a task with related
        rows, here a time spent. That refusal is the expected answer: a
        warning in the logs, and a message that says how to delete the
        task, not the SQL of the refusal.
        """
        task_id = str(self.tasks[0].id)
        TimeSpent.create(
            person_id=self.person.id,
            task_id=task_id,
            date=datetime.date(2026, 11, 30),
            duration=3600,
        )
        self.spare_fixtures_from_rollbacks()
        with self.assertLogs(app.logger, "WARNING") as logs:
            body = self.delete(f"data/tasks/{task_id}", 400)
        self.assertEqual(
            json.loads(body)["message"],
            "The task has comments, files, or other related data. "
            "Pass force=true to delete them with the task.",
        )
        self.assertEqual({r.levelname for r in logs.records}, {"WARNING"})
        self.get(f"data/tasks/{task_id}")

    def test_unforced_deletion_keeps_a_commented_concept_task(self):
        """
        A comment on a concept makes no news, and a comment points to its
        task without a foreign key: with no assignee to notify, nothing
        stopped the deletion, and the comment stayed without its task.
        """
        concept_type = TaskType.create(
            name="Concept sketch",
            color="#FFFFFF",
            for_entity="Concept",
            department_id=self.task_type.department_id,
        )
        concept = concepts_service.create_concept(
            str(self.project.id), "Sketch"
        )
        task_id = str(
            Task.create(
                name="main",
                project_id=self.project.id,
                task_type_id=concept_type.id,
                task_status_id=self.task_status.id,
                entity_id=concept["id"],
            ).id
        )
        comment = self.post(
            f"actions/tasks/{task_id}/comment",
            {"task_status_id": str(self.task_status.id), "comment": "Done"},
        )
        self.spare_fixtures_from_rollbacks()

        body = self.delete(f"data/tasks/{task_id}", 400)

        self.assertEqual(
            json.loads(body)["message"],
            "The task has comments, files, or other related data. "
            "Pass force=true to delete them with the task.",
        )
        self.get(f"data/tasks/{task_id}")
        self.assertIsNotNone(Comment.get(comment["id"]))
        self.delete(f"data/tasks/{task_id}?force=true")
        self.assertIsNone(Comment.get(comment["id"]))

    def test_refused_forced_task_deletion_keeps_the_sql_out(self):
        """
        A forced deletion removes the related rows first, so a refusal
        means a link it misses: it stays an error in the logs, and the
        answer still carries no SQL.
        """
        task_id = str(self.tasks[0].id)
        refusal = IntegrityError(
            "DELETE FROM task WHERE task.id = %(id)s::UUID",
            {"id": task_id},
            Exception('violates foreign key constraint "news_task_id_fkey"'),
        )
        with mock.patch.object(
            deletion_service, "remove_task", side_effect=refusal
        ), self.assertLogs(app.logger, "ERROR"):
            body = self.delete(f"data/tasks/{task_id}?force=true", 400)
        self.assertEqual(
            json.loads(body)["message"],
            "The change conflicts with records referencing this one.",
        )

    def test_create_an_existing_task_is_an_expected_refusal(self):
        data = {
            "name": self.tasks[0].name,
            "task_type_id": self.task_type.id,
            "task_status_id": self.task_status.id,
            "entity_id": self.asset.id,
        }
        self.spare_fixtures_from_rollbacks()
        with self.assertLogs(app.logger, "WARNING") as logs:
            result = self.post("data/tasks", data, 400)
        self.assertEqual(result["message"], "Task already exists.")
        self.assertEqual({r.levelname for r in logs.records}, {"WARNING"})

    def test_filter_by_assignee(self):
        tasks = self.get(f"data/tasks?assignees={self.person.id}")
        self.assertEqual(len(tasks), 3)
