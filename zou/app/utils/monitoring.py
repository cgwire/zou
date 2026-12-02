import logging

from babel.core import UnknownLocaleError
from flask_fs.errors import FileNotFound
from flask_jwt_extended.exceptions import NoAuthorizationError
from jwt import ExpiredSignatureError
from werkzeug.exceptions import Forbidden, NotFound

from zou import __version__ as zou_version
from zou.app import config
from zou.app.exceptions import (
    ModelWithRelationsDeletionException,
    TwoFactorAuthenticationRequiredException,
    WrongIdFormatException,
    WrongParameterException,
    WrongTaskTypeForEntityException,
)
from zou.app.utils import permissions

logger = logging.getLogger(__name__)

# The RQ integration sends the raw job arguments, and the default job
# description repeats them: chat credentials, mail bodies and recipients.
# The chat settings can also be in the local variables of a frame. The
# other keys are the denylists of sentry-sdk 2, which version 3 removed.
SENTRY_SCRUBBED_KEYS = {
    "_csrf",
    "_csrf_token",
    "_session",
    "_xsrf",
    "aiohttp_session",
    "api_key",
    "apikey",
    "args",
    "auth",
    "authorization",
    "chat_token_discord",
    "chat_token_slack",
    "chat_webhook_mattermost",
    "connect.sid",
    "cookie",
    "credentials",
    "csrf",
    "csrf_token",
    "csrftoken",
    "description",
    "ip_address",
    "kwargs",
    "ldap_password",
    "mysql_pwd",
    "passwd",
    "password",
    "phpsessid",
    "private_key",
    "privatekey",
    "remote_addr",
    "secret",
    "session",
    "sessionid",
    "set_cookie",
    "symfony",
    "token",
    "user_session",
    "webhook",
    "x_api_key",
    "x_csrftoken",
    "x_forwarded_for",
    "x_real_ip",
    "xsrf-token",
}


def scrub_sentry_event(event, hint=None):
    """
    Replace the values of the sensitive keys in the request, extra, user,
    breadcrumbs and local variables of the frames. The event is already
    serialized: a dict deeper than 5 levels is a string, and stays as is.
    """
    if isinstance(event, dict):
        for key, value in event.items():
            if isinstance(key, str) and key.lower() in SENTRY_SCRUBBED_KEYS:
                event[key] = "[Filtered]"
            else:
                scrub_sentry_event(value)
    elif isinstance(event, list):
        for value in event:
            scrub_sentry_event(value)
    return event


if config.SENTRY_ENABLED:
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
        from sentry_sdk.integrations.logging import LoggingIntegration
        from sentry_sdk.integrations.rq import RqIntegration
        from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration
    except ModuleNotFoundError:
        logger.warning("sentry_sdk module not found.")

if config.PROMETHEUS_METRICS_ENABLED:
    try:
        import prometheus_flask_exporter
        import prometheus_flask_exporter.multiprocess
    except ModuleNotFoundError:
        logger.warning("prometheus_flask_exporter not found.")


def init_monitoring(app):
    """
    Configure Sentry and the Prometheus metrics on the given app, each one
    only if the configuration enables it.
    """
    if config.SENTRY_ENABLED:
        sentry_sdk.init(
            dsn=config.SENTRY_DSN,
            integrations=[
                FlaskIntegration(),
                # sentry-sdk 3 does not turn the error logs into events by
                # default any more. Never send logs as Sentry Logs: they
                # skip before_send and carry the job arguments.
                LoggingIntegration(level=None, event_level=logging.ERROR),
                RqIntegration(),
                SqlalchemyIntegration(),
            ],
            traces_sample_rate=config.SENTRY_SR,
            attach_stacktrace=False,
            # Keep what sentry-sdk 2 collected without send_default_pii:
            # version 3 collects the user, the SQL parameters, the job
            # arguments and the outgoing HTTP bodies by default.
            data_collection={
                "user_info": False,
                "cookies": {"mode": "off"},
                "database_query_data": False,
                "queues": False,
                "http_bodies": ["incoming_request"],
                # The client IP, in the events and in the spans.
                "http_headers": {
                    "request": {
                        "mode": "denylist",
                        "terms": ["x-forwarded-for", "x-real-ip"],
                    }
                },
            },
            before_send=scrub_sentry_event,
            ignore_errors=[
                NoAuthorizationError,
                NotFound,
                Forbidden,
                ExpiredSignatureError,
                FileNotFound,
                ModelWithRelationsDeletionException,
                TwoFactorAuthenticationRequiredException,
                UnknownLocaleError,
                WrongIdFormatException,
                WrongParameterException,
                WrongTaskTypeForEntityException,
            ],
        )

        if config.SENTRY_DEBUG_URL:

            @app.route(config.SENTRY_DEBUG_URL)
            def trigger_error():
                return 1 / 0

    if config.PROMETHEUS_METRICS_ENABLED:
        prometheus_kwargs = {
            "app": app,
            "defaults_prefix": "zou",
            "group_by": "url_rule",
        }
        try:
            metrics = prometheus_flask_exporter.multiprocess.GunicornPrometheusMetrics(
                **prometheus_kwargs
            )
        except ValueError:
            prometheus_kwargs["metrics_decorator"] = permissions.require_admin
            metrics = prometheus_flask_exporter.PrometheusMetrics(
                **prometheus_kwargs
            )
        metrics.info("zou_info", "Application info", version=zou_version)
        _register_inflight_gauge(app)


def _register_inflight_gauge(app):
    """
    Expose a gauge of the HTTP requests in progress for each URL rule.

    The ``zou_top`` dashboard uses it to show the endpoints that Zou serves
    at the moment. It uses ``multiprocess_mode='livesum'``, so that the
    values of concurrent gunicorn workers add up correctly.
    """
    from flask import request
    from prometheus_client import Gauge

    try:
        inflight = Gauge(
            "zou_http_request_inflight",
            "In-progress HTTP requests per URL rule",
            ["method", "path"],
            multiprocess_mode="livesum",
        )
    except ValueError:
        # If the gauge is already registered (e.g. reloader), do not add
        # the hooks again.
        return

    def _rule():
        try:
            if request.url_rule is not None:
                return request.url_rule.rule
        except RuntimeError:
            pass
        return request.path if request else "-"

    @app.before_request
    def _inflight_inc():
        try:
            inflight.labels(method=request.method, path=_rule()).inc()
        except Exception:
            pass

    @app.teardown_request
    def _inflight_dec(_exc):
        try:
            inflight.labels(method=request.method, path=_rule()).dec()
        except Exception:
            pass
