import datetime
import io
import json as stdlib_json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import MagicMock, patch

import click
import pytest
import redis
from alembic.script import ScriptDirectory
from click.testing import CliRunner
from sqlalchemy.engine.url import make_url

from tests.base import ApiDBTestCase
from zou.app import config
from zou.app.commands import commands_service as commands
from zou.app.models.entity_type import EntityType
from zou.app.models.person import Person
from zou.app.models.plugin import Plugin
from zou.app.models.task_type import TaskType
from zou.app.services import persons_service, preview_files_service
from zou.app.stores import auth_tokens_store, config_store, file_store
from zou.app.utils import auth, fields, progress as progress_utils
from zou.cli import _get_alembic_config, cli


def totimestamp(dt, epoch=datetime.datetime(1970, 1, 1)):
    td = dt - epoch
    return (td.microseconds + (td.seconds + td.days * 86400) * 10**6) / 10**6


class CommandsTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.store = auth_tokens_store
        self.store.clear()

    def test_clean_auth_tokens_keeps_the_revoked_tokens_revoked(self):
        self.store.add("revoked-jti", "true")
        commands.clean_auth_tokens()
        self.assertTrue(self.store.is_revoked("revoked-jti"))

    def test_init_data(self):
        commands.init_data()
        task_types = TaskType.get_all()
        entity_types = EntityType.get_all()
        self.assertEqual(len(task_types), 13)
        self.assertEqual(
            sorted(entity_type.name for entity_type in entity_types),
            [
                "Character",
                "Concept",
                "ConceptFolder",
                "Edit",
                "Environment",
                "Episode",
                "FX",
                "Prop",
                "Scene",
                "Sequence",
                "Shot",
            ],
        )

    def test_init_data_creates_concept_task_type(self):
        commands.init_data()
        concept_task_types = TaskType.get_all_by(for_entity="Concept")
        self.assertEqual(len(concept_task_types), 1)
        self.assertEqual(concept_task_types[0].name, "Concept")


class DisableTwoFactorAuthenticationCommandTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_person()
        self.person_id = str(self.person.id)
        self.person_email = self.person.email
        self.person_desktop_login = self.person.desktop_login
        self.runner = CliRunner()

    def enable_totp(self):
        self.person.update(
            {"totp_enabled": True, "totp_secret": "JBSWY3DPEHPK3PXP"}
        )

    def test_disable_by_email(self):
        self.enable_totp()
        result = self.runner.invoke(
            cli,
            ["disable-two-factor-authentication", self.person_email],
        )
        self.assertEqual(result.exit_code, 0)
        self.assertIn("Two-factor authentication is disabled", result.output)
        person = Person.get(self.person_id)
        self.assertFalse(person.totp_enabled)
        self.assertIsNone(person.totp_secret)

    def test_disable_by_desktop_login(self):
        self.enable_totp()
        result = self.runner.invoke(
            cli,
            [
                "disable-two-factor-authentication",
                self.person_desktop_login,
            ],
        )
        self.assertEqual(result.exit_code, 0)
        self.assertIn("Two-factor authentication is disabled", result.output)
        person = Person.get(self.person_id)
        self.assertFalse(person.totp_enabled)
        self.assertIsNone(person.totp_secret)

    def test_disable_person_not_found(self):
        result = self.runner.invoke(
            cli,
            [
                "disable-two-factor-authentication",
                "nonexistent@example.com",
            ],
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("No user has the email", result.output)

    def test_disable_two_factor_not_enabled(self):
        result = self.runner.invoke(
            cli,
            ["disable-two-factor-authentication", self.person_email],
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("is not enabled", result.output)


class ChangePasswordCommandTestCase(ApiDBTestCase):
    def test_change_password_person_not_found(self):
        result = CliRunner().invoke(
            cli,
            [
                "change-password",
                "nonexistent@example.com",
                "--password",
                "mysecretpwd",
            ],
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("No user has the email", result.output)

    @pytest.mark.real_bcrypt
    def test_change_password(self):
        self.generate_fixture_person()

        result = CliRunner().invoke(
            cli,
            ["change-password", self.person.email, "--password", "n3wsecret"],
        )

        self.assertEqual(result.exit_code, 0, result.output)
        password = Person.get(self.person.id).password
        self.assertTrue(auth.check_password(password, "n3wsecret"))

    @pytest.mark.real_bcrypt
    def test_a_short_password_is_refused(self):
        person_id = self.generate_fixture_person().id
        self.spare_fixtures_from_rollbacks()

        result = CliRunner().invoke(
            cli, ["change-password", self.person.email, "--password", "short"]
        )

        self.assertEqual(result.exit_code, 1)
        password = Person.get(person_id).password
        self.assertTrue(auth.check_password(password, "mypassword"))


class ReloadConfigCommandTestCase(ApiDBTestCase):
    def test_reload_config_fails_when_redis_is_down(self):
        with patch.object(
            config_store.config_store,
            "ping",
            side_effect=redis.ConnectionError(),
        ):
            result = CliRunner().invoke(cli, ["reload-config"])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("cannot connect to Redis", result.output)
        self.assertNotIn("is sent to Redis", result.output)


class SetPersonAsActiveCommandTestCase(ApiDBTestCase):
    def test_already_active_person_at_the_user_limit(self):
        self.generate_fixture_person()
        self.addCleanup(setattr, config, "USER_LIMIT", config.USER_LIMIT)
        config.USER_LIMIT = persons_service.count_active_users()

        result = CliRunner().invoke(
            cli, ["set-person-as-active", self.person.email]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"The user {self.person.email} is active", result.output)

    def test_an_inactive_person_is_not_activated_past_the_user_limit(self):
        self.generate_fixture_person()
        self.person.update({"active": False})
        self.addCleanup(setattr, config, "USER_LIMIT", config.USER_LIMIT)
        config.USER_LIMIT = persons_service.count_active_users()
        person_id = self.person.id
        self.spare_fixtures_from_rollbacks()

        result = CliRunner().invoke(
            cli, ["set-person-as-active", self.person.email]
        )

        self.assertEqual(result.exit_code, 1)
        self.assertFalse(Person.get(person_id).active)

    def test_unactive_deactivates_the_person(self):
        self.generate_fixture_person()

        result = CliRunner().invoke(
            cli, ["set-person-as-active", self.person.email, "--unactive"]
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(Person.get(self.person.id).active)


class SyncWithLdapServerCommandTestCase(ApiDBTestCase):
    def test_the_sync_runs_at_the_user_limit(self):
        """
        The sync also disables the persons who left: this is what frees
        places when the limit is reached.
        """
        self.addCleanup(setattr, config, "USER_LIMIT", config.USER_LIMIT)
        config.USER_LIMIT = persons_service.count_active_users()

        with patch.object(
            commands, "sync_with_ldap_server", return_value=0
        ) as sync:
            result = CliRunner().invoke(cli, ["sync-with-ldap-server"])

        sync.assert_called_once()
        self.assertEqual(result.exit_code, 0)


class RenormalizeMoviePreviewFilesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_fixture_person()
        self.generate_fixture_task()
        self.preview_file = self.generate_fixture_preview_file(status="broken")
        self.preview_file_id = str(self.preview_file.id)

    def _run_renormalize(self):
        buf = io.StringIO()
        with redirect_stderr(buf):
            commands.renormalize_movie_preview_files(
                preview_file_id=self.preview_file_id,
                all_broken=True,
            )
        return buf.getvalue()

    def test_skips_when_source_missing_in_storage(self):
        with patch.object(
            file_store, "exists_movie", return_value=False
        ), patch.object(
            preview_files_service, "prepare_and_store_movie"
        ) as mock_prepare:
            output = self._run_renormalize()

        self.assertIn("The storage does not have the source movie", output)
        mock_prepare.assert_not_called()

    def test_skips_when_local_copy_missing(self):
        missing_path = "/tmp/zou-test-source-does-not-exist.mp4"
        with patch.object(
            file_store, "exists_movie", return_value=True
        ), patch.object(
            file_store,
            "get_local_movie_path",
            return_value=missing_path,
        ), patch(
            "zou.app.commands.commands_service.shutil.copyfile"
        ), patch(
            "zou.app.commands.commands_service.config.FS_BACKEND", "local"
        ), patch(
            "zou.app.commands.commands_service.config.ENABLE_JOB_QUEUE", False
        ), patch.object(
            preview_files_service, "prepare_and_store_movie"
        ) as mock_prepare:
            output = self._run_renormalize()

        self.assertIn("The local copy of the source movie is missing", output)
        mock_prepare.assert_not_called()

    def test_source_missing_marks_preview_as_missing(self):
        from zou.app.models.preview_file import PreviewFile

        with patch.object(
            file_store, "exists_movie", return_value=False
        ), patch.object(preview_files_service, "prepare_and_store_movie"):
            self._run_renormalize()

        reloaded = PreviewFile.get(self.preview_file_id)
        self.assertEqual(reloaded.status.code, "missing")

    def test_all_missing_filter_selects_only_missing_rows(self):
        from zou.app.models.preview_file import PreviewFile

        # Existing self.preview_file has status="broken"; add a missing one.
        missing_preview = self.generate_fixture_preview_file(
            name="missing_one", revision=2, status="missing"
        )
        missing_id = str(missing_preview.id)
        seen_ids = []

        def fake_exists(prefix, pid):
            seen_ids.append(pid)
            return False

        buf = io.StringIO()
        with redirect_stdout(buf), patch.object(
            file_store, "exists_movie", side_effect=fake_exists
        ), patch.object(preview_files_service, "prepare_and_store_movie"):
            commands.renormalize_movie_preview_files(all_missing=True)

        self.assertIn(missing_id, seen_ids)
        self.assertNotIn(self.preview_file_id, seen_ids)
        # The broken row must still be broken; the missing row stays missing.
        self.assertEqual(
            PreviewFile.get(self.preview_file_id).status.code, "broken"
        )
        self.assertEqual(PreviewFile.get(missing_id).status.code, "missing")

    def test_multiple_preview_file_ids_are_all_processed(self):
        second_preview = self.generate_fixture_preview_file(
            name="second", revision=2, status="broken"
        )
        second_id = str(second_preview.id)
        seen_ids = []

        def fake_exists(prefix, pid):
            seen_ids.append(pid)
            return False

        buf = io.StringIO()
        with redirect_stdout(buf), patch.object(
            file_store, "exists_movie", side_effect=fake_exists
        ), patch.object(preview_files_service, "prepare_and_store_movie"):
            commands.renormalize_movie_preview_files(
                preview_file_id=[self.preview_file_id, second_id]
            )

        self.assertIn(self.preview_file_id, seen_ids)
        self.assertIn(second_id, seen_ids)

    def test_explicit_preview_file_id_bypasses_mp4_extension_filter(self):
        from zou.app.models.preview_file import PreviewFile

        non_mp4_preview = PreviewFile.create(
            name="mov_preview",
            revision=1,
            description="test description",
            source="pytest",
            task_id=self.task.id,
            extension="mov",
            person_id=self.person.id,
            position=1,
            status="broken",
            duration=10,
        )
        non_mp4_id = str(non_mp4_preview.id)
        seen_ids = []

        def fake_exists(prefix, pid):
            seen_ids.append(pid)
            return False

        buf = io.StringIO()
        with redirect_stdout(buf), patch.object(
            file_store, "exists_movie", side_effect=fake_exists
        ), patch.object(preview_files_service, "prepare_and_store_movie"):
            commands.renormalize_movie_preview_files(
                preview_file_id=[non_mp4_id]
            )

        self.assertIn(non_mp4_id, seen_ids)

    def test_bulk_scan_still_filters_by_mp4_extension(self):
        from zou.app.models.preview_file import PreviewFile

        non_mp4_preview = PreviewFile.create(
            name="mov_preview_bulk",
            revision=1,
            description="test description",
            source="pytest",
            task_id=self.task.id,
            extension="mov",
            person_id=self.person.id,
            position=1,
            status="broken",
            duration=10,
        )
        non_mp4_id = str(non_mp4_preview.id)
        seen_ids = []

        def fake_exists(prefix, pid):
            seen_ids.append(pid)
            return False

        buf = io.StringIO()
        with redirect_stdout(buf), patch.object(
            file_store, "exists_movie", side_effect=fake_exists
        ), patch.object(preview_files_service, "prepare_and_store_movie"):
            commands.renormalize_movie_preview_files(all_broken=True)

        self.assertIn(self.preview_file_id, seen_ids)
        self.assertNotIn(non_mp4_id, seen_ids)

    def test_project_id_filter_joins_the_task(self):
        # PreviewFile has no project column: the filter used to read one
        # and raise before any row was looked at.
        seen_ids = []

        def fake_exists(prefix, pid):
            seen_ids.append(pid)
            return False

        with redirect_stderr(io.StringIO()), patch.object(
            file_store, "exists_movie", side_effect=fake_exists
        ), patch.object(preview_files_service, "prepare_and_store_movie"):
            commands.renormalize_movie_preview_files(
                all_broken=True, project_id=str(self.project.id)
            )
            # The run above marked the preview as missing. The command
            # exits on an empty selection, and the app teardown then rolls
            # the test transaction back: this call has to come last.
            with self.assertRaises(click.ClickException) as context:
                commands.renormalize_movie_preview_files(
                    all_missing=True, project_id=fields.gen_uuid()
                )

        self.assertEqual(seen_ids, [self.preview_file_id])
        self.assertIn("No preview file matches", context.exception.message)

    def test_cli_accepts_repeated_preview_file_id_option(self):
        runner = CliRunner()
        with patch.object(
            commands, "renormalize_movie_preview_files", return_value=0
        ) as mock_cmd:
            result = runner.invoke(
                cli,
                [
                    "renormalize-movie-preview-files",
                    "--preview-file-id",
                    "id1",
                    "--preview-file-id",
                    "id2",
                ],
            )

        self.assertEqual(result.exit_code, 0)
        mock_cmd.assert_called_once()
        args, kwargs = mock_cmd.call_args
        self.assertEqual(args[0], ("id1", "id2"))


class SyncCommandsTestCase(ApiDBTestCase):
    def test_page_size_reaches_the_sync_service(self):
        from zou.app.commands import sync_files_service, sync_service

        with patch.object(sync_service, "init"), patch.object(
            sync_service, "run_last_events_sync"
        ) as events_sync, patch.object(
            sync_files_service, "run_last_events_files"
        ) as files_sync, redirect_stdout(
            io.StringIO()
        ):
            commands.import_last_changes_from_another_instance(
                "http://source", "login", "password", minutes=5, limit=7
            )
            commands.import_last_file_changes_from_another_instance(
                "http://source", "login", "password", minutes=5, limit=9
            )
        events_sync.assert_called_once_with(minutes=5, limit=7)
        files_sync.assert_called_once_with(minutes=5, limit=9)

    def test_clean_tasks_data_requires_a_project_id(self):
        runner = CliRunner()
        with patch.object(commands, "reset_tasks_data") as reset:
            result = runner.invoke(cli, ["clean-tasks-data"])
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("--project-id", result.output)
        reset.assert_not_called()

    def test_sync_credentials_come_from_the_environment(self):
        env = {"SYNC_LOGIN": "bot@studio.com", "SYNC_PASSWORD": "s3cret-pass"}
        with patch.dict(os.environ, env), patch.object(
            commands, "import_data_from_another_instance"
        ) as sync:
            result = CliRunner().invoke(cli, ["sync-full"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            sync.call_args.args[1:3], ("bot@studio.com", "s3cret-pass")
        )
        self.assertNotIn("s3cret-pass", result.output)

    def test_sync_full_files_exits_1_on_errors(self):
        # Scripts chain the sync with other steps on the exit code.
        errors = {"previews": {"preview-id": "Connection reset"}}
        with patch.object(
            commands, "import_files_from_another_instance", return_value=errors
        ):
            result = CliRunner().invoke(cli, ["sync-full-files"])

        self.assertEqual(result.exit_code, 1)
        self.assertIn("Connection reset", result.output)

    def test_sync_push_is_silent_by_default(self):
        # A bulk import with events floods the target with live events.
        with patch.object(
            commands, "push_project_to_target", return_value=0
        ) as push:
            result = CliRunner().invoke(
                cli, ["sync-push", "--target", "http://t", "--project", "p"]
            )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(push.call_args.kwargs["silent"])

    def test_sync_push_exits_1_when_rows_are_not_pushed(self):
        with patch.object(commands, "push_project_to_target", return_value=3):
            result = CliRunner().invoke(
                cli, ["sync-push", "--target", "http://t", "--project", "p"]
            )

        self.assertEqual(result.exit_code, 1)
        self.assertIn("3 rows are not pushed", result.output)


class CreateAdminCommandTestCase(ApiDBTestCase):
    """
    The command a studio runs on an empty instance, and the one it reaches
    for when it has locked itself out.
    """

    def setUp(self):
        super().setUp()
        self.runner = CliRunner()

    def test_create_admin(self):
        # admin@example.com is the one address the command lets through
        # without the deliverability check, which is what makes it usable on
        # a fresh instance with no real mailbox yet.
        result = self.runner.invoke(
            cli,
            ["create-admin", "admin@example.com", "--password", "mysecretpwd"],
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("The admin admin@example.com is created", result.output)

        person = Person.get_by(email="admin@example.com")
        self.assertEqual(person.role.code, "admin")

    def test_create_admin_upgrades_an_existing_person(self):
        """
        Given an email that is already known, the command promotes that
        person instead of failing. It is how a studio recovers from having
        no admin left, and it bypasses the protected accounts guard, so it
        deserves to be stated.
        """
        self.generate_fixture_person()
        self.assertNotEqual(self.person.role.code, "admin")

        result = self.runner.invoke(
            cli, ["create-admin", self.person.email, "--password", "unused"]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(
            f"The user {self.person.email} is now an admin", result.output
        )
        self.assertEqual(Person.get(self.person.id).role.code, "admin")

    def test_create_admin_refuses_a_short_password(self):
        result = self.runner.invoke(
            cli, ["create-admin", "admin@example.com", "--password", "short"]
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("The password is too short", result.output)
        self.assertIsNone(Person.get_by(email="admin@example.com"))

    def test_create_admin_refuses_an_invalid_email(self):
        result = self.runner.invoke(
            cli, ["create-admin", "not-an-email", "--password", "mysecretpwd"]
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("The email is not valid", result.output)

    def test_create_admin_respects_the_user_limit(self):
        self.addCleanup(setattr, config, "USER_LIMIT", config.USER_LIMIT)
        config.USER_LIMIT = persons_service.count_active_users()

        result = self.runner.invoke(
            cli,
            ["create-admin", "admin@example.com", "--password", "mysecretpwd"],
        )

        self.assertEqual(result.exit_code, 1)
        self.assertIn("user limit", result.output)
        self.assertIsNone(Person.get_by(email="admin@example.com"))


class CreateBotCommandTestCase(ApiDBTestCase):
    """
    A bot has no password: the token printed at creation is the only way to
    reach the api as it, and it is printed once.
    """

    def setUp(self):
        super().setUp()
        self.runner = CliRunner()

    def test_create_bot(self):
        result = self.runner.invoke(
            cli,
            [
                "create-bot",
                "--email",
                "admin@example.com",
                "--name",
                "Render Bot",
                "--expiration-date",
                "2030-01-01",
                "--role",
                "user",
            ],
        )
        self.assertEqual(result.exit_code, 0, result.output)

        bot = Person.get_by(email="admin@example.com")
        self.assertTrue(bot.is_bot)
        self.assertEqual(bot.first_name, "Render Bot")
        self.assertEqual(bot.role.code, "user")
        self.assertIsNone(bot.password)

        # The token is the deliverable of the command, not a log line.
        token = result.output.strip().splitlines()[-1]
        self.assertGreater(len(token), 20)


class ListPluginsCommandTestCase(ApiDBTestCase):
    """
    The JSON output is meant to be piped into another tool, so it has to
    be parseable, not just printed.
    """

    def setUp(self):
        super().setUp()
        self.runner = CliRunner()

    def test_json_output_is_valid_json(self):
        Plugin.create(
            plugin_id="studio-tools",
            name="Studio Tools",
            version="1.0.0",
            maintainer_name="Ellen Ripley",
            license="MIT",
        )
        result = self.runner.invoke(cli, ["list-plugins", "--format", "json"])
        self.assertEqual(result.exit_code, 0, result.output)
        plugins = stdlib_json.loads(result.output)
        self.assertEqual(plugins[0]["Plugin ID"], "studio-tools")
        self.assertEqual(plugins[0]["Name"], "Studio Tools")


class UpgradeDbTelemetryTestCase(ApiDBTestCase):
    """
    Most deployments run upgrade-db on every boot, so the telemetry has to
    follow the schema moving, not the command running.
    """

    def setUp(self):
        super().setUp()
        self.runner = CliRunner()

    def run_upgrade_db(
        self,
        current_rev,
        head_rev="head-rev",
        *args,
        known_revs=None,
        read_error=None,
        send_error=None,
    ):
        connection = MagicMock()
        connection.execute.return_value.first.return_value = (
            (current_rev,) if current_rev is not None else None
        )
        connection.execute.side_effect = read_error
        engine = MagicMock()
        engine.connect.return_value.__enter__.return_value = connection

        if known_revs is None:
            known_revs = [
                rev for rev in (current_rev, head_rev) if rev is not None
            ]
        script = MagicMock()
        script.get_current_head.return_value = head_rev
        script.walk_revisions.return_value = [
            MagicMock(revision=rev) for rev in known_revs
        ]

        with patch("sqlalchemy.create_engine", return_value=engine), patch(
            "alembic.script.ScriptDirectory.from_config", return_value=script
        ), patch("alembic.command.upgrade") as upgrade, patch(
            "zou.app.commands.telemetry_service.send_main_infos",
            side_effect=send_error,
        ) as send:
            result = self.runner.invoke(cli, ["upgrade-db", *args])

        self.assertEqual(result.exit_code, 0, result.output)
        self.upgrade = upgrade
        return send

    def test_no_telemetry_when_the_schema_did_not_move(self):
        # The restart case: a container boots, upgrade-db is a no-op.
        self.run_upgrade_db("head-rev").assert_not_called()

    def test_telemetry_on_an_actual_upgrade(self):
        self.run_upgrade_db("old-rev").assert_called_once()

    def test_telemetry_on_a_fresh_install(self):
        # No alembic_version table yet: that is a new instance to count.
        self.run_upgrade_db(None).assert_called_once()

    def test_no_telemetry_flag_still_wins(self):
        self.run_upgrade_db(
            "old-rev", "head-rev", "--no-telemetry"
        ).assert_not_called()

    def test_no_telemetry_on_a_hosted_instance(self):
        with patch.dict(os.environ, {"IS_SELF_HOSTED": "false"}):
            self.run_upgrade_db("old-rev").assert_not_called()

    def test_a_telemetry_failure_does_not_fail_the_upgrade(self):
        # A boot script stops on a non-zero exit code.
        self.run_upgrade_db("old-rev", send_error=RuntimeError("offline"))

    def test_a_database_with_no_alembic_version_table_is_upgraded(self):
        send = self.run_upgrade_db(None, read_error=Exception("no table"))

        send.assert_called_once()

    def test_a_pre_squash_revision_catches_up_with_the_legacy_chain(self):
        self.run_upgrade_db("pre-squash-rev", known_revs=["head-rev"])

        self.assertEqual(
            [call.args[1] for call in self.upgrade.call_args_list],
            ["a1b2c3d4e5f6", "head"],
        )


class ProbePreviewFilesCommandTestCase(ApiDBTestCase):
    def test_summary_reports_missing_not_failed(self):
        # probe_preview_files only ever yields "ok" or "missing" (see
        # preview_file_states_service.probe_file_states): the summary it
        # prints must say so, not "missing or failed", which the probe
        # itself never records.
        from collections import Counter

        with patch.object(
            commands.preview_file_states_service,
            "probe_preview_files",
            return_value=Counter({"pictures/tiles": 2, "movies/lowdef": 0}),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                commands.probe_preview_files()
        printed = output.getvalue()
        self.assertIn("pictures/tiles: 2 missing", printed)
        self.assertNotIn("or failed", printed)


class GeneratePreviewExtraOnlyMissingTilesTestCase(ApiDBTestCase):
    def run_command(self, *args):
        return CliRunner().invoke(
            cli, ["generate-preview-extra", *args], catch_exceptions=False
        )

    def test_queued_movies_are_reported(self):
        from collections import Counter

        summary = Counter(
            {
                "checked": 4,
                "queued": 2,
                "stored": 1,
                "recently_attempted": 1,
                "storage_errors": 0,
            }
        )
        with patch.object(
            commands.preview_maintenance_service,
            "queue_missing_tiles",
            return_value=summary,
        ) as queue_missing_tiles:
            result = self.run_command(
                "--only-missing-tiles", "--force", "--limit", "10"
            )
        self.assertEqual(result.exit_code, 0)
        self.assertTrue(queue_missing_tiles.call_args.kwargs["force"])
        self.assertEqual(queue_missing_tiles.call_args.kwargs["limit"], 10)
        self.assertIn("4 movies checked", result.output)
        self.assertIn("2 queued", result.output)
        self.assertIn("1 already there", result.output)
        self.assertIn("1 skipped", result.output)

    def test_tile_options_are_exclusive(self):
        with patch.object(
            commands.preview_maintenance_service, "queue_missing_tiles"
        ) as queue_missing_tiles:
            result = self.run_command("--only-missing-tiles", "--with-tiles")
        self.assertNotEqual(result.exit_code, 0)
        queue_missing_tiles.assert_not_called()
        self.assertIn("--only-missing-tiles", result.output)

    def test_a_disabled_job_queue_is_reported(self):
        from zou.app.exceptions import JobQueueDisabledException

        with patch.object(
            commands.preview_maintenance_service,
            "queue_missing_tiles",
            side_effect=JobQueueDisabledException("No job queue: ..."),
        ):
            result = self.run_command("--only-missing-tiles")
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("No job queue", result.output)


class ProgressOptionTestCase(ApiDBTestCase):
    def invoke(self, *args):
        return CliRunner().invoke(cli, list(args), catch_exceptions=False)

    def reported_progress(self, mock):
        return mock.call_args.kwargs["progress"]

    def test_probe_preview_files_reports_progress_on_demand(self):
        from collections import Counter

        with patch.object(
            commands.preview_file_states_service,
            "probe_preview_files",
            return_value=Counter(),
        ) as probe:
            self.invoke("probe-preview-files")
            self.assertIsInstance(
                self.reported_progress(probe), progress_utils.NullProgress
            )
            self.invoke("probe-preview-files", "--progress")
            self.assertNotIsInstance(
                self.reported_progress(probe), progress_utils.NullProgress
            )

    def test_queue_missing_tiles_reports_progress_on_demand(self):
        from collections import Counter

        with patch.object(
            commands.preview_maintenance_service,
            "queue_missing_tiles",
            return_value=Counter(),
        ) as queue:
            self.invoke("generate-preview-extra", "--only-missing-tiles")
            self.assertIsInstance(
                self.reported_progress(queue), progress_utils.NullProgress
            )
            self.invoke(
                "generate-preview-extra", "--only-missing-tiles", "--progress"
            )
            self.assertNotIsInstance(
                self.reported_progress(queue), progress_utils.NullProgress
            )

    def test_generate_preview_extra_reports_progress_on_demand(self):
        with patch.object(
            commands.preview_maintenance_service, "generate_preview_extra"
        ) as generate:
            self.invoke("generate-preview-extra", "--with-tiles")
            self.assertIsInstance(
                self.reported_progress(generate), progress_utils.NullProgress
            )
            self.invoke("generate-preview-extra", "--with-tiles", "--progress")
            self.assertNotIsInstance(
                self.reported_progress(generate), progress_utils.NullProgress
            )


class MigrationGraphTestCase(unittest.TestCase):
    def test_the_migrations_have_a_single_head(self):
        """
        upgrade-db asks Alembic for the head and stops when there are
        several. Two migrations written on the same parent broke the
        deployment after #1243, while this suite, which builds its schema
        from the models, stayed green.
        """
        heads = ScriptDirectory.from_config(_get_alembic_config()).get_heads()
        self.assertEqual(len(heads), 1, heads)

    def test_the_database_password_reaches_alembic_unchanged(self):
        # configparser reads the % of the percent-encoded URI as
        # interpolation tokens.
        with patch.dict(os.environ, {"DB_PASSWORD": "p=ss%word"}):
            url = _get_alembic_config().get_main_option("sqlalchemy.url")

        self.assertEqual(make_url(url).password, "p=ss%word")


class ExitCodeTestCase(ApiDBTestCase):
    """
    Scripts and agents read the exit code: 0 for success, 1 for a
    failure, 2 for incorrect arguments.
    """

    def setUp(self):
        super().setUp()
        self.runner = CliRunner()

    def test_an_unexpected_error_is_one_line_with_exit_code_1(self):
        with patch.object(
            commands, "reset_search_index", side_effect=ValueError("boom")
        ):
            result = self.runner.invoke(cli, ["reset-search-index"])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Error: ValueError: boom", result.output)
        self.assertNotIn("Traceback", result.output)

    def test_is_db_ready_fails_when_the_database_is_not_initialized(self):
        with patch("zou.app.utils.dbhelpers.is_init", return_value=False):
            result = self.runner.invoke(cli, ["is-db-ready"])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("not initialized", result.output)

    def test_sync_verify_fails_when_the_counts_differ(self):
        with patch.object(
            commands, "verify_project_against_source", return_value=False
        ):
            result = self.runner.invoke(
                cli, ["sync-verify", "--project", "Agent 327"]
            )
        self.assertEqual(result.exit_code, 1)

    def test_renormalize_without_a_selection_is_a_usage_error(self):
        result = self.runner.invoke(cli, ["renormalize-movie-preview-files"])
        self.assertEqual(result.exit_code, 2)

    def test_renormalize_fails_when_a_preview_fails(self):
        with patch.object(
            commands, "renormalize_movie_preview_files", return_value=2
        ):
            result = self.runner.invoke(
                cli, ["renormalize-movie-preview-files", "--all-broken"]
            )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("2 preview files failed", result.output)

    def test_list_plugins_as_json_without_plugin_is_an_empty_list(self):
        result = self.runner.invoke(cli, ["list-plugins", "--format", "json"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(stdlib_json.loads(result.stdout), [])
