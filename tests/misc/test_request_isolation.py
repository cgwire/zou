from flask import g

from tests.base import ApiDBTestCase
from zou.app.services import persons_service, projects_service


class RequestIsolationTestCase(ApiDBTestCase):
    """
    The requests of a test share one application context, thus one flask.g.
    In production, each request gets its own. tests/base.py empties it at
    the start of each request, so that a test reads what its own request
    resolved, not what the previous one left.
    """

    def test_a_request_starts_without_the_previous_project_role(self):
        self.generate_fixture_project()
        self.generate_fixture_user_manager()
        projects_service.add_team_member(
            str(self.project.id), self.user_manager["id"]
        )
        self.log_in_manager()
        self.get(f"/data/projects/{self.project.id}")
        self.assertEqual(g.get("project_role"), "manager")

        self.log_in_admin()
        self.assertNotIn("project_role", g)

    def test_a_request_of_another_client_starts_with_an_empty_g(self):
        g.leftover = True
        self.flask_app.test_client().get("/")
        self.assertNotIn("leftover", g)

    def test_a_service_called_before_any_request_has_no_current_person(self):
        with self.assertRaises(RuntimeError):
            persons_service.get_current_user()

    def test_a_service_call_after_a_log_in_runs_as_that_person(self):
        self.generate_fixture_user_client()
        self.get("/data/projects")
        self.log_in_client()
        self.assertEqual(
            persons_service.get_current_user()["id"], self.user_client["id"]
        )
