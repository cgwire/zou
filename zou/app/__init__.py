import os
import traceback

from babel.core import UnknownLocaleError
from flasgger import Swagger
from flask import Flask, current_app, jsonify, request
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from flask_mail import Mail
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from jwt import ExpiredSignatureError
from meilisearch.errors import (
    MeilisearchApiError,
    MeilisearchCommunicationError,
)
from werkzeug.exceptions import HTTPException

from zou.app import config, swagger as swagger_module
from zou.app.exceptions import (
    InactiveUserException,
    MalformedFileTreeException,
    ModelWithRelationsDeletionException,
    PersonNotFoundException,
    PreviewProcessingFailedException,
    TooManyLoginFailedAttempts,
    TwoFactorAuthenticationRequiredException,
    WrongIdFormatException,
    WrongParameterException,
    WrongTaskTypeForEntityException,
)
from zou.app.indexer import indexing
from zou.app.stores import auth_tokens_store, config_store, file_store
from zou.app.swagger import configure_openapi_route
from zou.app.utils import cache, media_slots, monitoring
from zou.app.utils.fido import get_fido_server
from zou.app.utils.flask_utils import (
    ORJSONProvider,
    ParsedUserAgent,
    wrong_auth_handler,
)
from zou.app.utils.oidc import oidc_client_for
from zou.app.utils.saml import saml_client_for

ADMIN_TOKEN_MIN_LENGTH = 32
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")

# The extensions have no app at creation: create_app() attaches them to
# an app. The models use `db.Model`, which does not need an app. Thus the
# import of this module does not need a fully configured app.
db = SQLAlchemy()
migrate = Migrate()
jwt = JWTManager()
mail = Mail()
swagger = None
# This module does NOT create the module-level `app` at import time.
# __getattr__ (at the end of this module) builds it at the first access.
# Thus the import of zou.app or of a submodule has no side effects. The
# entry points (wsgi, debug, event_stream, tests) access `zou.app.app` or
# call create_app() explicitly.


def shutdown_session(exception=None):
    """
    Close the database session when the application context ends:

    1. If the context ends on an exception, roll back the session.
    2. Remove the session, so that its connection returns to the pool.

    Flask-SQLAlchemy does not commit anything here: the services commit
    their own writes.
    """
    try:
        if exception is not None and db.session.is_active:
            db.session.rollback()
    except Exception:
        pass
    finally:
        db.session.remove()


def set_security_headers(response):
    """
    Add the baseline security headers to each response.

    - nosniff prevents MIME sniffing: the browser cannot change the type
      of a response to an executable type. For example, it cannot show
      an uploaded file served as octet-stream as HTML.
    - The frame headers block cross-origin embedding (clickjacking). They
      allow same-origin embedding, because Kitsu and Zou have the same
      origin in the standard deployment.
    """
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault(
        "Content-Security-Policy", "frame-ancestors 'self'"
    )
    response.headers.setdefault(
        "Referrer-Policy", "strict-origin-when-cross-origin"
    )
    return response


def page_not_found(error):
    return jsonify(error=True, message=str(error)), 404


def http_error(error):
    """
    Return the HTTP errors that the resources raise (abort calls) as
    JSON, not as the default werkzeug HTML page. If an error has its own
    response, return this response unchanged.
    """
    if error.response is not None:
        return error.response
    return jsonify(error=True, message=error.description), error.code


def id_parameter_format_error(error):
    return (
        jsonify(
            error=True,
            message="One of the ID sent in parameter is not properly formatted.",
        ),
        400,
    )


def wrong_parameter(error):
    return jsonify(error=True, message=str(error), data=error.dict), 400


def malformed_file_tree(error):
    return jsonify(error=True, message=str(error)), 400


def preview_processing_failed(error):
    return jsonify(error=True, message=str(error), data=error.dict), 500


def expired_token(error):
    return jsonify(error=True, message=str(error)), 401


def try_delete_model_with_relations(error):
    return jsonify(error=True, message=str(error)), 400


def wrong_task_type_for_entity(error):
    return jsonify(error=True, message=str(error)), 400


def wrong_locale_label(error):
    return jsonify(error=True, message=str(error)), 400


def indexer_not_reachable(error):
    current_app.logger.error("Indexer not reachable")
    return jsonify(error=True, message="Indexer not reachable"), 500


def indexer_not_configured(error):
    message = "The search is not available: no indexer is configured."
    return jsonify(error=True, message=message), 400


def indexer_key_error(error):
    if error.code == "invalid_api_key":
        current_app.logger.error("The indexer key is rejected")
        return jsonify(error=True, message="The indexer key is rejected"), 500
    return server_error(error)


def too_many_login_failures(error):
    """
    Answer a lockout as the login route does, for the routes that check a
    second factor again.
    """
    return (
        jsonify(
            error=True,
            too_many_failed_login_attemps=True,
            message="Too many failed login attempts, retry in a few minutes.",
        ),
        400,
    )


def two_factor_auth_required(error):
    return (
        jsonify(
            error=True,
            two_factor_authentication_required=True,
            message="Two-factor authentication setup is required. "
            "Please configure 2FA before accessing the API.",
        ),
        403,
    )


def server_error(error):
    # exc_info gives Sentry the exception type and frames, so it groups
    # the events by cause. The route rule, not the path, keeps the ids
    # out of the message.
    route = request.url_rule.rule if request.url_rule else request.path
    current_app.logger.error(
        f"Unhandled error on {request.method} {route}", exc_info=error
    )
    if config.DEBUG:
        stacktrace = "".join(traceback.format_exception(error))
        return (
            jsonify(error=True, message=str(error), stacktrace=stacktrace),
            500,
        )
    # In production, do not send the exception details to the client: the
    # message can contain internal data (SQL, paths). The log above has
    # all the details.
    return jsonify(error=True, message="Internal server error."), 500


def limit_body_size():
    """
    Apply the limit of the JSON bodies to each request that is not a file
    upload. The limit of the uploads is MAX_CONTENT_LENGTH.
    """
    limit = current_app.config["MAX_JSON_CONTENT_LENGTH"]
    if not limit or request.mimetype == "multipart/form-data":
        return
    upload_limit = current_app.config["MAX_CONTENT_LENGTH"]
    request.max_content_length = min(limit, upload_limit or limit)


def register_error_handlers(app):
    """
    Register the request lifecycle hooks and the JSON error handlers on
    the given app.
    """
    app.teardown_appcontext(shutdown_session)
    app.before_request(limit_body_size)
    app.after_request(set_security_headers)
    app.register_error_handler(404, page_not_found)
    app.register_error_handler(HTTPException, http_error)
    app.register_error_handler(
        WrongIdFormatException, id_parameter_format_error
    )
    app.register_error_handler(WrongParameterException, wrong_parameter)
    app.register_error_handler(MalformedFileTreeException, malformed_file_tree)
    app.register_error_handler(
        PreviewProcessingFailedException, preview_processing_failed
    )
    app.register_error_handler(ExpiredSignatureError, expired_token)
    app.register_error_handler(
        ModelWithRelationsDeletionException, try_delete_model_with_relations
    )
    app.register_error_handler(
        WrongTaskTypeForEntityException, wrong_task_type_for_entity
    )
    app.register_error_handler(UnknownLocaleError, wrong_locale_label)
    app.register_error_handler(
        MeilisearchCommunicationError, indexer_not_reachable
    )
    app.register_error_handler(
        indexing.IndexerNotInitializedError, indexer_not_configured
    )
    app.register_error_handler(MeilisearchApiError, indexer_key_error)
    app.register_error_handler(
        TooManyLoginFailedAttempts, too_many_login_failures
    )
    app.register_error_handler(
        TwoFactorAuthenticationRequiredException, two_factor_auth_required
    )
    app.register_error_handler(Exception, server_error)


def configure_auth():
    """
    Register the JWT callbacks on the `jwt` extension.

    The blocklist check:

    - reads the person tokens in the Redis token store;
    - reads the bot and API tokens through the jti saved on the person;
    - counts a token as revoked if it has no jti or an unknown identity
      type.

    The user lookup rejects:

    - unknown and inactive persons (it revokes the tokens of an inactive
      person);
    - invalid preview sessions;
    - writes from preview accounts;
    - while the 2FA setup is pending, each route outside the auth routes.
    """
    from zou.app.services import persons_service, preview_accounts_service
    from zou.app.services.auth_service import (
        is_two_factor_setup_missing,
        logout,
    )
    from zou.app.utils import permissions

    def check_active_identity(identity, identity_type, jti, refresh_jti=None):
        if not identity.active:
            if identity_type == "person":
                logout(jti=jti, refresh_jti=refresh_jti)
            current_app.logger.warning(
                f"Identity {identity.id} is not active anymore"
            )
            raise InactiveUserException

    @jwt.token_in_blocklist_loader
    def check_if_token_is_revoked(_, payload):
        jti = payload.get("jti")
        if jti is None:
            return True
        identity_type = payload.get("identity_type")
        if identity_type == "person":
            return auth_tokens_store.is_session_revoked(payload)
        elif identity_type in ["bot", "person_api"]:
            return persons_service.is_jti_revoked(jti)
        else:
            return True

    @jwt.user_lookup_loader
    def user_lookup_callback(_, payload):
        identity_type = payload.get("identity_type")
        try:
            identity = persons_service.get_person_raw_cached(payload["sub"])
        except PersonNotFoundException:
            return wrong_auth_handler()
        check_active_identity(
            identity,
            identity_type,
            jti=payload["jti"],
            refresh_jti=payload.get("refresh_jti"),
        )
        monitoring.set_user(identity.id)

        if identity.preview_project_id is not None:
            if not (
                preview_accounts_service.is_available()
                and preview_accounts_service.is_preview_session_valid(
                    identity, payload.get("iat")
                )
            ):
                raise InactiveUserException
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                raise permissions.PermissionDenied

        # The claim tells only the state of the account at the login. An
        # older session, or one from before the policy, does not have it.
        if payload.get("requires_2fa_setup") or (
            identity_type == "person"
            and not payload.get("skip_2fa_setup")
            and is_two_factor_setup_missing(identity, current_app)
        ):
            allowed_paths = {
                "/auth/totp",
                "/auth/email-otp",
                "/auth/fido",
                "/auth/recovery-codes",
                "/auth/login",
                "/auth/logout",
                "/auth/authenticated",
                "/auth/refresh-token",
            }
            if request.path not in allowed_paths:
                raise TwoFactorAuthenticationRequiredException()

        return identity


def load_api(app, with_plugins=True):
    """
    Register the API routes, the event handlers and, if with_plugins is
    True, the plugins on the given app. Then create TMP_DIR and register
    the JWT callbacks.
    """
    from zou.app import api

    api.configure(app, with_plugins=with_plugins)

    # The uploads and the cached previews go there, by default under /tmp,
    # which all the accounts of the host share.
    os.makedirs(app.config["TMP_DIR"], mode=0o700, exist_ok=True)
    configure_auth()


def create_app(config_object=config, with_plugins=True):
    """
    Build a Zou Flask application and connect its parts: monitoring,
    media slots, extensions, JSON provider, CORS, SSO and indexer
    clients, error handlers, auth, storages and API routes.

    Side effects:

    - The SAML client downloads the IdP metadata (network call).
    - The function pushes the config values to Redis.
    - The function creates TMP_DIR.

    The import of this module builds nothing: the entry points call this
    function explicitly. Legacy `from zou.app import app` imports get the
    same instance lazily, through the module __getattr__ below.

    The function sets the module-level `app` early (before it loads the
    API). The reason: blueprints and services that load_api imports still
    do `from zou.app import app` at import time.
    """
    global app, swagger

    # Before Flask creates its logger: with a root handler, Flask adds no
    # handler of its own, so each line shows once.
    monitoring.configure_logging()
    app = Flask(__name__)
    app.json = ORJSONProvider(app)
    app.request_class.user_agent_class = ParsedUserAgent
    app.config.from_object(config_object)

    monitoring.init_monitoring(app)
    media_slots.init_media_slots(
        app,
        app.config.get("MEDIA_MAX_CONCURRENT_REQUESTS", 0),
        app.config.get("MEDIA_SLOT_WAIT_TIMEOUT", 30),
    )

    db.init_app(app)
    migrate.init_app(app, db)
    app.extensions["sqlalchemy"].db = db

    app.secret_key = app.config["SECRET_KEY"]
    jwt.init_app(app)
    cache.cache.init_app(app)
    mail.init_app(app)
    swagger = Swagger(
        app,
        template=swagger_module.swagger_template,
        config=swagger_module.swagger_config,
    )
    configure_openapi_route(app, swagger)

    if config_object.CORS_ALLOWED_ORIGINS:
        CORS(
            app,
            resources={r"/*": {"origins": config_object.CORS_ALLOWED_ORIGINS}},
            supports_credentials=True,
        )

    if config_object.SAML_ENABLED:
        init_saml_client(app, config_object)

    if config_object.OIDC_ENABLED:
        app.extensions["oidc_client"] = oidc_client_for(app)

    app.extensions["fido_server"] = get_fido_server()

    if config_object.INDEXER["key"] is not None:
        app.extensions["indexer_client"] = indexing.init_client()

    register_error_handlers(app)

    file_store.configure_storages(app)
    config_store.sync_config()
    load_api(app, with_plugins=with_plugins)
    warn_about_overridden_settings(app, config_object)
    warn_about_unsafe_settings(app, config_object)

    return app


def init_saml_client(app, config_object):
    """
    Build the SAML client from the IdP metadata. If the IdP does not
    answer, log the error and leave the client unset: the SAML routes
    build it at the next login.
    """
    try:
        app.extensions["saml_client"] = saml_client_for(
            config_object.SAML_METADATA_URL
        )
    except Exception:
        app.logger.exception("The SAML client could not be built")


def warn_about_overridden_settings(app, config_object):
    """
    Log a warning for each setting that the runtime silently overrides.
    Thus a reader does not think that the setting is in effect.
    """
    from zou.app.services import preview_files_service

    try:
        is_remote = preview_files_service.is_remote_normalization_enabled()
    except Exception:
        # The Nomad job name comes from Redis, and Redis can be unavailable
        # at this time. A warning must never cause a failed boot.
        return
    if is_remote and not config_object.PREVIEW_SAVE_SOURCE_FILE:
        app.logger.warning(
            "PREVIEW_SAVE_SOURCE_FILE is off, but the movie normalization "
            "runs on a remote worker which reads the source movie from the "
            "object storage: source movies are uploaded there anyway."
        )


def warn_about_unsafe_settings(app, config_object):
    """
    Log a warning for each setting that opens the instance more than its
    admin probably wants. Do not stop the boot: the existing deployments must
    still start.
    """
    token = config_object.ADMIN_TOKEN
    tmp_dir = config_object.TMP_DIR
    is_remote_database = config_object.DATABASE["host"] not in LOCAL_HOSTS
    for is_unsafe, message in [
        (
            token and len(token) < ADMIN_TOKEN_MIN_LENGTH,
            f"ADMIN_TOKEN is shorter than {ADMIN_TOKEN_MIN_LENGTH} "
            "characters. Its route has no login: use a long random value.",
        ),
        (
            config_object.SECRET_KEY == "mysecretkey"
            and config_object.DEBUG
            and config_object.DEBUG_HOST not in LOCAL_HOSTS,
            "SECRET_KEY has its public default value and DEBUG_HOST is open "
            "to the network: anyone there can log in as an admin.",
        ),
        (
            config_object.AUTH_STRATEGY == "auth_local_no_password",
            "AUTH_STRATEGY is auth_local_no_password: anyone who knows an "
            "email address can log in.",
        ),
        (
            "*" in config_object.CORS_ALLOWED_ORIGINS,
            "CORS_ALLOWED_ORIGINS contains *: any web site can call the API.",
        ),
        (
            config_object.MAIL_DEBUG_BODY,
            "MAIL_DEBUG_BODY is on: the password reset links go to the logs.",
        ),
        (
            config_object.MIN_PASSWORD_LENGTH < 8,
            "MIN_PASSWORD_LENGTH is below 8 characters.",
        ),
        (
            config_object.DATABASE["password"] == "mysecretpassword"
            and is_remote_database,
            "DB_PASSWORD has its public default value.",
        ),
        (
            os.path.exists(tmp_dir)
            and os.getuid() not in (0, os.stat(tmp_dir).st_uid),
            f"TMP_DIR ({tmp_dir}) belongs to another account of the host, "
            "which can read and replace the uploads.",
        ),
    ]:
        if is_unsafe:
            app.logger.warning(message)


def __getattr__(name):
    """
    Build the default application at the first access to `zou.app.app`
    (PEP 562). Thus `from zou.app import app` and the gunicorn
    `zou.app:app` entry point continue to work, and the boot is lazy:
    the import of zou.app or of its submodules does not load the whole
    API. After the build, create_app() sets the module global. Thus this
    hook runs only once per process.
    """
    if name == "app":
        return create_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
