import datetime

import meteorjson as json

from tests.base import ApiDBTestCase
from zou.app.models.notification import Notification
from zou.app.models.person import Person
from zou.app.models.project import Project
from zou.app.models.task import Task
from zou.app.services import (
    metadata_descriptors_service,
    notifications_service,
    persons_service,
    projects_service,
    task_types_service,
    tasks_service,
    time_spents_service,
)


class UserContextTestCase(ApiDBTestCase):
    """
    A production the caller is assigned tasks in, at every entity
    level. Holds no test of its own.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_person()
        self.generate_fixture_project_closed()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status_wip()
        self.generate_fixture_task_status_to_review()

        self.project_id = self.project.id

        self.task_dict = self.generate_fixture_task().serialize(relations=True)
        self.task_id = self.task.id
        self.sequence_dict = self.sequence.serialize()

        self.shot_task_dict = self.generate_fixture_shot_task().serialize(
            relations=True
        )
        self.task_type_dict = self.task_type_animation.serialize()
        self.shot_task_id = self.task.id

        self.asset_dict = self.asset.serialize(obj_type="Asset")
        self.maxDiff = None

        self.project_closed_id = self.project_closed.id
        self.user_id = self.user["id"]

    def assign_user(self, task_id):
        tasks_service.assign_task(task_id, self.user_id)
        project = Project.get(self.project_id)
        person = Person.get(self.user_id)
        project.team.append(person)
        project.save()

    def create_test_folder(self):
        return super().create_test_folder()


class UserEntityListingTestCase(UserContextTestCase):
    """
    What the caller may reach under a production: its sequences,
    episodes, shots, scenes and asset types, then the tasks and task
    types of each. All of them answer only for the entities the
    caller is assigned to.
    """

    def test_get_project_sequences(self):
        self.assign_user(self.shot_task.id)
        sequences = self.get(f"data/user/projects/{self.project.id}/sequences")
        self.assertEqual(len(sequences), 1)

    def test_get_project_episodes(self):
        self.assign_user(self.shot_task.id)
        episodes = self.get(f"data/user/projects/{self.project.id}/episodes")
        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes[0]["name"], "E01")
        self.assertEqual(episodes[0]["type"], "Episode")

    def test_get_sequence_shots(self):
        self.assign_user(self.shot_task.id)
        shots = self.get(f"data/user/sequences/{self.sequence.id}/shots")
        self.assertEqual(len(shots), 1)
        self.assertEqual(shots[0]["type"], "Shot")
        self.assertEqual(shots[0]["name"], "P01")

    def test_get_sequence_scenes(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_task()
        self.assign_user(self.scene_task.id)
        scenes = self.get(f"data/user/sequences/{self.sequence.id}/scenes")
        self.assertEqual(len(scenes), 1)
        self.assertEqual(scenes[0]["type"], "Scene")
        self.assertEqual(scenes[0]["name"], "SC01")

    def test_get_project_asset_types(self):
        task_id = self.task.id
        shot_task_id = self.shot_task.id
        self.generate_fixture_asset_types()
        self.generate_fixture_asset_character()
        self.generate_fixture_task("main", self.asset_character.id)
        task2_id = self.task.id
        self.generate_fixture_task("second", self.asset_character.id)
        task3_id = self.task.id

        asset_types = self.get(
            f"data/user/projects/{self.project.id}/asset-types"
        )
        self.assertEqual(asset_types, [])

        self.assign_user(task_id)
        self.assign_user(task2_id)
        self.assign_user(task3_id)
        self.assign_user(shot_task_id)
        asset_types = self.get(
            f"data/user/projects/{self.project.id}/asset-types"
        )
        self.assertEqual(len(asset_types), 2)

    def test_get_project_asset_types_assets(self):
        task_id = self.task.id
        assets = self.get(
            f"data/user/projects/{self.project.id}/asset-types/{self.asset_type.id}/assets"
        )
        self.assertEqual(assets, [])
        self.assign_user(task_id)

        assets = self.get(
            f"data/user/projects/{self.project.id}/asset-types/{self.asset_type.id}/assets"
        )
        self.assertEqual(len(assets), 1)

    def test_get_asset_tasks(self):
        path = f"data/user/assets/{self.asset.id}/tasks"
        task_id = self.task.id

        tasks = self.get(path)
        self.assertEqual(tasks, [])

        self.assign_user(task_id)
        tasks = self.get(path)
        self.assertEqual(len(tasks), 1)

    def test_get_shot_tasks(self):
        path = f"data/user/shots/{self.shot.id}/tasks"
        shot_task_id = self.shot_task.id

        tasks = self.get(path)
        self.assertEqual(tasks, [])

        self.assign_user(shot_task_id)
        tasks = self.get(path)
        self.assertEqual(len(tasks), 1)

    def test_get_scene_tasks(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_task()
        scene_task_id = self.scene_task.id
        path = f"data/user/scenes/{self.scene.id}/tasks"

        tasks = self.get(path)
        self.assertEqual(tasks, [])

        self.assign_user(scene_task_id)
        tasks = self.get(path)
        self.assertEqual(len(tasks), 1)

    def test_get_sequence_tasks(self):
        sequence_task = self.generate_fixture_task(
            "sequence task", self.sequence.id
        )
        path = f"data/user/sequences/{self.sequence.id}/tasks"

        self.assertEqual(self.get(path), [])

        self.assign_user(sequence_task.id)
        tasks = self.get(path)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["id"], str(sequence_task.id))

    def test_get_asset_task_types(self):
        path = f"data/user/assets/{self.asset.id}/task-types"
        task_id = self.task.id
        task_type_id = self.task_type.id

        task_types = self.get(path)
        self.assertEqual(task_types, [])

        self.assign_user(task_id)
        task_types = self.get(path)
        self.assertEqual(len(task_types), 1)
        self.assertEqual(task_types[0]["id"], str(task_type_id))

    def test_get_shot_task_types(self):
        path = f"data/user/shots/{self.shot.id}/task-types"
        shot_task_id = self.shot_task.id

        task_types = self.get(path)
        self.assertEqual(task_types, [])

        self.assign_user(shot_task_id)
        task_types = self.get(path)
        self.assertEqual(len(task_types), 1)

    def test_get_scene_task_types(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_task()
        path = f"data/user/scenes/{self.scene.id}/task-types"
        scene_task_id = self.scene_task.id

        task_types = self.get(path)
        self.assertEqual(task_types, [])

        self.assign_user(scene_task_id)
        task_types = self.get(path)
        self.assertEqual(len(task_types), 1)

    def test_get_sequence_task_types(self):
        sequence_task = self.generate_fixture_task(
            "sequence task", self.sequence.id
        )
        path = f"data/user/sequences/{self.sequence.id}/task-types"

        self.assertEqual(self.get(path), [])

        self.assign_user(sequence_task.id)
        task_types = self.get(path)
        self.assertEqual(len(task_types), 1)
        self.assertEqual(task_types[0]["id"], str(sequence_task.task_type_id))


class UserWorkloadTestCase(UserContextTestCase):
    """
    The caller's own work: the productions they are on, what is left
    to do, what is done, and the time they logged.
    """

    def test_get_open_projects(self):
        projects = self.get("data/user/projects/open")
        self.assertEqual(len(projects), 1)

        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        projects = self.get("data/user/projects/open")
        self.assertEqual(projects, [])

        project = Project.get(self.project_id)
        person = Person.get(self.user_cg_artist["id"])
        project.team.append(person)
        project.save()

        projects = self.get("data/user/projects/open")
        self.assertEqual(len(projects), 1)

        self.log_in_admin()
        projects = self.get("data/user/projects/open")
        self.assertEqual(len(projects), 1)

        project = Project.get(self.project_id)
        project.team[:] = []
        project.save()

        projects = self.get("data/user/projects/open")
        self.assertEqual(len(projects), 1)

        self.log_in_cg_artist()
        projects = self.get("data/user/projects/open")
        self.assertEqual(projects, [])

    def test_get_todos(self):
        task_id = self.task.id
        shot_task_id = self.shot_task.id

        path = "data/user/tasks/"
        tasks = self.get(path)
        self.assertEqual(tasks, [])

        self.assign_user(task_id)
        self.assign_user(shot_task_id)

        path = "data/user/tasks/"
        tasks = self.get(path)
        self.assertEqual(len(tasks), 2)

        tasks_service.update_task(
            shot_task_id,
            {
                "task_status_id": task_types_service.get_or_create_task_status(
                    "Done", "done", "#22d160", is_done=True
                )["id"]
            },
        )

        path = "data/user/tasks/"
        tasks = self.get(path)
        self.assertEqual(len(tasks), 1)

    def test_get_todos_bearer_only(self):
        # Regression for issue #1059: /data/user/tasks must work with a
        # bare JWT Bearer header, without any Flask-Principal session
        # cookie. Reproduces a script-style call (curl / gazu) where the
        # decorator ordering used to make permissions.require_person
        # raise 403 before jwt_required() had loaded the identity.
        self.assign_user(self.task.id)

        bearer_client = self.flask_app.test_client()
        headers = dict(self.base_headers)
        response = bearer_client.get("data/user/tasks", headers=headers)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(json.loads(response.data.decode("utf-8"))), 1)

    def test_get_done_tasks(self):
        task_id = self.task.id

        path = "data/user/done-tasks/"
        tasks = self.get(path)
        self.assertEqual(tasks, [])

        self.assign_user(task_id)

        path = "data/user/done-tasks/"
        tasks = self.get(path)
        self.assertEqual(tasks, [])

        done_status = task_types_service.get_or_create_task_status(
            "Done", "done", "#22d160", is_done=True
        )
        tasks_service.update_task(
            task_id, {"task_status_id": done_status["id"]}
        )

        path = "data/user/done-tasks/"
        tasks = self.get(path)
        self.assertEqual(len(tasks), 1)

    def test_get_tasks_to_check(self):
        tasks = self.get("data/user/tasks-to-check")
        self.assertEqual(tasks, [])

        feedback_status = task_types_service.get_or_create_task_status(
            "Waiting For Approval", "wfa", is_feedback_request=True
        )
        tasks_service.update_task(
            self.task_id, {"task_status_id": feedback_status["id"]}
        )

        tasks = self.get("data/user/tasks-to-check")
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["id"], str(self.task_id))

    def test_a_manager_of_this_project_only_gets_the_tasks_to_check(self):
        feedback_status = task_types_service.get_or_create_task_status(
            "Waiting For Approval", "wfa", is_feedback_request=True
        )
        tasks_service.update_task(
            self.task_id, {"task_status_id": feedback_status["id"]}
        )
        artist_id = self.generate_fixture_user_cg_artist()["id"]
        projects_service.add_team_member(self.project_id, artist_id, "manager")
        self.log_in_cg_artist()
        tasks = self.get("data/user/tasks-to-check")
        self.assertEqual([task["id"] for task in tasks], [str(self.task_id)])

    def test_get_tasks_to_check_paginated(self):
        feedback_status = task_types_service.get_or_create_task_status(
            "Waiting For Approval", "wfa", is_feedback_request=True
        )
        for task_id in [self.task_id, self.shot_task.id]:
            tasks_service.update_task(
                task_id, {"task_status_id": feedback_status["id"]}
            )

        result = self.get("data/user/tasks-to-check?page=1")
        self.assertEqual(len(result["data"]), 2)
        self.assertEqual(result["stats"]["total"], 2)
        self.assertIn("total_duration", result["stats"])
        self.assertIn("total_estimation", result["stats"])
        self.assertFalse(result["is_more"])

        result = self.get("data/user/tasks-to-check?page=1&limit=1")
        self.assertEqual(len(result["data"]), 1)
        self.assertEqual(result["stats"]["total"], 2)
        self.assertTrue(result["is_more"])
        first_id = result["data"][0]["id"]

        result = self.get("data/user/tasks-to-check?page=2&limit=1")
        self.assertEqual(len(result["data"]), 1)
        self.assertFalse(result["is_more"])
        self.assertNotEqual(result["data"][0]["id"], first_id)

        result = self.get(
            f"data/user/tasks-to-check?page=1&task_type_id={self.task_type.id}"
        )
        self.assertEqual(result["stats"]["total"], 1)
        self.assertEqual(result["data"][0]["id"], str(self.task_id))

        result = self.get(
            "data/user/tasks-to-check"
            "?page=1&project_id=00000000-0000-0000-0000-000000000000"
        )
        self.assertEqual(result["data"], [])
        self.assertEqual(result["stats"]["total"], 0)

        tasks_service.update_task(self.task_id, {"due_date": "2026-09-10"})
        tasks_service.update_task(
            self.shot_task.id, {"due_date": "2026-09-02"}
        )
        result = self.get("data/user/tasks-to-check?page=1&order_by=due_date")
        self.assertEqual(result["data"][0]["id"], str(self.shot_task.id))

        result = self.get(
            "data/user/tasks-to-check?page=1&due_date_since=2026-09-05"
        )
        self.assertEqual(result["stats"]["total"], 1)
        self.assertEqual(result["data"][0]["id"], str(self.task_id))

    def feedback_task_ids(self, *task_ids):
        """
        Switch given tasks (all of them when none is given) to a feedback
        status and return it.
        """
        feedback_status = task_types_service.get_or_create_task_status(
            "Waiting For Approval", "wfa", is_feedback_request=True
        )
        if not task_ids:
            task_ids = [self.task_id, self.shot_task.id]
        for task_id in task_ids:
            tasks_service.update_task(
                task_id, {"task_status_id": feedback_status["id"]}
            )
        return feedback_status

    def test_get_tasks_to_check_unassigned_person_filter(self):
        self.feedback_task_ids()
        self.task.assignees = []
        self.task.save()

        result = self.get(
            "data/user/tasks-to-check?page=1&person_id=unassigned"
        )
        self.assertEqual(result["stats"]["total"], 1)
        self.assertEqual(result["data"][0]["id"], str(self.task_id))

    def test_get_tasks_to_check_param_validation(self):
        """
        Malformed id and date filter values must answer 400, not surface a
        database error as a 500.
        """
        for path in (
            "data/user/tasks-to-check?page=1&project_id=abc",
            "data/user/tasks-to-check?page=1&task_type_id=abc",
            "data/user/tasks-to-check?page=1&task_status_id=abc",
            "data/user/tasks-to-check?page=1&episode_id=abc",
            "data/user/tasks-to-check?page=1&person_id=abc",
            "data/user/tasks-to-check?page=1&due_date_since=not-a-date",
            "data/user/tasks-to-check?page=1&due_date_until=not-a-date",
        ):
            self.get(path, 400)

    def test_get_tasks_to_check_limit_clamped(self):
        self.feedback_task_ids()

        result = self.get("data/user/tasks-to-check?page=1&limit=0")
        self.assertEqual(result["limit"], 1)
        self.assertEqual(len(result["data"]), 1)
        self.assertTrue(result["is_more"])

        result = self.get("data/user/tasks-to-check?page=2&limit=-3")
        self.assertEqual(result["limit"], 1)
        self.assertEqual(len(result["data"]), 1)
        self.assertFalse(result["is_more"])

    def test_get_tasks_to_check_episode_filter_matches_display(self):
        """
        The rows resolve their episode from the sequence chain, from the
        entity source id (episode scoped assets) and from the entity parent
        (sequence level tasks). The episode filter and the filter values
        must resolve the same way.
        """
        episode_id = str(self.episode.id)
        path = f"data/user/tasks-to-check?page=1&episode_id={episode_id}"

        # generate_fixture_task resets self.task_id: keep the asset task id
        asset_task_id = self.task_id
        sequence_task = self.generate_fixture_task(
            "seq task", self.sequence.id
        )
        self.asset.update({"source_id": self.episode.id})
        self.feedback_task_ids(sequence_task.id, asset_task_id)

        result = self.get(path)
        self.assertEqual(result["stats"]["total"], 2)

        values = self.get("data/user/tasks-to-check/filter-values")
        self.assertEqual(values["episode_ids"], [episode_id])

        self.feedback_task_ids(self.shot_task.id)
        result = self.get(path)
        self.assertEqual(result["stats"]["total"], 3)

    def test_get_tasks_to_check_as_artist(self):
        self.feedback_task_ids()
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()

        self.assertEqual(self.get("data/user/tasks-to-check"), [])

        result = self.get("data/user/tasks-to-check?page=0")
        self.assertEqual(result["page"], 1)
        self.assertEqual(result["data"], [])
        self.assertEqual(result["stats"]["total"], 0)
        self.assertFalse(result["is_more"])

        values = self.get("data/user/tasks-to-check/filter-values")
        self.assertEqual(values["person_ids"], [])

    def test_get_tasks_to_check_as_manager(self):
        self.feedback_task_ids()
        self.generate_fixture_user_manager()
        self.log_in_manager()

        result = self.get("data/user/tasks-to-check?page=1")
        self.assertEqual(result["stats"]["total"], 0)
        self.assertEqual(self.get("data/user/tasks-to-check"), [])

        projects_service.add_team_member(
            self.project_id, self.user_manager["id"]
        )
        result = self.get("data/user/tasks-to-check?page=1")
        self.assertEqual(result["stats"]["total"], 2)

    def test_get_tasks_to_check_as_supervisor(self):
        self.feedback_task_ids()
        self.generate_fixture_user_supervisor()
        supervisor = Person.get(self.user_supervisor["id"])
        supervisor.departments = [self.department]
        supervisor.save()
        projects_service.add_team_member(
            self.project_id, self.user_supervisor["id"]
        )
        self.log_in_supervisor()

        # the asset task belongs to the supervisor department, the shot
        # task belongs to the animation department
        result = self.get("data/user/tasks-to-check?page=1")
        self.assertEqual(result["stats"]["total"], 1)
        self.assertEqual(result["data"][0]["id"], str(self.task_id))

    def test_a_supervisor_checks_every_department_where_they_manage(self):
        feedback_status = self.feedback_task_ids()
        other = Project.create(
            name="Other", project_status_id=self.open_status.id
        )
        Task.create(
            name="Other",
            project_id=other.id,
            task_type_id=self.task_type_animation.id,
            task_status_id=feedback_status["id"],
            entity_id=self.shot.id,
        )
        self.generate_fixture_user_supervisor()
        supervisor = Person.get(self.user_supervisor["id"])
        supervisor.departments = [self.department]
        supervisor.save()
        projects_service.add_team_member(
            self.project_id, self.user_supervisor["id"]
        )
        projects_service.add_team_member(
            other.id, self.user_supervisor["id"], "manager"
        )
        self.log_in_supervisor()

        # the shot task of the supervised project belongs to the animation
        # department, the task of the managed project too
        tasks = self.get("data/user/tasks-to-check")
        self.assertEqual(
            {task["project_id"] for task in tasks},
            {str(self.project_id), str(other.id)},
        )
        self.assertEqual(len(tasks), 2)

    def test_get_tasks_to_check_filter_values_skips_entity_less_tasks(self):
        feedback_status = self.feedback_task_ids()
        task = Task.create(
            name="no entity",
            project_id=self.project_id,
            task_type_id=self.task_type.id,
            task_status_id=feedback_status["id"],
        )
        self.generate_fixture_user_cg_artist()
        tasks_service.assign_task(task.id, self.user_cg_artist["id"])

        values = self.get("data/user/tasks-to-check/filter-values")
        self.assertNotIn(self.user_cg_artist["id"], values["person_ids"])

    def test_get_tasks_to_check_filter_values(self):
        path = "data/user/tasks-to-check/filter-values"
        result = self.get(path)
        self.assertEqual(result["project_ids"], [])
        self.assertEqual(result["person_ids"], [])

        feedback_status = task_types_service.get_or_create_task_status(
            "Waiting For Approval", "wfa", is_feedback_request=True
        )
        for task_id in [self.task_id, self.shot_task.id]:
            tasks_service.update_task(
                task_id, {"task_status_id": feedback_status["id"]}
            )
        self.assign_user(self.task_id)

        result = self.get(path)
        self.assertEqual(result["project_ids"], [str(self.project_id)])
        self.assertEqual(
            result["task_type_ids"],
            sorted([str(self.task_type.id), str(self.task_type_animation.id)]),
        )
        self.assertEqual(
            result["task_status_ids"], [str(feedback_status["id"])]
        )
        self.assertEqual(result["episode_ids"], [str(self.episode.id)])
        # the shot task fixture is already assigned to self.person
        self.assertEqual(
            result["person_ids"],
            sorted([str(self.person.id), str(self.user_id)]),
        )

    def test_get_day_off(self):
        path = "data/user/day-offs/2026-08-05"
        self.assertEqual(self.get(path), {})

        self.generate_fixture_day_off("2026-08-05", person_id=self.user_id)

        day_off = self.get(path)
        self.assertEqual(day_off["person_id"], self.user_id)
        # A date the driver cannot cast is a 400, not a 500.
        self.get("data/user/day-offs/not-a-date", 400)

    def test_get_time_spents_for_date(self):
        path = "data/user/time-spents/2026-08-05"
        self.assertEqual(self.get(path), [])

        time_spents_service.create_or_update_time_spent(
            self.task_id, self.user_id, "2026-08-05", 3600
        )

        time_spents = self.get(path)
        self.assertEqual(len(time_spents), 1)
        self.assertEqual(time_spents[0]["duration"], 3600)
        # Another day sees nothing.
        self.assertEqual(self.get("data/user/time-spents/2026-08-06"), [])
        self.get("data/user/time-spents/not-a-date", 400)

    def test_get_task_time_spent_for_date(self):
        path = f"data/user/tasks/{self.task_id}/time-spents/2026-08-05"
        # Nothing logged on that day is a null, as the spec says.
        self.assertIsNone(self.get(path))

        time_spents_service.create_or_update_time_spent(
            self.task_id, self.user_id, "2026-08-05", 3600
        )

        time_spent = self.get(path)
        self.assertEqual(time_spent["duration"], 3600)
        self.assertEqual(time_spent["task_id"], str(self.task_id))
        self.get(f"data/user/tasks/{self.task_id}/time-spents/nope", 400)

    def test_get_time_spents_range(self):
        time_spents_service.create_or_update_time_spent(
            self.task_id, self.user_id, "2026-08-05", 3600
        )
        time_spents = self.get(
            "data/user/time-spents?start_date=2026-08-01&end_date=2026-08-31"
        )
        self.assertEqual(len(time_spents), 1)
        self.assertEqual(
            time_spents[0]["task_type_id"], str(self.task.task_type_id)
        )
        self.assertEqual(
            time_spents[0]["project_id"], str(self.task.project_id)
        )
        # Both bounds are required, one alone is a 400.
        self.get("data/user/time-spents?start_date=2026-08-01", 400)


class UserNotificationTestCase(UserContextTestCase):
    """
    What reaches the caller and what they chose to follow.
    """

    def test_add_logs(self):
        path = "/data/user/desktop-login-logs"

        date_1 = self.now()
        data = {"date": date_1}
        logs = self.get(path)
        self.assertEqual(logs, [])

        self.post(path, data)
        date_2 = self.now()
        data = {"date": date_2}
        self.post(path, data)

        logs = self.get(path)
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[0]["person_id"], str(self.user_id))
        self.assertEqual(logs[0]["date"], date_2)

        self.post(path, {"date": "2024-06-10T10:00:00.123456"})
        self.post(path, {"date": "not a date"}, 400)

    def test_get_notifications(self):
        person_id = str(self.person.id)
        tasks_service.assign_task(self.task.id, self.user_id)
        self.task_dict = self.task.serialize(relations=True)
        self.generate_fixture_comment()
        notifications_service.create_notifications_for_task_and_comment(
            self.task_dict, self.comment
        )
        path = "/data/user/notifications"
        notifications = self.get(path)
        self.assertEqual(len(notifications), 1)
        self.assertEqual(notifications[0]["author_id"], person_id)

    def test_a_client_of_this_project_only_has_its_comment_blanked(self):
        artist_id = self.generate_fixture_user_cg_artist()["id"]
        person_id = str(self.person.id)
        projects_service.add_team_member(self.project_id, artist_id)
        projects_service.add_team_member(self.project_id, person_id, "client")
        tasks_service.assign_task(self.task.id, artist_id)
        self.generate_fixture_comment()
        notifications_service.create_notifications_for_task_and_comment(
            self.task.serialize(relations=True), self.comment
        )
        self.log_in_cg_artist()
        (notification,) = self.get("/data/user/notifications")
        self.assertEqual(notification["author_id"], person_id)
        self.assertEqual(notification["comment_text"], "")

    def test_get_notification(self):
        tasks_service.assign_task(self.task.id, self.user_id)
        self.generate_fixture_comment()
        self.task_dict = self.task.serialize(relations=True)
        notifications_service.create_notifications_for_task_and_comment(
            self.task_dict, self.comment
        )
        path = "/data/user/notifications"
        notifications = self.get(path)
        notification = notifications[0]
        path = f"/data/user/notifications/{notification['id']}"
        notification_again = self.get(path)
        self.assertEqual(notification_again["id"], notification["id"])
        self.assertEqual(
            notification_again["full_entity_name"], "Props / Tree"
        )

    def test_a_notification_of_someone_else_is_not_found(self):
        notification_id = str(
            Notification.create(
                person_id=self.person.id,
                author_id=self.user_id,
                task_id=self.task.id,
                type="assignation",
            ).id
        )
        path = f"/data/user/notifications/{notification_id}"
        self.get_404(path)
        self.put_404(path, {"read": True})
        self.assertFalse(Notification.get(notification_id).read)

    def create_assignations(self, dates):
        return [
            str(
                Notification.create(
                    person_id=self.user_id,
                    author_id=self.person.id,
                    task_id=self.task.id,
                    type="assignation",
                    created_at=date,
                ).id
            )
            for date in dates
        ]

    def test_the_pages_of_notifications_reach_every_row(self):
        """
        A page starts before the date of the last row of the previous one.
        Tasks assigned in one batch share a second: the rows of that second
        left out of a page must come with the next one.
        """
        batch_second = datetime.datetime(2026, 1, 1, 12, 0, 0)
        ids = self.create_assignations(
            [
                batch_second + datetime.timedelta(seconds=index)
                for index in range(1, 99)
            ]
            + [
                batch_second + datetime.timedelta(microseconds=index)
                for index in range(5)
            ]
        )

        page = self.get("/data/user/notifications")
        self.assertEqual(len(page), 100)
        next_page = self.get(
            f"/data/user/notifications?before={page[-1]['created_at']}"
        )

        self.assertCountEqual([row["id"] for row in page + next_page], ids)

    def test_a_notification_date_keeps_its_format_on_a_round_second(self):
        """
        The clients sort these dates as strings, so they all need one format.
        """
        (notification_id,) = self.create_assignations(
            [datetime.datetime(2026, 1, 1, 12, 0, 0)]
        )
        date = "2026-01-01T12:00:00.000000"

        (notification,) = self.get("/data/user/notifications")
        self.assertEqual(notification["created_at"], date)
        notification = self.get(f"/data/user/notifications/{notification_id}")
        self.assertEqual(notification["created_at"], date)

    def test_mark_all_notifications_as_read(self):
        tasks_service.assign_task(self.task.id, self.user_id)
        self.generate_fixture_comment()
        notifications_service.create_notifications_for_task_and_comment(
            self.task.serialize(relations=True), self.comment
        )
        self.assertFalse(self.get("/data/user/notifications")[0]["read"])

        self.post("/actions/user/notifications/mark-all-as-read", {}, 200)

        self.assertTrue(self.get("/data/user/notifications")[0]["read"])

    def test_subscribe_task(self):
        recipients = notifications_service.get_notification_recipients(
            self.task_dict
        )
        self.assertNotIn(self.user_id, recipients)

        self.post(f"/actions/user/tasks/{self.task_dict['id']}/subscribe", {})
        recipients = notifications_service.get_notification_recipients(
            self.task_dict
        )
        self.assertIn(self.user_id, recipients)

    def test_unsubscribe_task(self):
        self.post(f"/actions/user/tasks/{self.task_dict['id']}/subscribe", {})
        self.delete(f"/actions/user/tasks/{self.task_dict['id']}/unsubscribe")
        recipients = notifications_service.get_notification_recipients(
            self.task_dict
        )
        self.assertNotIn(self.user_id, recipients)

    def test_subscribe_sequence(self):
        recipients = notifications_service.get_notification_recipients(
            self.shot_task_dict
        )
        self.assertNotIn(self.user_id, recipients)

        path = f'/actions/user/sequences/{self.sequence_dict["id"]}/task-types/{self.task_type_dict["id"]}/subscribe'
        self.post(path, {})

        recipients = notifications_service.get_notification_recipients(
            self.shot_task_dict
        )
        self.assertIn(self.user_id, recipients)

        subscribed_path = (
            f'/data/user/sequences/{self.sequence_dict["id"]}'
            f'/task-types/{self.task_type_dict["id"]}/subscribed'
        )
        self.assertTrue(self.get(subscribed_path))
        deprecated_path = (
            f'/data/user/entities/{self.sequence_dict["id"]}'
            f'/task-types/{self.task_type_dict["id"]}/subscribed'
        )
        self.assertTrue(self.get(deprecated_path))

    def test_unsubscribe_sequence(self):
        path = f'/actions/user/sequences/{self.sequence_dict["id"]}/task-types/{self.task_type_dict["id"]}/'
        self.post(path + "subscribe", {})
        self.delete(path + "unsubscribe")
        recipients = notifications_service.get_notification_recipients(
            self.shot_task_dict
        )
        self.assertNotIn(self.user_id, recipients)


class UserContextRoutesTestCase(UserContextTestCase):
    """
    The context payload itself, the single read the web client opens
    on.
    """

    def test_get_context(self):
        context = self.get("/data/user/context")
        self.assertEqual(len(context["projects"]), 1)
        self.assertEqual(len(context["persons"]), 3)
        self.assertEqual(context["notification_count"], 0)
        self.assertEqual(context["search_filters"], {})

    def test_get_metadata_columns(self):
        metadata_descriptors_service.add_metadata_descriptor(
            self.project_id, "asset", "test client", "string", [], True
        )
        metadata_descriptors_service.add_metadata_descriptor(
            self.project_id, "asset", "test", "string", [], False
        )
        self.generate_fixture_user_client()
        self.log_in_client()
        projects_service.add_team_member(
            self.project_id, self.user_client["id"]
        )
        context = self.get("/data/user/context")
        self.assertEqual(len(context["projects"]), 1)
        self.assertEqual(len(context["projects"][0]["descriptors"]), 1)
        self.assertEqual(
            context["projects"][0]["descriptors"][0]["name"], "test client"
        )

    def test_context_excludes_guests(self):
        """
        Guests created by the shared playlist flow must not show up
        in /data/user/context — they are not part of the studio team.
        """
        Person.create(
            first_name="Reviewer",
            last_name="One",
            email="guest-1@guest.kitsu",
            role="client",
            is_guest=True,
        )
        regular_count_before = len(persons_service.get_persons())

        context = self.get("/data/user/context")
        person_ids = [p["id"] for p in context["persons"]]
        self.assertEqual(len(person_ids), regular_count_before)
        self.assertFalse(
            any(
                p.get("is_guest")
                for p in context["persons"]
                if "is_guest" in p
            ),
            "context.persons leaked an is_guest=True person",
        )

    def test_clear_avatar(self):
        persons_service.update_person(self.user_id, {"has_avatar": True})
        self.assertTrue(persons_service.get_person(self.user_id)["has_avatar"])

        self.delete("/actions/user/clear-avatar")

        self.assertFalse(
            persons_service.get_person(self.user_id)["has_avatar"]
        )


class UserContextProjectRolesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.user_id = self.user["id"]
        projects_service.add_team_member(str(self.project.id), self.user_id)

    def test_context_exposes_explicit_project_roles(self):
        projects_service.update_team_member_role(
            str(self.project.id), self.user_id, "supervisor"
        )
        context = self.get("data/user/context")
        self.assertEqual(
            context["project_roles"],
            {str(self.project.id): "supervisor"},
        )

    def test_context_project_roles_empty_when_inherited(self):
        context = self.get("data/user/context")
        self.assertEqual(context["project_roles"], {})
