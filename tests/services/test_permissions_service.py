# -*- coding: UTF-8 -*-
from contextlib import contextmanager

from flask import g
from flask_jwt_extended import verify_jwt_in_request
from sqlalchemy import event

from tests.base import ApiDBTestCase
from zou.app import app, db
from zou.app.exceptions import (
    CommentNotFoundException,
    PlaylistNotFoundException,
)
from zou.app.models.entity import Entity
from zou.app.models.project import ProjectPersonLink
from zou.app.services import (
    comments_service,
    entities_service,
    metadata_descriptors_service,
    permissions_service,
    persons_service,
    projects_service,
    task_types_service,
    tasks_service,
)
from zou.app.utils import permissions

UNKNOWN = "00000000-0000-0000-0000-000000000000"


class PermissionsTestCase(ApiDBTestCase):
    """
    Base for the access checks. Every one of them reads the role off the
    request, so each case runs inside a request context with a verified
    token, exactly as a route does. Monkey-patching get_current_user would
    let the has_*_permissions calls keep reading the admin the test case
    logs in as.
    """

    def setUp(self):
        super().setUp()

        self.generate_base_context()
        self.project_id = str(self.project.id)

    def a_user(self, role):
        """
        The fixture user of given role, created on demand.
        """
        return {
            "admin": lambda: self.user,
            "manager": self.generate_fixture_user_manager,
            "artist": self.generate_fixture_user_cg_artist,
            "client": self.generate_fixture_user_client,
            "vendor": self.generate_fixture_user_vendor,
            "supervisor": self.generate_fixture_user_supervisor,
        }[role]()

    def join_team(self, user, role=None):
        """
        Add given user to the production, optionally with a role of their
        own on it. Kept out of as_role on purpose: it writes to the
        database and outlives the request context it would be called from.
        """
        projects_service.add_team_member(
            self.project_id, user["id"], role=role
        )
        return user

    @contextmanager
    def as_role(self, role):
        """
        Run the body as the fixture user of given role, inside a request
        carrying their token. The log in leaves no project role behind.
        """
        user = self.a_user(role)
        self.log_in(user["email"])
        with app.test_request_context(headers=self.auth_headers):
            verify_jwt_in_request()
            yield user

    def denied(self):
        return self.assertRaises(permissions.PermissionDenied)


class ProjectAccessTestCase(PermissionsTestCase):
    """
    Belonging to a production, and the per-project role that belonging
    resolves. Everything else in this service is built on these two.
    """

    def test_get_project_role_falls_back_to_the_global_role(self):
        artist = self.a_user("artist")
        projects_service.add_team_member(self.project_id, artist["id"])

        self.assertEqual(
            permissions_service.get_project_role(
                artist["id"], self.project_id
            ),
            "user",
        )

    def test_get_project_role_prefers_the_role_set_on_the_team_link(self):
        artist = self.a_user("artist")
        projects_service.add_team_member(
            self.project_id, artist["id"], role="supervisor"
        )

        self.assertEqual(
            permissions_service.get_project_role(
                artist["id"], self.project_id
            ),
            "supervisor",
        )

    def test_get_project_role_of_someone_outside_the_team(self):
        artist = self.a_user("artist")

        self.assertEqual(
            permissions_service.get_project_role(
                artist["id"], self.project_id
            ),
            "user",
        )

    def test_check_belong_to_project(self):
        with self.as_role("artist"):
            self.assertFalse(
                permissions_service.check_belong_to_project(self.project_id)
            )

        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_belong_to_project(self.project_id)
            )

    def test_check_belong_to_project_leaves_the_team_rows_alone(self):
        """
        Every project access check runs it, thumbnails included. It used
        to load the project, which brings the whole person row of each
        team member along.
        """
        self.join_team(self.a_user("artist"))
        statements = []

        def record(conn, cursor, statement, parameters, context, many):
            statements.append(statement)

        with self.as_role("artist"):
            projects_service.clear_project_cache(self.project_id)
            event.listen(db.engine, "before_cursor_execute", record)
            try:
                permissions_service.check_belong_to_project(self.project_id)
            finally:
                event.remove(db.engine, "before_cursor_execute", record)

        self.assertTrue(statements)
        for statement in statements:
            self.assertNotIn("JOIN person", statement)
            self.assertNotIn("FROM project ", statement)

    def test_check_belong_to_project_without_a_project(self):
        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            self.assertFalse(permissions_service.check_belong_to_project(None))

    def test_belonging_resolves_the_role_the_next_checks_read(self):
        """
        The documented trap: a role set per project only applies once an
        access check has resolved it into the request. An artist promoted
        to manager on this production is a manager, and only afterwards.
        """
        self.join_team(self.a_user("artist"), role="manager")

        with self.as_role("artist"):
            self.assertFalse(permissions.has_manager_permissions())

            permissions_service.check_belong_to_project(self.project_id)

            self.assertTrue(permissions.has_manager_permissions())

    def test_a_failed_check_clears_the_resolved_role(self):
        """
        A request touching two productions must not carry the role of the
        first into the second.
        """
        self.join_team(self.a_user("artist"), role="manager")
        # generate_fixture_project repoints self.project_id on the way.
        here = self.project_id
        elsewhere = str(self.generate_fixture_project("Another").id)

        with self.as_role("artist"):
            permissions_service.check_belong_to_project(here)
            self.assertTrue(permissions.has_manager_permissions())

            permissions_service.check_belong_to_project(elsewhere)

            self.assertFalse(permissions.has_manager_permissions())

    def test_an_admin_check_clears_the_resolved_role(self):
        """
        An admin keeps the global role: a project role resolved before does
        not apply to what follows.
        """
        with self.as_role("admin"):
            g.project_role = "client"

            self.assertTrue(
                permissions_service.has_project_access(self.project_id)
            )

            self.assertIsNone(g.project_role)

    def test_resolve_project_role_only_resolves(self):
        # Same side effect, no access guarantee: it is for call sites that
        # enforce access later.
        self.join_team(self.a_user("artist"), role="supervisor")

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.resolve_project_role(self.project_id)
            )
            self.assertTrue(permissions.has_supervisor_permissions())

    def test_an_admin_keeps_the_global_role(self):
        # Admin is global only: a project slot never grants nor removes it.
        self.join_team(self.user, role="user")

        with self.as_role("admin"):
            permissions_service.check_belong_to_project(self.project_id)

            self.assertTrue(permissions.has_admin_permissions())

    def test_check_project_access(self):
        with self.as_role("artist"):
            self.assertFalse(
                permissions_service.has_project_access(self.project_id)
            )
            with self.denied():
                permissions_service.check_project_access(self.project_id)

        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_project_access(self.project_id)
            )

    def test_an_admin_reaches_a_production_they_are_not_in(self):
        with self.as_role("admin"):
            self.assertTrue(
                permissions_service.check_project_access(self.project_id)
            )

    def test_a_manager_outside_the_team_is_not_a_manager_of_it(self):
        with self.as_role("manager"):
            self.assertFalse(
                permissions_service.has_manager_project_access(self.project_id)
            )
            with self.denied():
                permissions_service.check_manager_project_access(
                    self.project_id
                )

    def test_an_artist_of_the_team_is_not_a_manager_of_it(self):
        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_manager_project_access(
                    self.project_id
                )

    def test_sharing_a_filter_is_a_project_manager_privilege(self):
        self.join_team(self.a_user("manager"))
        self.join_team(self.a_user("artist"))

        with self.as_role("manager"):
            self.assertTrue(
                permissions_service.can_share_filter(self.project_id)
            )
            # A filter of no production cannot be shared at all.
            self.assertFalse(permissions_service.can_share_filter(None))
        with self.as_role("artist"):
            self.assertFalse(
                permissions_service.can_share_filter(self.project_id)
            )

    def test_check_manager_project_access(self):
        self.join_team(self.a_user("manager"))

        with self.as_role("manager"):
            self.assertTrue(
                permissions_service.check_manager_project_access(
                    self.project_id
                )
            )

        with self.as_role("admin"):
            self.assertTrue(
                permissions_service.check_manager_project_access(
                    self.project_id
                )
            )

    def test_check_supervisor_project_access(self):
        self.join_team(self.a_user("supervisor"))

        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_supervisor_project_access(
                    self.project_id
                )
            )

    def test_a_supervisor_outside_the_team_is_refused(self):
        with self.as_role("supervisor"):
            with self.denied():
                permissions_service.check_supervisor_project_access(
                    self.project_id
                )

    def test_an_artist_of_the_team_is_not_a_supervisor_of_it(self):
        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_supervisor_project_access(
                    self.project_id
                )

    def test_block_access_to_vendor(self):
        self.join_team(self.a_user("vendor"))
        self.join_team(self.a_user("artist"))

        with self.as_role("vendor"):
            with self.denied():
                permissions_service.block_access_to_vendor()

        with self.as_role("artist"):
            self.assertTrue(permissions_service.block_access_to_vendor())


class PersonAccessTestCase(PermissionsTestCase):
    """
    The checks that name a person rather than a production.
    """

    def test_check_person_access(self):
        # Admin or self, and nothing else: not a manager, not a teammate.
        with self.as_role("admin"):
            self.assertTrue(
                permissions_service.check_person_access(
                    self.a_user("artist")["id"]
                )
            )

        self.join_team(self.a_user("manager"))

        with self.as_role("manager") as manager:
            self.assertTrue(
                permissions_service.check_person_access(manager["id"])
            )
            with self.denied():
                permissions_service.check_person_access(
                    self.a_user("artist")["id"]
                )

    def test_check_day_off_access(self):
        with self.as_role("artist") as artist:
            day_off = {"person_id": artist["id"]}
            self.assertTrue(permissions_service.check_day_off_access(day_off))

            with self.denied():
                permissions_service.check_day_off_access(
                    {"person_id": self.user["id"]}
                )

        with self.as_role("admin"):
            self.assertTrue(
                permissions_service.check_day_off_access(
                    {"person_id": self.a_user("artist")["id"]}
                )
            )

    def test_check_day_off_read_access_of_the_person_and_the_admins(self):
        with self.as_role("artist") as artist:
            self.assertTrue(
                permissions_service.check_day_off_read_access(artist["id"])
            )
            with self.denied():
                permissions_service.check_day_off_read_access(self.user["id"])

        with self.as_role("admin"):
            self.assertTrue(
                permissions_service.check_day_off_read_access(
                    self.a_user("artist")["id"]
                )
            )

    def test_check_day_off_read_access_of_a_manager(self):
        """
        A manager reads the leave of the team of their productions, with
        its description, and nothing of anybody else: not of a person
        outside their team, and nothing at all while on no team.
        """
        artist = self.join_team(self.a_user("artist"))
        outsider = self.a_user("client")

        with self.as_role("manager"):
            with self.denied():
                permissions_service.check_day_off_read_access(artist["id"])

        self.join_team(self.a_user("manager"))

        with self.as_role("manager"):
            self.assertTrue(
                permissions_service.check_day_off_read_access(artist["id"])
            )
            with self.denied():
                permissions_service.check_day_off_read_access(outsider["id"])

    def test_check_day_off_read_access_of_a_supervisor(self):
        """
        A supervisor reads the dates of the leave of the persons they
        supervise on their productions: everybody on the team while
        attached to no department, the persons sharing one of theirs
        otherwise.
        """
        artist = self.join_team(self.a_user("artist"))
        supervisor = self.join_team(self.a_user("supervisor"))
        animation = str(self.department_animation.id)

        with self.as_role("supervisor"):
            self.assertFalse(
                permissions_service.check_day_off_read_access(artist["id"])
            )

        persons_service.add_to_department(animation, supervisor["id"])

        with self.as_role("supervisor"):
            with self.denied():
                permissions_service.check_day_off_read_access(artist["id"])

        persons_service.add_to_department(animation, artist["id"])

        with self.as_role("supervisor"):
            self.assertFalse(
                permissions_service.check_day_off_read_access(artist["id"])
            )

    def test_check_day_off_read_access_follows_the_project_role(self):
        """
        The role held on the production is the one that counts: an artist
        made manager of it reads its leave, a manager demoted on it does
        not.
        """
        artist = self.join_team(self.a_user("artist"), role="manager")
        manager = self.join_team(self.a_user("manager"), role="user")

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_day_off_read_access(manager["id"])
            )

        with self.as_role("manager"):
            with self.denied():
                permissions_service.check_day_off_read_access(artist["id"])

    def test_get_day_off_readable_person_ids(self):
        """
        The same rule, read at once for a listing: everybody for an admin,
        oneself for an artist, the team with description for a manager,
        the supervised part of it, dates only, for a supervisor.
        """
        artist = self.join_team(self.a_user("artist"))
        manager = self.join_team(self.a_user("manager"))
        supervisor = self.join_team(self.a_user("supervisor"))
        self.a_user("client")
        animation = str(self.department_animation.id)
        persons_service.add_to_department(animation, artist["id"])
        persons_service.add_to_department(animation, supervisor["id"])
        persons_service.add_to_department(
            str(self.department.id), manager["id"]
        )

        with self.as_role("admin"):
            self.assertIsNone(
                permissions_service.get_day_off_readable_person_ids()
            )

        with self.as_role("artist"):
            self.assertEqual(
                permissions_service.get_day_off_readable_person_ids(),
                {artist["id"]: True},
            )

        with self.as_role("manager"):
            self.assertEqual(
                permissions_service.get_day_off_readable_person_ids(),
                {
                    artist["id"]: True,
                    manager["id"]: True,
                    supervisor["id"]: True,
                },
            )

        with self.as_role("supervisor"):
            self.assertEqual(
                permissions_service.get_day_off_readable_person_ids(),
                {artist["id"]: False, supervisor["id"]: True},
            )

    def test_check_person_is_not_bot(self):
        self.generate_fixture_person()
        person_id = str(self.person.id)
        self.assertTrue(permissions_service.check_person_is_not_bot(person_id))

        self.person.update({"is_bot": True})
        persons_service.clear_person_cache()

        with self.denied():
            permissions_service.check_person_is_not_bot(person_id)

    def test_a_bot_is_allowed_on_a_production_that_wants_one(self):
        self.generate_fixture_person()
        person_id = str(self.person.id)
        self.person.update({"is_bot": True})
        persons_service.clear_person_cache()

        with self.denied():
            permissions_service.check_person_is_not_bot(
                person_id, self.project_id
            )

        self.project.update({"is_bot_collaboration_enabled": True})

        self.assertTrue(
            permissions_service.check_person_is_not_bot(
                person_id, self.project_id
            )
        )


class TaskAccessTestCase(PermissionsTestCase):
    """
    Reaching a task, the entity behind it and the statuses it may be moved
    to.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_asset()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_task()
        # A second asset carrying its own task, so that a check naming one
        # of them has the other to reject. Both generators repoint the
        # attribute they name, hence the locals.
        task, asset = self.task, self.asset
        elsewhere = self.generate_fixture_asset("Rock")
        other_task = self.generate_fixture_task(
            "Second", entity_id=elsewhere.id
        )
        self.task_id = str(task.id)
        self.asset_id = str(asset.id)
        self.other_task_id = str(other_task.id)
        self.other_asset_id = str(elsewhere.id)

    def test_the_task_access_rule_is_read_for_any_person(self):
        """
        What the notifications ask for each recipient, outside a request:
        the team for everyone but an admin, and a task of their own on the
        entity for a vendor.
        """
        task = tasks_service.get_task(self.task_id)
        artist = self.a_user("artist")
        vendor = self.join_team(self.a_user("vendor"))

        def can_access(person):
            return permissions_service.can_access_task(person["id"], task)

        self.assertTrue(can_access(self.user))
        self.assertFalse(can_access(artist))
        self.assertTrue(can_access(self.join_team(artist)))
        self.assertFalse(can_access(vendor))

        tasks_service.assign_task(self.other_task_id, vendor["id"])
        self.assertFalse(can_access(vendor))
        tasks_service.assign_task(self.task_id, vendor["id"])
        self.assertTrue(can_access(vendor))

    def test_check_working_on_task(self):
        artist = self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_working_on_task(self.task_id)

        tasks_service.assign_task(self.task_id, artist["id"])

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_working_on_task(self.task_id)
            )
            # Assigned to one task is not assigned to every task.
            with self.denied():
                permissions_service.check_working_on_task(self.other_task_id)

    def test_check_working_on_entity(self):
        artist = self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_working_on_entity(self.asset_id)

        tasks_service.assign_task(self.task_id, artist["id"])

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_working_on_entity(self.asset_id)
            )
            with self.denied():
                permissions_service.check_working_on_entity(
                    self.other_asset_id
                )

    def test_check_entity_access_lets_everyone_but_a_vendor_through(self):
        """
        Only a vendor filter: it says nothing about the production, and
        never replaces check_project_access.
        """
        for role in ["artist", "client", "supervisor", "manager"]:
            with self.subTest(role=role):
                with self.as_role(role):
                    self.assertTrue(
                        permissions_service.check_entity_access(self.asset_id)
                    )

    def test_check_entity_access_holds_a_vendor_to_their_own_tasks(self):
        vendor = self.join_team(self.a_user("vendor"))

        with self.as_role("vendor"):
            with self.denied():
                permissions_service.check_entity_access(self.asset_id)

        tasks_service.assign_task(self.task_id, vendor["id"])

        with self.as_role("vendor"):
            self.assertTrue(
                permissions_service.check_entity_access(self.asset_id)
            )
            # The task they hold is on one entity, not on the next one.
            with self.denied():
                permissions_service.check_entity_access(self.other_asset_id)

    def test_a_vendor_reaches_only_the_tasks_they_hold(self):
        # check_task_access is the pair of checks together: the production
        # first, then the entity.
        vendor = self.join_team(self.a_user("vendor"))
        tasks_service.assign_task(self.task_id, vendor["id"])

        with self.as_role("vendor"):
            self.assertTrue(
                permissions_service.check_task_access(self.task_id)
            )
            with self.denied():
                permissions_service.check_task_access(self.other_task_id)

    def test_check_task_access(self):
        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_task_access(self.task_id)
            )

        with self.as_role("manager"):
            # In no team, so the project check refuses before the entity
            # check is ever reached.
            with self.denied():
                permissions_service.check_task_access(self.task_id)

    def a_closed_status(self):
        """
        A status open to neither artists nor clients.
        """
        status = self.generate_fixture_task_status_wip()
        status.update({"is_artist_allowed": False, "is_client_allowed": False})
        task_types_service.clear_task_status_cache(str(status.id))
        return str(status.id)

    def test_a_client_may_not_use_a_status_closed_to_clients(self):
        closed = self.a_closed_status()
        self.join_team(self.a_user("client"))

        with self.as_role("client"):
            self.assertTrue(
                permissions_service.check_task_status_access(
                    str(self.task_status.id), self.project_id
                )
            )
            with self.denied():
                permissions_service.check_task_status_access(
                    closed, self.project_id
                )

    def test_an_artist_may_not_use_a_status_closed_to_artists(self):
        """
        has_artist_permissions answers on the resolved project role alone,
        so this check only bites once the project has been resolved. Every
        real call site resolves it first.
        """
        closed = self.a_closed_status()
        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            # Nothing resolved yet: the artist branch does not apply.
            self.assertTrue(
                permissions_service.check_task_status_access(
                    closed, self.project_id
                )
            )

            permissions_service.check_project_access(self.project_id)

            with self.denied():
                permissions_service.check_task_status_access(
                    closed, self.project_id
                )
            self.assertTrue(
                permissions_service.check_task_status_access(
                    str(self.task_status.id), self.project_id
                )
            )

    def test_a_manager_may_use_a_status_closed_to_artists(self):
        closed = self.generate_fixture_task_status_wip()
        closed.update({"is_artist_allowed": False, "is_client_allowed": False})
        task_types_service.clear_task_status_cache(str(closed.id))
        self.join_team(self.a_user("manager"))

        with self.as_role("manager"):
            self.assertTrue(
                permissions_service.check_task_status_access(
                    str(closed.id), self.project_id
                )
            )

    def test_check_time_spent_access(self):
        artist = self.join_team(self.a_user("artist"))
        tasks_service.assign_task(self.task_id, artist["id"])

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_time_spent_access(
                    self.task_id, artist["id"]
                )
            )

    def test_time_spent_of_someone_else_is_refused(self):
        artist = self.join_team(self.a_user("artist"))
        other = self.join_team(self.a_user("supervisor"))
        tasks_service.assign_task(self.task_id, artist["id"])
        tasks_service.assign_task(self.task_id, other["id"])

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_time_spent_access(
                    self.task_id, other["id"]
                )

    def test_time_spent_of_someone_not_assigned_is_refused(self):
        artist = self.join_team(self.a_user("artist"))
        self.join_team(self.a_user("manager"))

        with self.as_role("manager"):
            with self.denied():
                permissions_service.check_time_spent_access(
                    self.task_id, artist["id"]
                )

    def test_an_admin_handles_time_of_someone_not_assigned(self):
        # Assignees change: the time logged by a former assignee must stay
        # editable by an admin.
        artist = self.join_team(self.a_user("artist"))

        with self.as_role("admin"):
            self.assertTrue(
                permissions_service.check_time_spent_access(
                    self.task_id, artist["id"]
                )
            )

    def test_a_manager_of_the_team_logs_time_for_an_assignee(self):
        artist = self.join_team(self.a_user("artist"))
        self.join_team(self.a_user("manager"))
        tasks_service.assign_task(self.task_id, artist["id"])

        with self.as_role("manager"):
            self.assertTrue(
                permissions_service.check_time_spent_access(
                    self.task_id, artist["id"]
                )
            )


class TaskActionAccessTestCase(PermissionsTestCase):
    """
    Who may act on a task: an admin, a manager or client of the team, an
    assignee, a supervisor of the right department, and the creator of the
    entity the task hangs on.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_asset()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_task()
        self.task_id = str(self.task.id)

    def test_an_admin_acts_on_any_task(self):
        with self.as_role("admin"):
            self.assertTrue(
                permissions_service.check_task_action_access(self.task_id)
            )

    def test_a_manager_of_the_team_acts_on_its_tasks(self):
        self.join_team(self.a_user("manager"))

        with self.as_role("manager"):
            self.assertTrue(
                permissions_service.check_task_action_access(self.task_id)
            )

    def test_an_assignee_acts_on_their_task(self):
        artist = self.join_team(self.a_user("artist"))
        tasks_service.assign_task(self.task_id, artist["id"])

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_task_action_access(self.task_id)
            )

    def test_the_creator_of_the_entity_acts_on_its_tasks(self):
        # An artist's own concept stays theirs to work on.
        artist = self.join_team(self.a_user("artist"))
        self.asset.update({"created_by": artist["id"]})

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_task_action_access(self.task_id)
            )

    def test_someone_else_s_entity_is_refused(self):
        self.join_team(self.a_user("artist"))
        self.asset.update({"created_by": self.user["id"]})

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_task_action_access(self.task_id)

    def test_an_entity_with_no_creator_is_refused(self):
        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_task_action_access(self.task_id)

    def test_the_creator_still_has_to_belong_to_the_team(self):
        artist = self.a_user("artist")
        self.asset.update({"created_by": artist["id"]})

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_task_action_access(self.task_id)

    def test_a_supervisor_acts_on_the_tasks_of_their_department(self):
        supervisor = self.join_team(self.a_user("supervisor"))
        persons_service.add_to_department(
            str(self.department_animation.id), supervisor["id"]
        )

        with self.as_role("supervisor"):
            with self.denied():
                permissions_service.check_task_action_access(self.task_id)

        # The task type of the fixture task belongs to Modeling.
        persons_service.add_to_department(
            str(self.department.id), supervisor["id"]
        )
        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_task_action_access(self.task_id)
            )


class DepartmentAccessTestCase(PermissionsTestCase):
    """
    What a supervisor may touch. A supervisor with no department at all is
    a supervisor of everything; one with departments is held to them.

    check_all_departments_access and check_metadata_department_access are
    driven through their routes in tests/permissions/.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_asset()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_task()
        self.task_id = str(self.task.id)
        self.task_dict = self.task.serialize()
        # The task type of the fixture task belongs to Modeling.
        self.own_department = str(self.department.id)
        self.other_department = str(self.department_animation.id)

    def a_supervisor(self, department=None):
        supervisor = self.join_team(self.a_user("supervisor"))
        if department is not None:
            persons_service.add_to_department(department, supervisor["id"])
        return supervisor

    def test_a_supervisor_of_no_department_supervises_everything(self):
        self.a_supervisor()

        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_supervisor_task_access(
                    self.task_dict, {"priority": 2}
                )
            )

    def test_a_supervisor_is_held_to_their_departments(self):
        self.a_supervisor(department=self.other_department)

        with self.as_role("supervisor"):
            with self.denied():
                permissions_service.check_supervisor_task_access(
                    self.task_dict, {"priority": 2}
                )

        persons_service.add_to_department(
            self.own_department, self.a_user("supervisor")["id"]
        )

        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_supervisor_task_access(
                    self.task_dict, {"priority": 2}
                )
            )

    def test_a_supervisor_only_writes_the_columns_they_may(self):
        self.a_supervisor(department=self.own_department)

        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_supervisor_task_access(
                    self.task_dict, {"due_date": 1}
                )
            )
            with self.denied():
                permissions_service.check_supervisor_task_access(
                    self.task_dict, {"task_status_id": UNKNOWN}
                )

    def test_a_supervisor_manages_the_columns_of_their_departments(self):
        supervisor = self.a_supervisor(department=self.own_department)
        project_id = str(self.project.id)

        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_all_departments_access(
                    project_id, [self.own_department]
                )
            )
            with self.denied():
                permissions_service.check_all_departments_access(
                    project_id, [self.own_department, self.other_department]
                )

        # A second department does not force its way into every column.
        persons_service.add_to_department(
            self.other_department, supervisor["id"]
        )
        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_all_departments_access(
                    project_id, [self.own_department]
                )
            )

    def test_a_supervisor_with_departments_sends_no_metadata(self):
        self.a_supervisor(department=self.own_department)
        entity = entities_service.get_entity(str(self.asset.id))

        with self.as_role("supervisor"):
            with self.denied():
                permissions_service.check_metadata_department_access(
                    entity, {}
                )

    def test_a_supervisor_writes_the_metadata_of_their_departments(self):
        self.a_supervisor(department=self.own_department)
        for name, department in [
            ("Contractor", self.own_department),
            ("Budget", self.other_department),
        ]:
            metadata_descriptors_service.add_metadata_descriptor(
                self.project_id,
                "Asset",
                name,
                "string",
                [],
                False,
                departments=[department],
            )
        entity = entities_service.get_entity(str(self.asset.id))

        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_metadata_department_access(
                    entity, {"data": {"contractor": "Studio A"}}
                )
            )
            for data in [{"budget": "10"}, {"unknown": "x"}]:
                with self.denied():
                    permissions_service.check_metadata_department_access(
                        entity, {"data": data}
                    )

    def test_metadata_access_of_the_roles_above_supervisor(self):
        entity = entities_service.get_entity(str(self.asset.id))
        self.join_team(self.a_user("manager"))
        artist = self.join_team(self.a_user("artist"))
        own_entity = {**entity, "created_by": artist["id"]}

        with self.as_role("admin"):
            self.assertTrue(
                permissions_service.check_metadata_department_access(
                    entity, {"name": "x"}
                )
            )
        with self.as_role("manager"):
            self.assertTrue(
                permissions_service.check_metadata_department_access(
                    entity, {"name": "x"}
                )
            )
        with self.as_role("artist"):
            # The creator of the entity writes any column.
            self.assertTrue(
                permissions_service.check_metadata_department_access(
                    own_entity, {"name": "x"}
                )
            )
            with self.denied():
                permissions_service.check_metadata_department_access(
                    entity, {"data": {}}
                )

    def test_a_supervisor_out_of_the_team_writes_no_metadata(self):
        self.a_user("supervisor")
        entity = entities_service.get_entity(str(self.asset.id))

        with self.as_role("supervisor"):
            with self.denied():
                permissions_service.check_metadata_department_access(
                    entity, {"data": {"contractor": "Studio A"}}
                )

    def test_a_supervisor_of_no_department_writes_any_metadata(self):
        self.a_supervisor()
        entity = entities_service.get_entity(str(self.asset.id))

        with self.as_role("supervisor"):
            for data in [{}, {"data": {"unknown": "x"}}, {"data": None}]:
                self.assertTrue(
                    permissions_service.check_metadata_department_access(
                        entity, data
                    )
                )
            with self.denied():
                permissions_service.check_metadata_department_access(
                    entity, {"name": "x"}
                )

    def test_a_supervisor_writes_only_the_metadata_of_their_departments(
        self,
    ):
        self.a_supervisor(department=self.own_department)
        for name, department in [
            ("Contractor", self.own_department),
            ("Budget", self.other_department),
        ]:
            metadata_descriptors_service.add_metadata_descriptor(
                self.project_id,
                "Asset",
                name,
                "string",
                [],
                False,
                departments=[department],
            )
        entity = entities_service.get_entity(str(self.asset.id))

        with self.as_role("supervisor"):
            for data in [
                {"data": {"contractor": "Studio A", "budget": "10"}},
                {"data": {}},
                {"data": None},
                {"data": {"contractor": "Studio A"}, "name": "x"},
            ]:
                with self.denied():
                    permissions_service.check_metadata_department_access(
                        entity, data
                    )

    def test_a_manager_of_the_team_writes_any_column(self):
        self.join_team(self.a_user("manager"))

        with self.as_role("manager"):
            self.assertTrue(
                permissions_service.check_supervisor_task_access(
                    self.task_dict, {"task_status_id": UNKNOWN}
                )
            )

    def test_check_supervisor_project_task_type_access(self):
        self.a_supervisor(department=self.own_department)
        own_type = str(self.task_type.id)
        other_type = str(self.task_type_animation.id)

        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_supervisor_project_task_type_access(
                    self.project_id, own_type
                )
            )
            with self.denied():
                permissions_service.check_supervisor_project_task_type_access(
                    self.project_id, other_type
                )

    def test_a_task_type_of_a_production_one_does_not_belong_to(self):
        self.a_user("supervisor")

        with self.as_role("supervisor"):
            with self.denied():
                permissions_service.check_supervisor_project_task_type_access(
                    self.project_id, str(self.task_type.id)
                )

    def test_an_artist_assigns_themselves_within_their_department(self):
        artist = self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_task_department_access(
                    self.task_id, artist["id"]
                )

        persons_service.add_to_department(self.own_department, artist["id"])

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_task_department_access(
                    self.task_id, artist["id"]
                )
            )

    def test_a_vendor_or_a_client_does_not_assign_themselves(self):
        for role in ["vendor", "client"]:
            user = self.join_team(self.a_user(role))
            persons_service.add_to_department(self.own_department, user["id"])
            with self.as_role(role):
                with self.denied():
                    permissions_service.check_task_department_access(
                        self.task_id, user["id"]
                    )

    def test_an_artist_does_not_assign_somebody_else(self):
        artist = self.join_team(self.a_user("artist"))
        persons_service.add_to_department(self.own_department, artist["id"])
        other = self.join_team(self.a_user("supervisor"))

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_task_department_access(
                    self.task_id, other["id"]
                )

    def test_a_supervisor_assigns_within_their_department(self):
        supervisor = self.a_supervisor(department=self.own_department)
        artist = self.join_team(self.a_user("artist"))

        with self.as_role("supervisor"):
            # The person being assigned has to share the department too.
            with self.denied():
                permissions_service.check_task_department_access(
                    self.task_id, artist["id"]
                )

        persons_service.add_to_department(self.own_department, artist["id"])

        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_task_department_access(
                    self.task_id, artist["id"]
                )
            )

    def test_unassigning_takes_the_assignees_into_account(self):
        """
        The unassign variant differs from the assign one: an artist may
        take themselves off a task they are on, whatever their department.
        """
        artist = self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_task_department_access_for_unassign(
                    self.task_id, artist["id"]
                )

        tasks_service.assign_task(self.task_id, artist["id"])

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_task_department_access_for_unassign(
                    self.task_id, artist["id"]
                )
            )

    def test_a_supervisor_unassigns_within_their_department(self):
        self.a_supervisor(department=self.other_department)
        artist = self.join_team(self.a_user("artist"))

        with self.as_role("supervisor"):
            with self.denied():
                permissions_service.check_task_department_access_for_unassign(
                    self.task_id, artist["id"]
                )

        persons_service.add_to_department(
            self.own_department, self.a_user("supervisor")["id"]
        )

        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_task_department_access_for_unassign(
                    self.task_id, artist["id"]
                )
            )


class PlaylistAccessTestCase(PermissionsTestCase):
    """
    Who sees, who reads, and who edits a playlist. The checks take the
    playlist as a dict rather than an id, so they are driven directly here,
    except the review room one, which loads the playlist by its id.
    """

    def a_playlist(self, for_client=False, created_by=None):
        return {
            "project_id": self.project_id,
            "for_client": for_client,
            "created_by": created_by,
        }

    def test_a_manager_of_the_team_sees_every_playlist(self):
        self.join_team(self.a_user("manager"))

        with self.as_role("manager"):
            self.assertTrue(
                permissions_service.check_playlist_access(self.a_playlist())
            )

    def test_an_artist_of_the_team_sees_none(self):
        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_playlist_access(self.a_playlist())

    def test_a_client_sees_only_the_playlists_meant_for_them(self):
        self.join_team(self.a_user("client"))

        with self.as_role("client"):
            with self.denied():
                permissions_service.check_playlist_access(self.a_playlist())
            self.assertTrue(
                permissions_service.check_playlist_access(
                    self.a_playlist(for_client=True)
                )
            )

    def test_a_supervisor_sees_them_when_the_caller_opts_in(self):
        self.join_team(self.a_user("supervisor"))

        with self.as_role("supervisor"):
            with self.denied():
                permissions_service.check_playlist_access(self.a_playlist())
            self.assertTrue(
                permissions_service.check_playlist_access(
                    self.a_playlist(), supervisor_access=True
                )
            )

    def test_a_playlist_of_another_production_is_out_of_reach(self):
        self.a_user("manager")

        with self.as_role("manager"):
            with self.denied():
                permissions_service.check_playlist_access(self.a_playlist())

    def test_the_team_reads_every_playlist(self):
        """
        Reading a playlist is broader than seeing it: an artist watches
        the playlists of their production, which check_playlist_access
        keeps from them.
        """
        for role in ("manager", "supervisor", "artist"):
            with self.subTest(role=role):
                self.join_team(self.a_user(role))

                with self.as_role(role):
                    self.assertTrue(
                        permissions_service.check_playlist_read_access(
                            self.a_playlist()
                        )
                    )

    def test_a_client_reads_only_the_playlists_shared_with_clients(self):
        self.join_team(self.a_user("client"))

        with self.as_role("client"):
            self.assertTrue(
                permissions_service.check_playlist_read_access(
                    self.a_playlist(for_client=True)
                )
            )
            # A playlist with no flag at all is internal.
            for for_client in (False, None):
                with self.denied():
                    permissions_service.check_playlist_read_access(
                        self.a_playlist(for_client=for_client)
                    )

    def test_an_artist_made_client_reads_no_internal_playlist(self):
        """
        A role set on the team link replaces the global one, so the client
        rule reads the role held on the project of the playlist.
        """
        self.join_team(self.a_user("artist"), role="client")

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_playlist_read_access(
                    self.a_playlist()
                )

    def test_a_client_made_artist_reads_every_playlist(self):
        self.join_team(self.a_user("client"), role="user")

        with self.as_role("client"):
            self.assertTrue(
                permissions_service.check_playlist_read_access(
                    self.a_playlist()
                )
            )

    def test_an_artist_made_vendor_reads_no_playlist(self):
        """
        The read check keeps the vendors out itself, on the role held on
        the production, rather than leave the gate to each of its callers.
        """
        self.join_team(self.a_user("artist"), role="vendor")

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_playlist_read_access(
                    self.a_playlist(for_client=True)
                )

    def test_a_vendor_made_artist_reads_every_playlist(self):
        """
        The gate runs once the production is resolved, on the role held
        there rather than on the global one.
        """
        self.join_team(self.a_user("vendor"), role="user")

        with self.as_role("vendor"):
            self.assertTrue(
                permissions_service.check_playlist_read_access(
                    self.a_playlist()
                )
            )

    def test_a_non_member_reads_no_playlist(self):
        self.a_user("manager")

        with self.as_role("manager"):
            with self.denied():
                permissions_service.check_playlist_read_access(
                    self.a_playlist(for_client=True)
                )

    def test_a_client_joins_the_review_room_of_shared_playlists_only(self):
        """
        The review room of the event stream checked the project access
        only: a client joined the room of an internal playlist. Artists and
        supervisors keep joining it. tests/misc/test_event_stream_rooms.py
        checks that the room runs this check.
        """
        internal = self.generate_fixture_playlist("Internal")
        shared = self.generate_fixture_playlist("Shared", for_client=True)
        for role in ("client", "artist", "supervisor"):
            self.join_team(self.a_user(role))

        def join(playlist):
            return permissions_service.check_playlist_room_access(
                playlist["id"]
            )

        with self.as_role("client"):
            with self.denied():
                join(internal)
            self.assertTrue(join(shared))
        for role in ("artist", "supervisor"):
            with self.subTest(role=role), self.as_role(role):
                self.assertTrue(join(internal))

    def test_no_one_joins_the_review_room_of_a_missing_playlist(self):
        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            with self.assertRaises(PlaylistNotFoundException):
                permissions_service.check_playlist_room_access(UNKNOWN)

    def test_a_vendor_of_the_team_joins_no_review_room(self):
        """
        Every playlist route refuses a vendor. The review room let any
        member of the production in, vendors included.
        """
        shared = self.generate_fixture_playlist("Shared", for_client=True)
        self.join_team(self.a_user("vendor"))

        with self.as_role("vendor"):
            with self.denied():
                permissions_service.check_playlist_room_access(shared["id"])

    def test_an_artist_made_vendor_joins_no_review_room(self):
        """
        The vendor rule reads the role held on the production of the
        playlist, which the read check resolves first, as the playlist
        routes do.
        """
        internal = self.generate_fixture_playlist("Internal")
        self.join_team(self.a_user("artist"), role="vendor")

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_playlist_room_access(internal["id"])

    def test_a_vendor_made_artist_joins_the_review_room(self):
        internal = self.generate_fixture_playlist("Internal")
        self.join_team(self.a_user("vendor"), role="user")

        with self.as_role("vendor"):
            self.assertTrue(
                permissions_service.check_playlist_room_access(internal["id"])
            )

    def test_a_manager_of_the_team_updates_any_playlist(self):
        self.join_team(self.a_user("manager"))

        with self.as_role("manager"):
            self.assertTrue(
                permissions_service.check_playlist_update_access(
                    self.a_playlist(created_by=self.user["id"])
                )
            )

    def test_a_supervisor_updates_the_playlists_they_created(self):
        supervisor = self.join_team(self.a_user("supervisor"))

        with self.as_role("supervisor"):
            self.assertTrue(
                permissions_service.check_playlist_update_access(
                    self.a_playlist(created_by=supervisor["id"])
                )
            )
            # No creator recorded: an old playlist stays editable.
            self.assertTrue(
                permissions_service.check_playlist_update_access(
                    self.a_playlist()
                )
            )
            with self.denied():
                permissions_service.check_playlist_update_access(
                    self.a_playlist(created_by=self.user["id"])
                )

    def test_a_supervisor_of_another_production_updates_nothing(self):
        """
        The supervisor branch checks the team on its own: a failed manager
        check clears the resolved role, and the global supervisor role
        would otherwise carry them into a production they are not in.
        """
        supervisor = self.a_user("supervisor")

        with self.as_role("supervisor"):
            with self.denied():
                permissions_service.check_playlist_update_access(
                    self.a_playlist(created_by=supervisor["id"])
                )


class CommentAccessTestCase(PermissionsTestCase):
    """
    Who may read a comment. The interesting side is the client one: a
    client's comment is internal to the clients, and a production can be
    set to isolate its clients from each other.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_asset()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_task()
        self.task_id = str(self.task.id)

    def a_comment(self, author, for_client=False):
        return comments_service.new_comment(
            self.task_id,
            str(self.task_status.id),
            author["id"],
            "comment",
            for_client=for_client,
        )["id"]

    def test_an_admin_reads_any_comment(self):
        comment_id = self.a_comment(self.join_team(self.a_user("client")))

        with self.as_role("admin"):
            self.assertTrue(
                permissions_service.check_comment_access(comment_id)
            )

    def test_a_manager_of_the_team_reads_any_comment(self):
        comment_id = self.a_comment(self.join_team(self.a_user("client")))
        self.join_team(self.a_user("manager"))

        with self.as_role("manager"):
            self.assertTrue(
                permissions_service.check_comment_access(comment_id)
            )

    def test_an_artist_reads_a_comment_of_the_studio(self):
        artist = self.join_team(self.a_user("artist"))
        comment_id = self.a_comment(artist)

        with self.as_role("artist"):
            self.assertTrue(
                permissions_service.check_comment_access(comment_id)
            )

    def test_an_artist_does_not_read_a_client_comment(self):
        comment_id = self.a_comment(self.join_team(self.a_user("client")))
        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            with self.denied():
                permissions_service.check_comment_access(comment_id)

    def test_a_client_reads_their_own_comment(self):
        client = self.join_team(self.a_user("client"))
        comment_id = self.a_comment(client)

        with self.as_role("client"):
            self.assertTrue(
                permissions_service.check_comment_access(comment_id)
            )

    def test_a_client_reads_a_comment_meant_for_them(self):
        self.join_team(self.a_user("client"))
        comment_id = self.a_comment(
            self.join_team(self.a_user("manager")), for_client=True
        )

        with self.as_role("client"):
            self.assertTrue(
                permissions_service.check_comment_access(comment_id)
            )

    def test_a_client_does_not_read_an_internal_comment(self):
        self.join_team(self.a_user("client"))
        comment_id = self.a_comment(self.join_team(self.a_user("manager")))

        with self.as_role("client"):
            with self.denied():
                permissions_service.check_comment_access(comment_id)

    def test_isolated_clients_do_not_read_each_other(self):
        """
        A production can hold its clients apart: each one then sees only
        their own comments and the ones written for the clients.
        """
        author = self.join_team(self.a_user("artist"), role="client")
        comment_id = self.a_comment(author)
        self.join_team(self.a_user("client"))

        with self.as_role("client"):
            self.assertTrue(
                permissions_service.check_comment_access(comment_id)
            )

        projects_service.update_project(
            self.project_id, {"is_clients_isolated": True}
        )

        with self.as_role("client"):
            with self.denied():
                permissions_service.check_comment_access(comment_id)

    def test_a_missing_comment_is_not_found_for_an_artist(self):
        self.join_team(self.a_user("artist"))

        with self.as_role("artist"):
            with self.assertRaises(CommentNotFoundException):
                permissions_service.check_comment_access(UNKNOWN)

    def test_the_rule_is_read_for_any_person_outside_a_request(self):
        """
        What the notifications ask: may this recipient read the comment,
        with the role they hold on the production.
        """
        manager = self.join_team(self.a_user("manager"))
        artist = self.join_team(self.a_user("artist"))
        client = self.join_team(self.a_user("vendor"), role="client")
        internal = comments_service.get_comment(self.a_comment(manager))
        from_client = comments_service.get_comment(self.a_comment(client))

        def can_read(person, comment):
            return permissions_service.can_read_comment(
                person["id"], comment, self.project_id
            )

        self.assertTrue(can_read(self.user, from_client))
        self.assertTrue(can_read(manager, from_client))
        self.assertTrue(can_read(artist, internal))
        self.assertFalse(can_read(artist, from_client))
        self.assertTrue(can_read(client, from_client))
        self.assertFalse(can_read(client, internal))

    def test_a_reply_is_read_with_its_comment(self):
        """
        A client who reads a comment reads every reply to it, the answer
        of the studio to their own comment first. What a client writes
        stays hidden from an artist, in a reply as in a comment.
        """
        manager = self.join_team(self.a_user("manager"))
        artist = self.join_team(self.a_user("artist"))
        client = self.join_team(self.a_user("client"))
        internal = comments_service.get_comment(self.a_comment(manager))
        from_client = comments_service.get_comment(self.a_comment(client))
        for_client = comments_service.get_comment(
            self.a_comment(manager, for_client=True)
        )

        def can_read(person, comment, author):
            return permissions_service.can_read_reply(
                person["id"], comment, author["id"], self.project_id
            )

        self.assertTrue(can_read(client, from_client, manager))
        self.assertTrue(can_read(client, for_client, manager))
        self.assertFalse(can_read(client, internal, manager))
        self.assertTrue(can_read(artist, internal, manager))
        self.assertFalse(can_read(artist, for_client, client))

    def test_an_admin_role_on_the_team_link_reads_as_the_global_role(self):
        """
        Invalid data the role checks of a request already read that way:
        it must not turn a client into someone who reads internal comments.
        """
        manager = self.join_team(self.a_user("manager"))
        client = self.join_team(self.a_user("client"))
        internal = comments_service.get_comment(self.a_comment(manager))
        link = ProjectPersonLink.query.filter_by(
            project_id=self.project_id, person_id=client["id"]
        ).first()
        link.role = "admin"
        db.session.commit()
        projects_service.clear_project_cache(self.project_id)

        self.assertEqual(
            permissions_service.get_project_role(
                client["id"], self.project_id
            ),
            "client",
        )
        self.assertFalse(
            permissions_service.can_read_comment(
                client["id"], internal, self.project_id
            )
        )


class EntitiesBelongToProjectTestCase(ApiDBTestCase):
    """
    The routes taking a project and entity ids refuse an entity of another
    project, before touching anything.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_asset()
        self.project_id = str(self.project.id)

    def test_the_entities_of_the_project_come_back(self):
        entities = permissions_service.check_entities_belong_to_project(
            [str(self.shot.id), str(self.asset.id)], self.project_id
        )
        self.assertEqual(
            [entity["id"] for entity in entities],
            [str(self.shot.id), str(self.asset.id)],
        )

    def test_an_entity_of_another_project_is_refused(self):
        other_project = self.generate_fixture_project("Other")
        stranger = Entity.create(
            name="STRANGER",
            project_id=other_project.id,
            entity_type_id=self.shot_type.id,
        )
        with self.assertRaises(permissions.PermissionDenied):
            permissions_service.check_entities_belong_to_project(
                [str(self.shot.id), str(stranger.id)], self.project_id
            )
