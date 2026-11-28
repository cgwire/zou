from tests.base import ApiDBTestCase
from zou.app.services import projects_service, tasks_service


class SequenceTasksTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_sequence()
        self.generate_fixture_person()
        self.generate_fixture_task_type()
        self.generate_fixture_sequence_task()
        self.person_id = str(self.person.id)

    def log_in_a_vendor_of_the_sequence(self):
        """
        Log in a vendor of the team assigned to the sequence task: the
        vendor passes the entity check of the sequence routes.
        """
        self.generate_fixture_user_vendor()
        vendor_id = self.user_vendor["id"]
        projects_service.add_team_member(self.project.id, vendor_id)
        tasks_service.assign_task(self.sequence_task.id, vendor_id)
        self.log_in_vendor()

    def test_a_vendor_gets_no_shot_tasks_of_a_sequence(self):
        self.log_in_a_vendor_of_the_sequence()
        self.get(f"data/sequences/{self.sequence.id}/shot-tasks", 403)

    def test_a_vendor_gets_only_their_tasks_of_a_sequence(self):
        other_task_id = str(self.sequence_task.id)
        self.generate_fixture_sequence_task(name="Secondary")
        vendor_task_id = str(self.sequence_task.id)
        self.log_in_a_vendor_of_the_sequence()
        tasks = self.get(f"data/sequences/{self.sequence.id}/tasks")
        self.assertEqual([task["id"] for task in tasks], [vendor_task_id])
        self.assertNotEqual(other_task_id, vendor_task_id)

    def test_get_tasks_for_sequence(self):
        tasks = self.get(f"data/sequences/{self.sequence.id}/tasks")
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["id"], str(self.sequence_task.id))

    def test_get_sequences_and_tasks(self):
        self.generate_fixture_sequence_task(name="Secondary")
        sequences = self.get("data/sequences/with-tasks")
        self.assertEqual(len(sequences), 1)
        self.assertEqual(len(sequences[0]["tasks"]), 2)
        self.assertEqual(
            sequences[0]["tasks"][0]["assignees"][0], self.person_id
        )
        self.assertEqual(sequences[0]["name"], "S01")

    def test_get_sequences_and_tasks_include_task_data(self):
        self.sequence_task.update({"data": {"render_layer": "bg"}})
        sequences = self.get("data/sequences/with-tasks")
        self.assertEqual(
            sequences[0]["tasks"][0]["data"], {"render_layer": "bg"}
        )

    def test_get_task_types_for_sequence(self):
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()
        task_types = self.get(f"/data/sequences/{self.sequence.id}/task-types")
        self.assertEqual(len(task_types), 1)
        self.assertEqual(task_types[0]["id"], str(self.task_type_animation.id))

    def test_get_sequences_and_tasks_all_episodes(self):
        project_id = str(self.sequence.project_id)
        sequences = self.get(
            f"data/sequences/with-tasks?project_id={project_id}&episode_id=all"
        )
        self.assertEqual(len(sequences), 1)
        self.assertEqual(sequences[0]["name"], "S01")
