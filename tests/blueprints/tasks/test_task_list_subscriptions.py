from tests.base import ApiDBTestCase
from zou.app.services import (
    projects_service,
    subscriptions_service,
    tasks_service,
)


class TaskListSubscriptionsTestCase(ApiDBTestCase):
    """
    Two tasks assigned to the caller and to an artist. The caller follows the
    first one only, the artist the second one only: each list must give the
    subscriptions of the caller, even when it shows the tasks of the artist.
    """

    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_fixture_asset()
        self.generate_fixture_task_status_wfa()
        self.generate_fixture_task_status_done()
        self.tasks = [
            self.generate_fixture_task(name="followed by the caller"),
            self.generate_fixture_task(name="followed by the artist"),
        ]
        self.artist_id = str(self.person.id)
        projects_service.add_team_member(str(self.project.id), self.user["id"])
        for task in self.tasks:
            tasks_service.assign_task(task.id, self.user["id"])
        self.set_status(self.task_status_wfa)

        mine, theirs = [str(task.id) for task in self.tasks]
        self.post(f"/actions/user/tasks/{mine}/subscribe", {})
        subscriptions_service.subscribe_to_task(self.artist_id, theirs)
        self.expected = {mine: True, theirs: False}

    def set_status(self, task_status):
        for task in self.tasks:
            task.update({"task_status_id": task_status.id})

    def assert_only_mine(self, tasks):
        self.assertEqual(
            {task["id"]: task.get("is_subscribed") for task in tasks},
            self.expected,
        )

    def test_my_tasks(self):
        self.assert_only_mine(self.get("/data/user/tasks"))

    def test_my_done_tasks(self):
        self.set_status(self.task_status_done)
        self.assert_only_mine(self.get("/data/user/done-tasks"))

    def test_my_tasks_to_check(self):
        self.assert_only_mine(self.get("/data/user/tasks-to-check"))
        page = self.get("/data/user/tasks-to-check?page=1")
        self.assert_only_mine(page["data"])

    def test_the_open_tasks(self):
        self.assert_only_mine(self.get("/data/tasks/open-tasks")["data"])

    def test_the_tasks_of_a_person(self):
        self.assert_only_mine(
            self.get(f"/data/persons/{self.artist_id}/tasks")
        )

    def test_the_done_tasks_of_a_person(self):
        self.set_status(self.task_status_done)
        self.assert_only_mine(
            self.get(f"/data/persons/{self.artist_id}/done-tasks")
        )
