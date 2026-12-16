import io
import logging
import os
import sys
import unittest
from unittest import mock

import prometheus_client
import pytest
from flask import Flask

from zou.app.utils import monitoring

# Part of the optional "monitoring" extra.
prometheus_flask_exporter = pytest.importorskip("prometheus_flask_exporter")
import prometheus_flask_exporter.multiprocess  # noqa: E402


class MonitoringTestCase(unittest.TestCase):
    def test_init_monitoring_without_multiproc_dir(self):
        """
        Outside gunicorn (e.g. rq workers), PROMETHEUS_MULTIPROC_DIR is
        unset and the single-process fallback must not crash.
        """
        env = {
            key: value
            for key, value in os.environ.items()
            if key.lower() != "prometheus_multiproc_dir"
        }
        app = Flask(__name__)
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.multiple(
            monitoring.config,
            PROMETHEUS_METRICS_ENABLED=True,
            SENTRY_ENABLED=False,
        ), mock.patch.object(
            monitoring,
            "prometheus_flask_exporter",
            prometheus_flask_exporter,
            create=True,
        ), mock.patch.object(
            prometheus_client,
            "REGISTRY",
            prometheus_client.CollectorRegistry(),
        ):
            monitoring.init_monitoring(app)

        self.assertIn(
            "/metrics", [rule.rule for rule in app.url_map.iter_rules()]
        )

    def test_sentry_events_do_not_carry_job_arguments(self):
        # KITSU-API-531: a chat credential was readable in the rq-job extra.
        pytest.importorskip("sentry_sdk")
        from sentry_sdk.scrubber import DEFAULT_DENYLIST, EventScrubber
        from sentry_sdk.utils import AnnotatedValue

        sentry_sdk = mock.MagicMock()
        with mock.patch.multiple(
            monitoring.config,
            PROMETHEUS_METRICS_ENABLED=False,
            SENTRY_ENABLED=True,
            SENTRY_DEBUG_URL=None,
        ), mock.patch.multiple(
            monitoring,
            create=True,
            sentry_sdk=sentry_sdk,
            FlaskIntegration=mock.MagicMock(),
            RqIntegration=mock.MagicMock(),
            SqlalchemyIntegration=mock.MagicMock(),
            EventScrubber=EventScrubber,
            DEFAULT_DENYLIST=DEFAULT_DENYLIST,
        ):
            monitoring.init_monitoring(Flask(__name__))

        frame = {
            "vars": {
                "webhook": "secret-url",
                "organisation": {
                    "name": "Studio",
                    "chat_token_discord": "secret",
                    "chat_token_slack": "secret",
                    "chat_webhook_mattermost": "secret",
                },
            }
        }
        job = {
            "job_id": "job-1",
            "func": "zou.app.utils.chats.send_to_discord",
            "args": ["secret-token", "user", "comment"],
            "kwargs": {"locale": "en"},
            "description": "send_email('secret-body')",
        }
        event = {
            "extra": {"rq-job": job},
            "exception": {
                "values": [{"stacktrace": {"frames": [frame]}}],
            },
        }
        sentry_sdk.init.call_args.kwargs["event_scrubber"].scrub_event(event)

        self.assertEqual(job["job_id"], "job-1")
        self.assertEqual(job["func"], "zou.app.utils.chats.send_to_discord")
        self.assertEqual(frame["vars"]["organisation"]["name"], "Studio")
        for scrubbed in [
            job["args"],
            job["kwargs"],
            job["description"],
            frame["vars"]["webhook"],
            frame["vars"]["organisation"]["chat_token_discord"],
            frame["vars"]["organisation"]["chat_token_slack"],
            frame["vars"]["organisation"]["chat_webhook_mattermost"],
        ]:
            self.assertIsInstance(scrubbed, AnnotatedValue)


class LoggingTestCase(unittest.TestCase):
    def setUp(self):
        root = logging.getLogger()
        self.addCleanup(setattr, root, "handlers", root.handlers)
        self.addCleanup(root.setLevel, root.level)

    def test_info_goes_to_stdout_and_warnings_to_stderr(self):
        root = logging.getLogger()
        root.handlers = []
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(
            monitoring.config, "LOG_LEVEL", "INFO"
        ), mock.patch.object(sys, "stdout", stdout), mock.patch.object(
            sys, "stderr", stderr
        ):
            monitoring.configure_logging()
        logger = logging.getLogger("zou.test")
        logger.debug("hidden")
        logger.info("journal")
        logger.warning("careful")
        self.assertIn("journal", stdout.getvalue())
        self.assertNotIn("careful", stdout.getvalue())
        self.assertIn("careful", stderr.getvalue())
        self.assertNotIn("journal", stderr.getvalue())
        self.assertNotIn("hidden", stdout.getvalue() + stderr.getvalue())

    def test_a_host_logging_setup_is_kept(self):
        root = logging.getLogger()
        handler = logging.NullHandler()
        root.handlers = [handler]
        monitoring.configure_logging()
        self.assertEqual(root.handlers, [handler])


class RequestIdTestCase(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        with mock.patch.multiple(
            monitoring.config,
            PROMETHEUS_METRICS_ENABLED=False,
            SENTRY_ENABLED=False,
        ):
            monitoring.init_monitoring(self.app)

        @self.app.route("/ping")
        def ping():
            logging.getLogger("zou.test").warning("pong")
            return "pong"

        self.client = self.app.test_client()

    def test_each_response_carries_a_request_id(self):
        first = self.client.get("/ping").headers["X-Request-ID"]
        second = self.client.get("/ping").headers["X-Request-ID"]
        self.assertEqual(len(first), 32)
        self.assertNotEqual(first, second)

    def test_the_proxy_request_id_is_kept(self):
        response = self.client.get(
            "/ping", headers={"X-Request-ID": "nginx-1234"}
        )
        self.assertEqual(response.headers["X-Request-ID"], "nginx-1234")

    def test_an_unsafe_request_id_is_replaced(self):
        response = self.client.get(
            "/ping", headers={"X-Request-ID": "a b<script>"}
        )
        self.assertNotIn("script", response.headers["X-Request-ID"])

    def test_the_logs_of_a_request_carry_its_id(self):
        handler = logging.Handler()
        handler.emit = mock.MagicMock()
        handler.addFilter(monitoring.RequestIdFilter())
        logger = logging.getLogger("zou.test")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.client.get("/ping", headers={"X-Request-ID": "req-42"})
        record = handler.emit.call_args.args[0]
        self.assertEqual(record.request_id, "req-42")
