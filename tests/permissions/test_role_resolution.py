from unittest import mock

from flask import g

from tests.base import ApiDBTestCase
from tests.permissions.cases import DemotedRoleTestCase
from zou.app import app, db
from zou.app.models.event import ApiEvent
from zou.app.models.project import ProjectPersonLink
from zou.app.services import permissions_service, user_service
from zou.app.utils import permissions


class GetProjectRoleTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_person()

    def add_to_team(self, person, role=None):
        self.project.team.append(person)
        self.project.save()
        if role is not None:
            link = ProjectPersonLink.query.filter_by(
                project_id=self.project.id, person_id=person.id
            ).first()
            link.role = role
            db.session.commit()

    def test_explicit_link_role_wins(self):
        self.add_to_team(self.person, role="supervisor")
        self.assertEqual(
            permissions_service.get_project_role(
                str(self.person.id), str(self.project.id)
            ),
            "supervisor",
        )

    def test_null_link_role_inherits_global_role(self):
        self.add_to_team(self.person)
        self.assertEqual(
            permissions_service.get_project_role(
                str(self.person.id), str(self.project.id)
            ),
            self.person.role.code,
        )

    def test_no_link_falls_back_to_global_role(self):
        self.assertEqual(
            permissions_service.get_project_role(
                str(self.person.id), str(self.project.id)
            ),
            self.person.role.code,
        )

    def test_failed_membership_check_clears_the_role_slot(self):
        project_a = self.project
        self.add_to_team(self.person, role="supervisor")
        project_b = self.generate_fixture_project("Other project")
        current_user = self.person.serialize()
        with app.test_request_context():
            with mock.patch.object(
                user_service.persons_service,
                "get_current_user",
                return_value=current_user,
            ):
                self.assertTrue(
                    permissions_service.check_belong_to_project(
                        str(project_a.id)
                    )
                )
                self.assertEqual(g.get("project_role"), "supervisor")
                self.assertFalse(
                    permissions_service.check_belong_to_project(
                        str(project_b.id)
                    )
                )
                self.assertIsNone(g.get("project_role"))


class PermissionOverrideTestCase(ApiDBTestCase):
    def test_project_role_overrides_global_checks(self):
        with app.test_request_context():
            g.project_role = "manager"
            self.assertTrue(permissions.has_manager_permissions())
            self.assertFalse(permissions.has_supervisor_permissions())
            self.assertTrue(permissions.has_at_least_supervisor_permissions())
            self.assertFalse(permissions.has_client_permissions())

        with app.test_request_context():
            g.project_role = "user"
            self.assertFalse(permissions.has_manager_permissions())
            self.assertTrue(permissions.has_artist_permissions())

        with app.test_request_context():
            g.project_role = "vendor"
            self.assertTrue(permissions.has_vendor_permissions())
            self.assertFalse(permissions.has_at_least_supervisor_permissions())


class RoutesWithoutProjectTestCase(DemotedRoleTestCase):
    """
    A route that names no project finds no project role, so its checks read
    the global role. Its answer must still leave out the productions where
    the caller holds a weaker role.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_asset()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_task()
        self.paths = [
            f"data/persons/{self.person.id}/tasks",
            "data/tasks/open-tasks",
            "data/tasks/open-tasks/stats",
            "data/assets",
            "data/assets/with-tasks",
        ]

    def check_paths(self, is_visible):
        task_id = str(self.task.id)
        ids = [task_id, str(self.asset.id), str(self.task_type.id)]
        for path in self.paths:
            with self.subTest(path=path):
                body = str(self.get(path))
                self.assertEqual(any(id in body for id in ids), is_visible)

    def test_a_manager_of_the_project_reads_it(self):
        self.demote_manager("manager")
        self.check_paths(True)
        self.get("data/projects/news")

    def test_a_client_of_the_project_does_not_read_it(self):
        self.demote_manager("client")
        self.check_paths(False)
        self.get("data/projects/news", 403)

    def test_a_vendor_of_the_project_does_not_read_it(self):
        self.demote_manager("vendor")
        self.check_paths(False)
        self.get("data/projects/news", 403)
        self.get(f"data/projects/{self.project.id}/news", 403)
        self.get(
            f"data/projects/{self.project.id}/quotas/{self.task_type.id}", 403
        )

    def test_the_event_log_covers_the_managed_projects_only(self):
        ApiEvent.create(name="task:new", project_id=self.project.id, data={})
        self.demote_manager("user")
        self.assertEqual(self.get("data/events/last"), [])

    def test_the_search_masks_with_the_role_on_the_project(self):
        self.demote_manager("vendor")
        row = {
            "id": str(self.asset.id),
            "project_id": str(self.project.id),
            "data": {},
        }
        with mock.patch(
            "zou.app.blueprints.search.resources.index_service.search_assets",
            return_value=[row],
        ):
            results = self.post(
                "data/search",
                {"query": "tree", "index_names": ["assets"]},
                200,
            )
        self.assertEqual(results["assets"], [])
