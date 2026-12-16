import datetime
import io
import os
import shutil
import tempfile
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from tests.base import ApiDBTestCase
from tests.services.ldap_fixtures import BASE_DN, LdapDirectoryMixin, ad_user
from zou.app import config
from zou.app.commands import backup_service, commands_service
from zou.app.models.person import Person
from zou.app.models.preview_file import PreviewFile
from zou.app.services import (
    ldap_service,
    persons_service,
    preview_files_service,
)
from zou.app.stores import auth_tokens_store, file_store
from zou.app.utils import fields


class ClearAllAuthTokensTestCase(ApiDBTestCase):
    def test_valid_tokens_are_removed_too(self):
        auth_tokens_store.clear()
        auth_tokens_store.add("valid", "false")
        auth_tokens_store.add("revoked", "true")
        commands_service.clear_all_auth_tokens()
        self.assertEqual(auth_tokens_store.keys(), [])


class LdapSyncTestCase(LdapDirectoryMixin, ApiDBTestCase):
    """
    The sync runs on a schedule and changes accounts without anybody
    watching: a wrong decision locks people out or lets them back in.
    """

    def sync(self, entries):
        settings = self.directory(
            [(f"cn={dn},cn=Users,{BASE_DN}", attrs) for dn, attrs in entries]
        )
        with patch.object(
            ldap_service, "get_settings", return_value=settings
        ), redirect_stdout(io.StringIO()):
            commands_service.sync_with_ldap_server()

    def create_ldap_person(self, login, active=True):
        return persons_service.create_person(
            f"{login}@studio.local",
            b"",
            login.title(),
            "Doe",
            desktop_login=login,
            is_generated_from_ldap=True,
            active=active,
        )["id"]

    def reach_user_limit(self):
        self.addCleanup(setattr, config, "USER_LIMIT", config.USER_LIMIT)
        config.USER_LIMIT = persons_service.count_active_users()

    def test_only_ldap_persons_missing_from_the_directory_are_disabled(self):
        gone_id = self.create_ldap_person("gone")
        local_id = self.generate_fixture_person().id
        self.sync([("stay", ad_user("stay"))])
        self.assertFalse(Person.get(gone_id).active)
        self.assertTrue(Person.get(local_id).active)
        self.assertTrue(Person.get_by(desktop_login="stay").active)

    def test_person_matched_by_desktop_login_gets_the_directory_data(self):
        person_id = self.generate_fixture_person(desktop_login="jdoe").id
        self.sync([("jdoe", ad_user("jdoe", mail="jdoe@studio.local"))])
        person = Person.get(person_id)
        self.assertEqual(person.email, "jdoe@studio.local")
        self.assertTrue(person.is_generated_from_ldap)
        self.assertIsNotNone(person.ldap_uid)

    def test_no_reactivation_when_the_user_limit_is_reached(self):
        person_id = self.create_ldap_person("back", active=False)
        self.reach_user_limit()
        self.sync([("back", ad_user("back"))])
        self.assertFalse(Person.get(person_id).active)

    def test_no_creation_when_the_user_limit_is_reached(self):
        self.reach_user_limit()
        self.sync([("newcomer", ad_user("newcomer"))])
        self.assertIsNone(Person.get_by(desktop_login="newcomer"))

    def test_disabled_directory_user_is_not_created(self):
        self.sync([("left", ad_user("left", userAccountControl=514))])
        self.assertIsNone(Person.get_by(desktop_login="left"))

    def test_a_protected_account_is_not_taken_over(self):
        """
        A directory entry with the email of a protected admin must not
        rewrite or disable that account.
        """
        person = self.generate_fixture_person(email="boss@studio.local")
        person_id = person.id
        self.addCleanup(
            setattr, config, "PROTECTED_ACCOUNTS", config.PROTECTED_ACCOUNTS
        )
        config.PROTECTED_ACCOUNTS = ["boss@studio.local"]
        self.sync(
            [
                (
                    "intruder",
                    ad_user(
                        "intruder",
                        mail="boss@studio.local",
                        userAccountControl=514,
                    ),
                )
            ]
        )
        person = Person.get(person_id)
        self.assertTrue(person.active)
        self.assertFalse(person.is_generated_from_ldap)
        self.assertNotEqual(person.desktop_login, "intruder")

    def test_a_protected_ldap_person_is_not_disabled(self):
        person_id = self.create_ldap_person("boss")
        self.addCleanup(
            setattr, config, "PROTECTED_ACCOUNTS", config.PROTECTED_ACCOUNTS
        )
        config.PROTECTED_ACCOUNTS = ["boss@studio.local"]
        self.sync([("boss", ad_user("boss", mail="boss@studio.local"))])
        self.assertTrue(Person.get(person_id).active)

    def test_an_unreadable_photo_does_not_stop_the_sync(self):
        self.sync(
            [
                ("first", ad_user("first", thumbnailPhoto=b"not a picture")),
                ("last", ad_user("last", thumbnailPhoto=b"not a picture")),
            ]
        )
        for login in ("first", "last"):
            person = Person.get_by(desktop_login=login)
            self.assertIsNotNone(person)
            self.assertFalse(person.has_avatar)

    def test_a_failed_creation_does_not_stop_the_sync(self):
        # Same objectGUID, so the second creation breaks the unique
        # ldap_uid. The mock directory returns the entries in any order.
        guid = uuid.uuid4().bytes_le
        self.spare_fixtures_from_rollbacks()
        self.sync(
            [
                ("dup1", ad_user("dup1", objectGUID=guid)),
                ("dup2", ad_user("dup2", objectGUID=guid)),
                ("last", ad_user("last")),
            ]
        )
        created = [
            login
            for login in ("dup1", "dup2")
            if Person.get_by(desktop_login=login) is not None
        ]
        self.assertEqual(len(created), 1)
        self.assertIsNotNone(Person.get_by(desktop_login="last"))


class RenormalizeMoviePreviewFilesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_fixture_person()
        self.generate_fixture_task()
        self.preview_file_id = str(
            self.generate_fixture_preview_file(status="processing").id
        )

    def test_failed_processing_marks_the_preview_as_broken(self):
        tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp_dir)
        source_path = os.path.join(tmp_dir, "source.mp4")
        with open(source_path, "wb") as source_file:
            source_file.write(b"movie")
        with patch.object(
            file_store, "exists_movie", return_value=True
        ), patch.object(
            file_store, "get_local_movie_path", return_value=source_path
        ), patch.object(
            config, "FS_BACKEND", "local"
        ), patch.object(
            config, "TMP_DIR", tmp_dir
        ), patch.object(
            preview_files_service,
            "dispatch_movie_processing",
            side_effect=RuntimeError("ffmpeg failed"),
        ), redirect_stderr(
            io.StringIO()
        ):
            failures = commands_service.renormalize_movie_preview_files(
                all_processing=True
            )
        self.assertEqual(failures, 1)
        self.assertEqual(
            PreviewFile.get(self.preview_file_id).status.code, "broken"
        )


class NormalizeAnnotationTimesTestCase(ApiDBTestCase):
    """
    The command rewrites the stored drawings of every annotated preview:
    the dry run and the project filter must keep the others intact.
    """

    # 0.0412 s is on frame 1 at 25 fps, stored as 0.04 once normalized.
    ANNOTATIONS = [{"time": 0.0412, "drawing": {"objects": [{"id": "a"}]}}]

    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_fixture_person()
        self.generate_fixture_task()
        self.project_id = str(self.project.id)
        preview_file = self.generate_fixture_preview_file()
        preview_file.update({"annotations": self.ANNOTATIONS})
        self.preview_file_id = str(preview_file.id)

    def run_command(self, **kwargs):
        with redirect_stdout(io.StringIO()):
            commands_service.normalize_annotation_times(**kwargs)

    def stored_time(self, preview_file_id):
        return PreviewFile.get(preview_file_id).annotations[0]["time"]

    def test_times_are_normalized(self):
        self.run_command(project_id=self.project_id)
        self.assertEqual(self.stored_time(self.preview_file_id), 0.04)

    def test_dry_run_writes_nothing(self):
        self.run_command(dry_run=True)
        self.assertEqual(self.stored_time(self.preview_file_id), 0.0412)

    def test_other_projects_are_not_changed(self):
        self.run_command(project_id=fields.gen_uuid())
        self.assertEqual(self.stored_time(self.preview_file_id), 0.0412)

    def test_a_failing_preview_does_not_stop_the_run(self):
        broken = self.generate_fixture_preview_file(name="broken", revision=2)
        broken.update(
            {
                "annotations": ["not an annotation"],
                "created_at": datetime.datetime(2020, 1, 1),
            }
        )
        self.run_command()
        self.assertEqual(self.stored_time(self.preview_file_id), 0.04)


class DumpDatabaseTestCase(unittest.TestCase):
    def test_local_dump_is_kept_when_the_upload_fails(self):
        dumps = []

        def write_dump(*args):
            filename = args[-1]
            with open(filename, "wb") as dump_file:
                dump_file.write(b"dump")
            dumps.append(filename)
            return filename

        with patch.object(
            backup_service, "generate_db_backup", side_effect=write_dump
        ), patch.object(
            backup_service,
            "store_db_backup",
            side_effect=ConnectionError("storage down"),
        ):
            with self.assertRaises(ConnectionError):
                commands_service.dump_database(store=True)
        self.addCleanup(os.remove, dumps[0])
        self.assertTrue(os.path.exists(dumps[0]))
