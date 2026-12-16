import unittest
from unittest.mock import MagicMock, patch

import jwt as pyjwt
import requests
from flask_jwt_extended import create_access_token, decode_token
from flask_jwt_extended.config import config as jwt_config
from meilisearch.errors import MeilisearchApiError

from tests.base import ApiDBTestCase
from zou.app import (
    app as zou_app,
    config,
    indexer_key_error,
    init_saml_client,
    server_error,
    warn_about_overridden_settings,
    warn_about_unsafe_settings,
)
from zou.app.models.person import Person
from zou.app.services import persons_service


class OverriddenSettingsWarningTestCase(unittest.TestCase):
    """
    A remote setup uploads the source movie whatever
    PREVIEW_SAVE_SOURCE_FILE says: say so rather than letting the setting
    read as being in effect.
    """

    def warn(self, is_remote, save_source_file):
        app = MagicMock()
        config_object = MagicMock()
        config_object.PREVIEW_SAVE_SOURCE_FILE = save_source_file
        with patch(
            "zou.app.services.preview_files_service"
            ".is_remote_normalization_enabled",
            return_value=is_remote,
        ):
            warn_about_overridden_settings(app, config_object)
        return app.logger.warning.call_args

    def test_remote_setup_without_the_setting_warns(self):
        call = self.warn(is_remote=True, save_source_file=False)
        self.assertIsNotNone(call)
        self.assertIn("PREVIEW_SAVE_SOURCE_FILE", call.args[0])

    def test_nothing_is_said_when_the_setting_is_in_effect(self):
        self.assertIsNone(self.warn(is_remote=True, save_source_file=True))
        self.assertIsNone(self.warn(is_remote=False, save_source_file=False))

    def test_an_unreachable_redis_does_not_break_the_boot(self):
        app = MagicMock()
        config_object = MagicMock()
        config_object.PREVIEW_SAVE_SOURCE_FILE = False
        with patch(
            "zou.app.services.preview_files_service"
            ".is_remote_normalization_enabled",
            side_effect=ConnectionError("redis is down"),
        ):
            warn_about_overridden_settings(app, config_object)
        app.logger.warning.assert_not_called()


class UnsafeSettingsWarningTestCase(unittest.TestCase):
    SAFE_SETTINGS = {
        "ADMIN_TOKEN": "",
        "SECRET_KEY": "a long random value",
        "DEBUG": False,
        "DEBUG_HOST": "127.0.0.1",
        "AUTH_STRATEGY": "auth_local_classic",
        "CORS_ALLOWED_ORIGINS": [],
        "MAIL_DEBUG_BODY": False,
        "MIN_PASSWORD_LENGTH": 8,
        "DATABASE": {"host": "localhost", "password": "mysecretpassword"},
        "TMP_DIR": "/does/not/exist",
    }

    def warnings(self, **settings):
        app = MagicMock()
        warn_about_unsafe_settings(
            app, MagicMock(**{**self.SAFE_SETTINGS, **settings})
        )
        return [call.args[0] for call in app.logger.warning.call_args_list]

    def test_safe_settings_say_nothing(self):
        self.assertEqual(self.warnings(), [])
        self.assertEqual(self.warnings(ADMIN_TOKEN="x" * 32), [])
        self.assertEqual(
            self.warnings(SECRET_KEY="mysecretkey", DEBUG=True), []
        )

    def test_each_unsafe_setting_has_its_warning(self):
        for name, settings in {
            "ADMIN_TOKEN": {"ADMIN_TOKEN": "secret"},
            "SECRET_KEY": {
                "SECRET_KEY": "mysecretkey",
                "DEBUG": True,
                "DEBUG_HOST": "0.0.0.0",
            },
            "AUTH_STRATEGY": {"AUTH_STRATEGY": "auth_local_no_password"},
            "CORS_ALLOWED_ORIGINS": {"CORS_ALLOWED_ORIGINS": ["*"]},
            "MAIL_DEBUG_BODY": {"MAIL_DEBUG_BODY": True},
            "MIN_PASSWORD_LENGTH": {"MIN_PASSWORD_LENGTH": 4},
            "DB_PASSWORD": {
                "DATABASE": {"host": "db", "password": "mysecretpassword"}
            },
        }.items():
            with self.subTest(setting=name):
                warnings = self.warnings(**settings)
                self.assertEqual(len(warnings), 1)
                self.assertIn(name, warnings[0])


class SamlClientStartupTestCase(unittest.TestCase):
    """
    An IdP that does not answer must not stop the boot: the API, the
    workers and the event stream all build the app.
    """

    def test_an_unreachable_idp_does_not_break_the_boot(self):
        app = MagicMock()
        app.extensions = {}
        config_object = MagicMock()
        config_object.SAML_METADATA_URL = "https://idp.example.com/metadata"
        with patch(
            "zou.app.utils.saml.requests.get",
            side_effect=requests.ConnectionError("idp is down"),
        ):
            init_saml_client(app, config_object)
        self.assertNotIn("saml_client", app.extensions)
        app.logger.exception.assert_called_once()


class IndexerErrorHandlerTestCase(unittest.TestCase):
    """
    An indexer error that is not a rejected key must still give a logged
    JSON 500, not escape the handler.
    """

    def test_any_other_indexer_error_is_a_json_500(self):
        response = MagicMock(status_code=404)
        response.text = '{"code": "index_not_found", "message": "No index"}'
        error = MeilisearchApiError("No index", response)
        with zou_app.test_request_context("/"):
            body, status = indexer_key_error(error)
        self.assertEqual(status, 500)
        self.assertTrue(body.json["error"])


class ServerErrorTestCase(unittest.TestCase):
    def test_a_production_500_hides_the_exception(self):
        """
        The message of an unhandled error can carry SQL or paths: outside
        DEBUG, only the log gets it.
        """
        with patch.object(config, "DEBUG", False):
            with zou_app.test_request_context("/"):
                try:
                    raise ValueError("SELECT password FROM person")
                except ValueError as error:
                    body, status = server_error(error)
        self.assertEqual(status, 500)
        self.assertNotIn("stacktrace", body.json)
        self.assertNotIn("password", body.get_data(as_text=True))

    def test_the_log_carries_the_exception_and_the_route_rule(self):
        """
        Sentry builds an issue from the exception of the log record. A
        message without it groups the 500s by path, ids included.
        """
        rule = "/data/tasks/<task_id>"
        with zou_app.test_request_context("/"):
            with patch("zou.app.request") as request:
                request.method = "GET"
                request.url_rule.rule = rule
                with self.assertLogs(zou_app.logger, "ERROR") as logs:
                    try:
                        raise ValueError("boom")
                    except ValueError as error:
                        server_error(error)
        record = logs.records[0]
        self.assertEqual(record.getMessage(), f"Unhandled error on GET {rule}")
        self.assertIs(record.exc_info[0], ValueError)


class JwtCallbacksTestCase(ApiDBTestCase):
    """
    The blocklist check of configure_auth, through a real request.
    """

    def is_accepted(self, token):
        # A fresh client: the login of setUp leaves cookies, and the
        # cookies come before the header.
        response = self.flask_app.test_client().get(
            "auth/authenticated",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertIn(response.status_code, (200, 401))
        return response.status_code == 200

    def test_a_replaced_bot_token_is_refused(self):
        bot = Person.create(
            first_name="Dev",
            last_name="Agent",
            email="dev.agent@example.com",
            is_bot=True,
        )
        old_token = persons_service.create_access_token_for_raw_person(bot)
        new_token = persons_service.create_access_token_for_raw_person(bot)
        self.assertTrue(self.is_accepted(new_token))
        self.assertFalse(self.is_accepted(old_token))

    def test_an_old_api_token_of_a_person_is_refused(self):
        token = create_access_token(
            identity=self.user["id"],
            additional_claims={"identity_type": "person_api"},
            expires_delta=False,
        )
        Person.get(self.user["id"]).update({"jti": decode_token(token)["jti"]})
        self.assertFalse(self.is_accepted(token))

    def test_a_token_without_jti_is_refused(self):
        claims = decode_token(
            create_access_token(
                identity=self.user["id"],
                additional_claims={"identity_type": "person"},
            )
        )
        del claims["jti"]
        token = pyjwt.encode(
            claims, jwt_config.encode_key, algorithm=jwt_config.algorithm
        )
        self.assertFalse(self.is_accepted(token))

    def test_a_token_of_an_unknown_identity_type_is_refused(self):
        token = create_access_token(
            identity=self.user["id"],
            additional_claims={"identity_type": "robot"},
        )
        self.assertFalse(self.is_accepted(token))
