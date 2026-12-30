"""
Base test cases shared by several service test files: each sets up the
fixtures its tests need and holds no test of its own.
"""

import io
from contextlib import contextmanager

from flask_jwt_extended import verify_jwt_in_request
from sqlalchemy import Column, ForeignKey, Table, event, text
from sqlalchemy_utils import UUIDType
from werkzeug.datastructures import FileStorage

from tests.base import ApiDBTestCase
from zou.app import app, db
from zou.app.models.notification import Notification
from zou.app.models.person import Person
from zou.app.services import (
    auth_service,
    comments_service,
    projects_service,
)
from zou.app.utils import auth


class TaskTestCase(ApiDBTestCase):
    """
    An asset and a shot, each carrying one task. Holds no test of its own.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.generate_fixture_task_status_wip()
        self.generate_fixture_task_status_to_review()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_task()
        self.generate_fixture_shot_task()

        self.project_id = str(self.project.id)
        self.task_id = str(self.task.id)
        self.person_id = str(self.person.id)
        self.open_status_id = str(self.task_status.id)
        self.wip_status_id = str(self.task_status_wip.id)
        self.to_review_status_id = str(self.task_status_to_review.id)

    def collect_statements(self):
        """
        Record every statement the session sends until the returned context
        manager exits. Used to catch the queries a reader must not run.
        """
        statements = []

        def collect(conn, cursor, statement, *args, **kwargs):
            statements.append(statement)

        engine = db.session.get_bind()

        class Recorder:
            def __enter__(inner):
                event.listen(engine, "before_cursor_execute", collect)
                return statements

            def __exit__(inner, *args):
                event.remove(engine, "before_cursor_execute", collect)

        return Recorder()


class PreviewFileTestCase(ApiDBTestCase):
    """
    One task to hang preview files from. Holds no test of its own.
    """

    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.project_id = str(self.project.id)
        self.user_id = self.user["id"]
        self.generate_fixture_asset()
        self.generate_fixture_task()

    def tearDown(self):
        super().tearDown()
        self.delete_test_folder()


class AssetsTestCase(ApiDBTestCase):
    """
    One production with a single asset type and a shot to cast into.
    Holds no test of its own.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()

    def a_character(self):
        """
        A second asset, of a second type, so that a reading has something
        to order and something to leave out.
        """
        self.generate_fixture_asset_types()
        return self.generate_fixture_asset_character()


class ShotsTestCase(ApiDBTestCase):
    """
    One production holding an episode, a sequence, a shot, a scene and an
    asset: the five kinds this service tells apart.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_scene()
        self.generate_fixture_asset()

    def generate_shot_task(self):
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_department()
        self.generate_fixture_task_status()
        self.generate_fixture_task_type()
        return self.generate_fixture_shot_task()


class PersonsTestCase(ApiDBTestCase):
    """
    The admin the base class logs in as, plus one studio member.
    Holds no test of its own.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_person()
        self.generate_fixture_department()
        self.person_id = str(self.person.id)
        self.person_email = self.person.email
        self.person_desktop_login = self.person.desktop_login

    def a_guest(self):
        """
        A person created by the shared playlist flow: not part of the
        studio, and left out of every team listing.
        """
        return Person.create(
            first_name="Guest",
            last_name="Reviewer",
            email="guest-reviewer@guest.kitsu",
            role="client",
            is_guest=True,
        )


class NotificationsTestCase(ApiDBTestCase):
    """
    One production with a sequence and a shot, and a task on that shot.
    Holds no test of its own.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.sequence_dict = self.sequence.serialize()

        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.task_type_dict = self.task_type_animation.serialize()
        self.generate_fixture_task_status()
        self.task = self.generate_fixture_shot_task()
        self.task_dict = self.task.serialize(relations=True)
        # generate_fixture_shot_task assigned the first person to the task
        # and generate_fixture_person repoints self.person, so both are
        # named here rather than read off the attribute afterwards.
        self.assignee_id = str(self.person.id)
        self.outsider_id = str(
            self.generate_fixture_person(
                first_name="Jane", email="jane.doe@example.com"
            ).id
        )
        # Not on the task, but on the production: nobody outside the team
        # of a production is told of its comments.
        projects_service.add_team_member(
            str(self.project.id), self.outsider_id
        )
        self.admin_id = self.user["id"]

        self.comment = comments_service.new_comment(
            self.task.id, self.task_status.id, self.admin_id, "first comment"
        )

    def kinds(self):
        """
        Every notification as a (type, recipient) pair, which is what these
        functions are really deciding.
        """
        return sorted(
            (str(notification.type.code), str(notification.person_id))
            for notification in Notification.get_all()
        )


class UserContextTestCase(ApiDBTestCase):
    """
    Every function of this service answers for whoever is on the request,
    so each case runs inside one carrying their token rather than patching
    get_current_user: the permission helpers read the token, not the patch.
    """

    @contextmanager
    def as_user(self, user=None):
        user = user or self.user
        self.log_in(user["email"])
        with app.test_request_context(headers=self.auth_headers):
            verify_jwt_in_request()
            yield user


class SpyProgress:
    """
    Records what a command reports so the tests can check the counting
    without a terminal.
    """

    def __init__(self):
        self.total = None
        self.advanced = 0
        self.stopped = False

    def start(self, total):
        self.total = total

    def advance(self):
        self.advanced += 1

    def stop(self):
        self.stopped = True


class DeletionTestCase(ApiDBTestCase):
    """
    Base fixture set: one production with an asset carrying a task.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_person()
        self.generate_fixture_task_type()
        self.generate_fixture_task()

    def create_plugin_table(self, name, parent, nullable=True, ondelete=None):
        """
        Create a table as a plugin does, with a foreign key to the parent
        table. The rollback of the test drops it.
        """
        table = Table(
            f"plugin_test_{name}",
            db.metadata,
            Column("id", UUIDType(binary=False), primary_key=True),
            Column(
                "parent_id",
                UUIDType(binary=False),
                ForeignKey(f"{parent}.id", ondelete=ondelete),
                nullable=nullable,
            ),
        )
        self.addCleanup(db.metadata.remove, table)
        table.create(db.session.connection())
        return table

    def create_plugin_rows(self, table, *parent_ids):
        """
        Create one row for each parent, with the ID of its parent.
        """
        db.session.execute(
            table.insert(),
            [
                {"id": parent_id, "parent_id": parent_id}
                for parent_id in parent_ids
            ],
        )

    def create_other_row(self, parent, parent_id):
        """
        Create a row that points to the given parent, in a table that is not
        of a plugin. The database refuses the removal of this parent, even
        without the references of the plugins.
        """
        db.session.execute(
            text(
                "CREATE TABLE IF NOT EXISTS other"
                f" (parent_id uuid REFERENCES {parent} (id))"
            )
        )
        db.session.execute(text(f"INSERT INTO other VALUES ('{parent_id}')"))

    def get_plugin_rows(self, table):
        """
        Return the parent ID of each row, by row ID.
        """
        return {
            row.id: row.parent_id for row in db.session.execute(table.select())
        }


class FilesTestCase(ApiDBTestCase):
    """
    An asset and a shot, each with a task, a working file and an output
    file: the smallest set every listing of this service reads from.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_task_type()
        self.generate_fixture_person()
        self.generate_fixture_task()
        self.generate_fixture_shot_task()
        self.generate_fixture_software()
        self.generate_fixture_working_file()
        self.generate_fixture_output_type()
        self.generate_fixture_output_file()


class CommentsTestCase(ApiDBTestCase):
    """
    One shot with an animation task, two people, and a production capping
    retakes: the context every comment of this service is posted in.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.project.update({"max_retakes": 3})
        self.generate_fixture_asset()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_person()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.task = self.generate_fixture_shot_task()
        self.person_id = str(self.person.id)
        self.person_dict = self.generate_fixture_person(
            first_name="Jane", email="jane.doe@example.com"
        ).serialize()
        self.wfa_status = self.generate_fixture_task_status_wfa()
        self.project_id = str(self.project.id)

    def comment(self, text="a comment", **kwargs):
        return comments_service.new_comment(
            kwargs.pop("task_id", self.task.id),
            kwargs.pop("task_status_id", self.task_status.id),
            kwargs.pop("person_id", self.user["id"]),
            text,
            **kwargs,
        )

    def uploaded_file(self, filename):
        return FileStorage(
            stream=io.BytesIO(b"attachment content"), filename=filename
        )


class AuthTestCase(ApiDBTestCase):
    """
    One person with a known password. Holds no test of its own.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_person()
        self.person.update(
            {"password": auth.encrypt_password("secretpassword")}
        )
        self.person_id = str(self.person.id)
        self.email = self.person.email

    def tearDown(self):
        # Some tests switch the auth strategy; restore the default so the
        # leak does not break login tests run after this file.
        app.config["AUTH_STRATEGY"] = "auth_local_classic"
        super().tearDown()

    def authenticate(self, password="secretpassword", **kwargs):
        return auth_service.check_auth(app, self.email, password, **kwargs)

    def failed_attemps(self):
        return Person.get(self.person_id).login_failed_attemps
