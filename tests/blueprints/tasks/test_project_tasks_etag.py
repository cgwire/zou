from unittest import mock

from tests.base import ApiDBTestCase
from zou import __version__
from zou.app.services import projects_service


class ProjectTasksConditionalGetTestCase(ApiDBTestCase):
    """
    The conditional GET contract of the project tasks listing: kitsu
    polls it, so an unchanged project must answer 304 from the freshness
    signal alone, and the validator must be bound to the caller so a
    role change or an account switch never validates someone else's
    payload.
    """

    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_fixture_asset()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.task = self.generate_fixture_task()
        self.path = f"/data/projects/{self.project.id}/tasks"

    def get_response(self, headers=None):
        return self.app.get(
            self.path, headers={**self.base_headers, **(headers or {})}
        )

    def test_the_listing_carries_a_validator(self):
        response = self.get_response()
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.headers.get("ETag"))
        cache_control = response.headers.get("Cache-Control", "")
        self.assertIn("private", cache_control)
        self.assertIn("no-cache", cache_control)

    def test_an_unchanged_project_answers_304(self):
        first = self.get_response()
        etag = first.headers.get("ETag")
        self.assertIsNotNone(etag)
        second = self.get_response(headers={"If-None-Match": etag})
        self.assertEqual(second.status_code, 304)
        self.assertEqual(second.get_data(), b"")

    def test_a_validator_weakened_by_a_proxy_answers_304(self):
        # Zou sends the validator weak, and nginx makes a strong one weak
        # when it gzips. Thus, the browser sends it back with the W/ prefix.
        # The 304 has the same validator as the 200 (RFC 9110, section
        # 15.4.5).
        first = self.get_response()
        self.assertEqual(first.status_code, 200)
        tag = first.headers["ETag"].removeprefix("W/")
        second = self.get_response(headers={"If-None-Match": f"W/{tag}"})
        self.assertEqual(second.status_code, 304)
        self.assertEqual(second.headers.get("ETag"), first.headers["ETag"])

    def test_a_task_change_invalidates_the_etag(self):
        first = self.get_response()
        etag = first.headers.get("ETag")
        self.assertIsNotNone(etag)
        self.task.update({"priority": 3})
        second = self.get_response(headers={"If-None-Match": etag})
        self.assertEqual(second.status_code, 200)

    def test_a_zou_update_invalidates_the_etag(self):
        # A Zou update can change the listing for the same data, for example
        # with a new field. Most releases change only the last number of the
        # version.
        prefix, last = __version__.rsplit(".", 1)
        next_version = f"{prefix}.{int(last) + 1}"
        first = self.get_response()
        etag = first.headers.get("ETag")
        self.assertIsNotNone(etag)
        with mock.patch("zou.app.utils.http_cache.__version__", next_version):
            second = self.get_response(headers={"If-None-Match": etag})
        self.assertEqual(second.status_code, 200)
        self.assertNotIn(second.headers.get("ETag"), (None, etag))
        third = self.get_response(headers={"If-None-Match": etag})
        self.assertEqual(third.status_code, 304)

    def test_the_validator_is_bound_to_the_caller(self):
        first = self.get_response()
        etag = first.headers.get("ETag")
        self.assertIsNotNone(etag)
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            str(self.project.id), self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()
        second = self.get_response(headers={"If-None-Match": etag})
        self.assertEqual(second.status_code, 200)

    def use_episode_listing(self):
        """
        Put a shot task in the episode E01, and filter the listing on E01.
        The episode E02 is the target of the moves.
        """
        self.episode_a = self.generate_fixture_episode("E01")
        self.sequence_a = self.generate_fixture_sequence(
            "SA", episode_id=self.episode_a.id
        )
        self.episode_b = self.generate_fixture_episode("E02")
        self.sequence_b = self.generate_fixture_sequence(
            "SB", episode_id=self.episode_b.id
        )
        self.shot = self.generate_fixture_shot(
            "SH01", sequence_id=self.sequence_a.id
        )
        self.shot_task = self.generate_fixture_shot_task()
        self.path = (
            f"/data/projects/{self.project.id}/tasks"
            f"?episode_id={self.episode_a.id}"
        )

    def get_task_ids(self, response):
        return [task["id"] for task in response.get_json()]

    def test_an_unchanged_episode_listing_answers_304(self):
        self.use_episode_listing()
        first = self.get_response()
        self.assertEqual(first.status_code, 200)
        second = self.get_response(
            headers={"If-None-Match": first.headers["ETag"]}
        )
        self.assertEqual(second.status_code, 304)

    def test_a_shot_moving_to_another_episode_invalidates_the_etag(self):
        self.use_episode_listing()
        first = self.get_response()
        self.assertIn(str(self.shot_task.id), self.get_task_ids(first))
        self.put(
            f"data/entities/{self.shot.id}",
            {"parent_id": str(self.sequence_b.id)},
        )
        second = self.get_response(
            headers={"If-None-Match": first.headers["ETag"]}
        )
        self.assertEqual(second.status_code, 200)
        self.assertNotIn(str(self.shot_task.id), self.get_task_ids(second))

    def test_a_sequence_moving_to_another_episode_invalidates_the_etag(self):
        self.use_episode_listing()
        first = self.get_response()
        self.assertIn(str(self.shot_task.id), self.get_task_ids(first))
        self.put(
            f"data/entities/{self.sequence_a.id}",
            {"parent_id": str(self.episode_b.id)},
        )
        second = self.get_response(
            headers={"If-None-Match": first.headers["ETag"]}
        )
        self.assertEqual(second.status_code, 200)
        self.assertNotIn(str(self.shot_task.id), self.get_task_ids(second))

    def test_closing_the_project_invalidates_the_etag_of_a_member(self):
        # For a member who is neither an admin nor a vendor, the episode
        # filter keeps only the open projects.
        self.use_episode_listing()
        self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            str(self.project.id), self.user_cg_artist["id"]
        )
        self.log_in_cg_artist()
        first = self.get_response()
        self.assertIn(str(self.shot_task.id), self.get_task_ids(first))
        self.generate_fixture_project_closed_status()
        self.project.update({"project_status_id": self.closed_status.id})
        second = self.get_response(
            headers={"If-None-Match": first.headers["ETag"]}
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(self.get_task_ids(second), [])

    def test_an_entity_move_keeps_the_etag_of_the_full_listing(self):
        # Without an episode, the listing reads only the tasks. Thus, an
        # entity move does not change it.
        self.use_episode_listing()
        self.path = f"/data/projects/{self.project.id}/tasks"
        first = self.get_response()
        self.put(
            f"data/entities/{self.shot.id}",
            {"parent_id": str(self.sequence_b.id)},
        )
        second = self.get_response(
            headers={"If-None-Match": first.headers["ETag"]}
        )
        self.assertEqual(second.status_code, 304)
