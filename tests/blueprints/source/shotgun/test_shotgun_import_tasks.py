from tests.blueprints.source.shotgun.base import ShotgunTestCase
from zou.app import app
from zou.app.models.comment import Comment
from zou.app.models.person import Person
from zou.app.models.project import Project
from zou.app.models.task_status import TaskStatus
from zou.app.models.task_type import TaskType
from zou.app.services import (
    assets_service,
    comments_service,
    shots_service,
    tasks_service,
)


class ImportShotgunTaskTestCase(ShotgunTestCase):
    def setUp(self):
        super().setUp()
        self.load_fixture("persons")
        self.load_fixture("projects")
        self.load_fixture("status")
        self.load_fixture("steps")
        self.load_fixture("assets")
        self.load_fixture("sequences")
        self.load_fixture("shots")
        self.load_fixture("scenes")

    def load_task(self):
        self.sg_task = {
            "cached_display_name": "Shading",
            "created_by": {"id": 1, "name": "John Doe", "type": "HumanUser"},
            "due_date": None,
            "duration": 7200,
            "entity": {"id": 1, "name": "Sheep", "type": "Asset"},
            "id": 20,
            "project": {"id": 1, "name": "Agent327", "type": "Project"},
            "sg_description": "test description",
            "sg_sort_order": None,
            "sg_status_list": "wip",
            "start_date": None,
            "step": {"id": 1, "name": "Modeling Shading", "type": "Step"},
            "task_assignees": [
                {"id": 2, "name": "Ema Peel", "type": "HumanUser"}
            ],
            "type": "Task",
        }
        api_path = "/import/shotgun/tasks"
        self.tasks = self.post(api_path, [self.sg_task], 200)

    def load_sequence_task(self):
        self.sg_task = {
            "cached_display_name": "Previz",
            "created_by": {"id": 1, "name": "John Doe", "type": "HumanUser"},
            "due_date": None,
            "duration": 7200,
            "entity": {"id": 1, "name": "S01", "type": "Sequence"},
            "id": 20,
            "project": {"id": 1, "name": "Agent327", "type": "Project"},
            "sg_description": "test description",
            "sg_sort_order": None,
            "sg_status_list": "wip",
            "start_date": None,
            "step": {"id": 1, "name": "Modeling Shading", "type": "Step"},
            "task_assignees": [
                {"id": 2, "name": "Ema Peel", "type": "HumanUser"}
            ],
            "type": "Task",
        }

        api_path = "/import/shotgun/tasks"
        self.tasks = self.post(api_path, [self.sg_task], 200)

    def load_scene_task(self):
        self.sg_task = {
            "cached_display_name": "Layout",
            "created_by": {"id": 1, "name": "John Doe", "type": "HumanUser"},
            "due_date": None,
            "duration": 7200,
            "entity": {"id": 1, "name": "SC01", "type": "Scene"},
            "id": 20,
            "project": {"id": 1, "name": "Agent327", "type": "Project"},
            "sg_description": "test description",
            "sg_sort_order": None,
            "sg_status_list": "wip",
            "start_date": None,
            "step": {"id": 3, "name": "Layout", "type": "Step"},
            "task_assignees": [
                {"id": 2, "name": "Ema Peel", "type": "HumanUser"}
            ],
            "type": "Task",
        }
        api_path = "/import/shotgun/tasks"
        self.tasks = self.post(api_path, [self.sg_task], 200)

    def test_import_tasks(self):
        self.tasks = self.load_fixture("tasks")
        self.assertEqual(len(self.tasks), 2)

        self.tasks = self.get("data/tasks")
        self.assertEqual(len(self.tasks), 2)

    def test_import_tasks_twice(self):
        self.tasks = self.load_fixture("tasks")
        self.tasks = self.load_fixture("tasks")
        self.tasks = self.get("data/tasks")
        self.assertEqual(len(self.tasks), 2)

    def test_import_task(self):
        self.load_task()
        self.assertEqual(len(self.tasks), 1)

        self.tasks = self.get("data/tasks")
        self.assertEqual(len(self.tasks), 1)

        task = self.tasks[0]
        task = tasks_service.get_task(
            task["id"],
            relations=True,
        )
        project = Project.get_by(name=self.sg_task["project"]["name"])
        task_type = TaskType.get_by(name=self.sg_task["step"]["name"])
        task_status = TaskStatus.get_by(
            short_name=self.sg_task["sg_status_list"]
        )
        assets = assets_service.get_assets(
            {"shotgun_id": self.sg_task["entity"]["id"]}
        )
        entity = assets[0]
        assigner = Person.get_by(
            last_name=self.sg_task["created_by"]["name"].split(" ")[1]
        )
        assignee = Person.get_by(
            last_name=self.sg_task["task_assignees"][0]["name"].split(" ")[1]
        )

        self.assertEqual(task["name"], self.sg_task["cached_display_name"])
        self.assertEqual(task["duration"], self.sg_task["duration"])
        self.assertEqual(task["shotgun_id"], self.sg_task["id"])
        self.assertEqual(task["project_id"], str(project.id))
        self.assertEqual(task["task_type_id"], str(task_type.id))
        self.assertEqual(task["task_status_id"], str(task_status.id))
        self.assertEqual(task["entity_id"], entity["id"])
        self.assertEqual(task["assigner_id"], str(assigner.id))
        self.assertEqual(task["assignees"][0], str(assignee.id))

    def test_import_sequence_task(self):
        self.load_sequence_task()
        sequences = shots_service.get_sequences({"shotgun_id": 1})
        self.tasks = self.get(f"data/tasks?entity_id={sequences[0]['id']}")
        self.assertEqual(len(self.tasks), 1)

    def test_import_scene_task(self):
        self.load_scene_task()
        scenes = shots_service.get_scenes({"shotgun_id": 1})
        self.tasks = self.get(f"data/tasks?entity_id={scenes[0]['id']}")
        self.assertEqual(len(self.tasks), 1)

    def test_import_remove_task(self):
        self.load_task()
        api_path = "/import/shotgun/remove/task"
        sg_task = {"id": self.sg_task["id"]}
        self.tasks = self.get(f"data/tasks?shotgun_id={self.sg_task['id']}")
        task = self.tasks[0]

        response = self.post(api_path, sg_task, 200)
        self.assertEqual(response["removed_instance_id"], task["id"])
        self.tasks = self.get(f"data/tasks?shotgun_id={self.sg_task['id']}")
        self.assertEqual(self.tasks, [])

    def test_import_remove_task_with_a_note(self):
        """
        A task that carries a note is kept: the removal answers a failure,
        as for any refused removal, and the note keeps its task. These
        routes take no force, so the log does not advise it.
        """
        self.load_task()
        task = self.get(f"data/tasks?shotgun_id={self.sg_task['id']}")[0]
        person_id = self.get("data/persons")[0]["id"]
        comment = comments_service.new_comment(
            task["id"], task["task_status_id"], person_id, "Note"
        )

        with self.assertLogs(app.logger, "WARNING") as logs:
            response = self.post(
                "/import/shotgun/remove/task", {"id": self.sg_task["id"]}, 200
            )

        self.assertFalse(response["success"])
        self.assertEqual({r.levelname for r in logs.records}, {"WARNING"})
        self.assertNotIn("force", " ".join(logs.output))
        self.get(f"data/tasks/{task['id']}")
        self.assertIsNotNone(Comment.get(comment["id"]))

    def test_import_task_skips_unknown_assignees(self):
        sg_task = {
            "cached_display_name": "Shading",
            "created_by": {"id": 1, "name": "John Doe", "type": "HumanUser"},
            "due_date": None,
            "duration": 7200,
            "entity": {"id": 1, "name": "Sheep", "type": "Asset"},
            "id": 20,
            "project": {"id": 1, "name": "Agent327", "type": "Project"},
            "sg_description": "test description",
            "sg_sort_order": None,
            "sg_status_list": "wip",
            "start_date": None,
            "step": {"id": 1, "name": "Modeling Shading", "type": "Step"},
            "task_assignees": [
                {"id": 99, "name": "Unknown", "type": "HumanUser"},
                {"id": 1, "name": "Animators", "type": "Group"},
                {"id": 2, "name": "Ema Peel", "type": "HumanUser"},
            ],
            "type": "Task",
        }
        tasks = self.post("/import/shotgun/tasks", [sg_task], 200)
        self.assertEqual(len(tasks), 1)

        task = tasks_service.get_task(tasks[0]["id"], relations=True)
        assignee = Person.get_by(shotgun_id=2)
        self.assertEqual(task["assignees"], [str(assignee.id)])

    def test_a_task_with_an_unknown_link_is_skipped(self):
        self.load_task()
        for field, value in [
            ("sg_status_list", "unknown"),
            ("step", {"id": 999, "name": "Unknown", "type": "Step"}),
            ("project", {"id": 999, "name": "Unknown", "type": "Project"}),
            ("entity", {"id": 999, "name": "Unknown", "type": "Asset"}),
        ]:
            with self.subTest(field=field):
                sg_task = {**self.sg_task, "id": 21, field: value}
                tasks = self.post("/import/shotgun/tasks", [sg_task], 200)
                self.assertEqual(tasks, [])
