from tests.base import ApiDBTestCase
from zou.app.services import projects_service, tasks_service


class EpisodeTasksTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_episode()
        self.generate_fixture_person()
        self.generate_fixture_task_type()
        self.generate_fixture_episode_task()
        self.person_id = str(self.person.id)

    def test_a_vendor_gets_no_shot_or_asset_tasks_of_an_episode(self):
        # The vendor passes the entity check through the episode task.
        self.generate_fixture_user_vendor()
        vendor_id = self.user_vendor["id"]
        projects_service.add_team_member(self.project.id, vendor_id)
        tasks_service.assign_task(self.episode_task.id, vendor_id)
        self.log_in_vendor()
        for route in ["shot-tasks", "asset-tasks"]:
            with self.subTest(route=route):
                self.get(f"data/episodes/{self.episode.id}/{route}", 403)

    def test_get_tasks_for_episode(self):
        tasks = self.get(f"data/episodes/{self.episode.id}/tasks")
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["id"], str(self.episode_task.id))

    def test_get_episodes_and_tasks(self):
        self.generate_fixture_episode_task(name="Secondary")
        episodes = self.get("data/episodes/with-tasks")
        self.assertEqual(len(episodes), 1)
        self.assertEqual(len(episodes[0]["tasks"]), 2)
        self.assertEqual(
            episodes[0]["tasks"][0]["assignees"][0], self.person_id
        )
        self.assertEqual(episodes[0]["name"], "E01")

    def test_get_task_types_for_episode(self):
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()
        task_types = self.get(f"/data/episodes/{self.episode.id}/task-types")
        self.assertEqual(len(task_types), 1)
        self.assertEqual(task_types[0]["id"], str(self.task_type_animation.id))
