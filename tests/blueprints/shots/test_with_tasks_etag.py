from unittest import mock

from tests.base import ApiDBTestCase
from zou import __version__
from zou.app.services import (
    subscriptions_service,
)


class WithTasksConditionalGetTestCase(ApiDBTestCase):
    """
    The conditional GET contract of the with-tasks boards kitsu polls.
    The validator must move with everything the payload embeds: the
    entities themselves, their parents' names, the tasks and the
    caller's subscriptions.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.project_id = str(self.project.id)
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot("SH01")
        self.generate_fixture_asset()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.shot_task = self.generate_fixture_shot_task()
        self.shots_path = f"data/shots/with-tasks?project_id={self.project_id}"
        # First hits lazily create missing entity types, which moves the
        # fingerprint once: warm the boards up so the tests observe the
        # steady state, as production does.
        self.get_response(self.shots_path)
        self.get_response(
            f"data/assets/with-tasks?project_id={self.project_id}"
        )

    def get_response(self, path, headers=None):
        return self.app.get(
            path, headers={**self.base_headers, **(headers or {})}
        )

    def get_etag(self, path):
        response = self.get_response(path)
        self.assertEqual(response.status_code, 200)
        etag = response.headers.get("ETag")
        self.assertIsNotNone(etag)
        return etag

    def test_the_board_carries_a_validator_when_project_scoped(self):
        response = self.get_response(self.shots_path)
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.headers.get("ETag"))
        cache_control = response.headers.get("Cache-Control", "")
        self.assertIn("private", cache_control)
        self.assertIn("no-cache", cache_control)
        unscoped = self.get_response("data/shots/with-tasks")
        self.assertIsNone(unscoped.headers.get("ETag"))

    def test_an_unchanged_board_answers_304(self):
        etag = self.get_etag(self.shots_path)
        second = self.get_response(
            self.shots_path, headers={"If-None-Match": etag}
        )
        self.assertEqual(second.status_code, 304)
        self.assertEqual(second.get_data(), b"")

    def test_the_board_validator_is_weak(self):
        # The validator comes from the inputs of the response, not from
        # its bytes.
        self.assertTrue(self.get_etag(self.shots_path).startswith('W/"'))

    def test_a_validator_weakened_by_a_proxy_answers_304(self):
        # Zou sends the validator weak, and nginx makes a strong one weak
        # when it gzips. Thus, the browser sends it back with the W/ prefix.
        # The 304 has the same validator as the 200 (RFC 9110, section
        # 15.4.5).
        for path in (
            f"{self.shots_path}&stream=true&compact=true",
            f"data/assets/with-tasks?project_id={self.project_id}"
            "&stream=true&compact=true",
        ):
            with self.subTest(path=path):
                first = self.get_response(path)
                self.assertEqual(first.status_code, 200)
                self.assertEqual(first.mimetype, "application/x-ndjson")
                first.get_data()
                tag = first.headers["ETag"].removeprefix("W/")
                second = self.get_response(
                    path, headers={"If-None-Match": f"W/{tag}"}
                )
                self.assertEqual(second.status_code, 304)
                self.assertEqual(
                    second.headers.get("ETag"), first.headers["ETag"]
                )

    def test_a_strong_validator_still_answers_304(self):
        # The weak comparison ignores the W/ prefix. Thus, the same tag
        # without it also matches.
        tag = self.get_etag(self.shots_path).removeprefix("W/")
        second = self.get_response(
            self.shots_path, headers={"If-None-Match": tag}
        )
        self.assertEqual(second.status_code, 304)

    def test_a_parent_rename_invalidates_the_board(self):
        etag = self.get_etag(self.shots_path)
        self.sequence.update({"name": "SQ_RENAMED"})
        second = self.get_response(
            self.shots_path, headers={"If-None-Match": etag}
        )
        self.assertEqual(second.status_code, 200)

    def test_a_subscription_invalidates_the_board(self):
        etag = self.get_etag(self.shots_path)
        subscriptions_service.subscribe_to_task(
            self.user["id"], str(self.shot_task.id)
        )
        second = self.get_response(
            self.shots_path, headers={"If-None-Match": etag}
        )
        self.assertEqual(second.status_code, 200)

    def test_a_zou_update_invalidates_the_board(self):
        # A Zou update can change the board for the same data, for example
        # with a new field. Most releases change only the last number of the
        # version.
        prefix, last = __version__.rsplit(".", 1)
        next_version = f"{prefix}.{int(last) + 1}"
        etag = self.get_etag(self.shots_path)
        with mock.patch("zou.app.utils.http_cache.__version__", next_version):
            second = self.get_response(
                self.shots_path, headers={"If-None-Match": etag}
            )
        self.assertEqual(second.status_code, 200)
        self.assertNotIn(second.headers.get("ETag"), (None, etag))
        third = self.get_response(
            self.shots_path, headers={"If-None-Match": etag}
        )
        self.assertEqual(third.status_code, 304)

    def test_the_compact_board_honors_the_validator_too(self):
        path = f"{self.shots_path}&compact=true"
        etag = self.get_etag(path)
        second = self.get_response(path, headers={"If-None-Match": etag})
        self.assertEqual(second.status_code, 304)

    def test_the_assets_board_carries_the_same_contract(self):
        path = f"data/assets/with-tasks?project_id={self.project_id}"
        etag = self.get_etag(path)
        second = self.get_response(path, headers={"If-None-Match": etag})
        self.assertEqual(second.status_code, 304)
        self.asset.update({"name": "Zebra"})
        third = self.get_response(path, headers={"If-None-Match": etag})
        self.assertEqual(third.status_code, 200)
