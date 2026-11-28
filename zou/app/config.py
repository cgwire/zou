import datetime
import os
import sys
import tempfile

from sqlalchemy.engine.url import URL

from zou.app.utils.env import env_to_list, envtobool

PROPAGATE_EXCEPTIONS = True
DEBUG = envtobool("DEBUG", False)
DEBUG_HOST = os.getenv("DEBUG_HOST", "127.0.0.1")
DEBUG_PORT = int(os.getenv("DEBUG_PORT", 5000))

APP_NAME = "Zou"
SECRET_KEY = os.getenv("SECRET_KEY", "mysecretkey")
# The default key is public. JWT signing uses SECRET_KEY by default, so on a
# production deployment without this variable, anyone can forge admin
# tokens. Thus, outside DEBUG, the config refuses to load with the default
# key: the HTTP server, the event stream and the job workers do not start.
#
# The CLI commands and the test runs (pytest) never serve tokens. Thus they
# are exempt and continue to work without the variable. The CLI starts in
# three ways:
#
# - The `zou` console script imports zou.cli, so zou.cli is in sys.modules.
# - `python zou/cli.py` and `python -m zou.cli` run cli.py as __main__, not
#   as zou.cli. Thus the check also compares the file of the __main__
#   module with cli.py.
_main_module = sys.modules.get("__main__")
_started_from_cli = (
    "zou.cli" in sys.modules
    or os.path.basename(getattr(_main_module, "__file__", "") or "")
    == "cli.py"
)
if (
    SECRET_KEY == "mysecretkey"
    and not DEBUG
    and "pytest" not in sys.modules
    and not _started_from_cli
):
    raise RuntimeError(
        "SECRET_KEY is set to the insecure default 'mysecretkey'. Set the "
        "SECRET_KEY environment variable to a strong, unique value before "
        "starting Zou in production."
    )

AUTH_STRATEGY = os.getenv("AUTH_STRATEGY", "auth_local_classic")
BCRYPT_LOG_ROUNDS = int(os.getenv("BCRYPT_LOG_ROUNDS", 12))
# For each IP address and each period of 10 minutes: the failed logins, and
# the requests for a reset link, a code by email or a FIDO challenge. All the
# persons of a studio can have the same address. 0 disables the limit.
AUTH_RATE_LIMIT = int(os.getenv("AUTH_RATE_LIMIT", 100))

KEY_VALUE_STORE = {
    "host": os.getenv("KV_HOST", "localhost"),
    "port": int(os.getenv("KV_PORT", 6379)),
    "password": os.getenv("KV_PASSWORD", None),
}
CACHE_TYPE = os.getenv("CACHE_TYPE", None)
AUTH_TOKEN_BLACKLIST_KV_INDEX = 0
MEMOIZE_DB_INDEX = 1
KV_EVENTS_DB_INDEX = 2
KV_JOB_DB_INDEX = 3
KV_CONFIG_DB_INDEX = 4

JWT_ACCESS_TOKEN_EXPIRES = datetime.timedelta(days=7)
JWT_REFRESH_TOKEN_EXPIRES = datetime.timedelta(days=15)
JWT_TOKEN_LOCATION = ["cookies", "headers"]
JWT_REFRESH_COOKIE_PATH = "/auth/refresh-token"
JWT_COOKIE_CSRF_PROTECT = False
JWT_SESSION_COOKIE = False
JWT_COOKIE_SAMESITE = "Lax"
# A browser sends a Secure cookie over HTTPS only. The code takes https when
# DOMAIN_PROTOCOL is not set, but a studio that uses HTTP without setting it
# could not log in any more. So only an explicit https counts here.
JWT_COOKIE_SECURE = os.getenv("DOMAIN_PROTOCOL") == "https"
SESSION_COOKIE_SECURE = JWT_COOKIE_SECURE
JWT_IDENTITY_CLAIM = "sub"

CORS_ALLOWED_ORIGINS = env_to_list("CORS_ALLOWED_ORIGINS")

CLIENT_CACHE_MAX_AGE = int(os.getenv("CLIENT_CACHE_MAX_AGE", 604800))
# The maximum number of picture and movie downloads that one worker process
# handles at the same time. The other downloads wait for a slot, so a burst
# of thumbnails cannot block the rest of the API. 0 disables the limit. If
# a request waits more than MEDIA_SLOT_WAIT_TIMEOUT seconds (0: no limit),
# Zou answers 503. Keep the limit below the size of the database pool.
MEDIA_MAX_CONCURRENT_REQUESTS = int(
    os.getenv("MEDIA_MAX_CONCURRENT_REQUESTS", 20)
)
MEDIA_SLOT_WAIT_TIMEOUT = int(os.getenv("MEDIA_SLOT_WAIT_TIMEOUT", 30))

DATABASE = {
    "drivername": os.getenv("DB_DRIVER", "postgresql+psycopg"),
    "host": os.getenv("DB_HOST", "localhost"),
    "port": os.getenv("DB_PORT", "5432"),
    "username": os.getenv("DB_USERNAME", "postgres"),
    "password": os.getenv("DB_PASSWORD", "mysecretpassword"),
    "database": os.getenv("DB_DATABASE", "zoudb"),
}
SQLALCHEMY_DATABASE_URI = URL.create(**DATABASE).render_as_string(
    hide_password=False
)
SQLALCHEMY_TRACK_MODIFICATIONS = False
SQLALCHEMY_ENGINE_OPTIONS = {
    "pool_size": int(os.getenv("DB_POOL_SIZE", 30)),
    "max_overflow": int(os.getenv("DB_MAX_OVERFLOW", 60)),
    # Test each connection before use, to prevent the use of stale ones.
    "pool_pre_ping": envtobool("DB_POOL_PRE_PING", True),
    # Recycle each connection after this number of seconds, to prevent
    # long-lived connections.
    "pool_recycle": int(os.getenv("DB_POOL_RECYCLE", 3600)),
    # When a connection returns to the pool, the pool ends its open
    # transaction with this method: "commit" (default) or "rollback".
    "pool_reset_on_return": os.getenv("DB_POOL_RESET_ON_RETURN", "commit"),
    # Keep the bound values out of the error texts, thus out of the logs. A
    # failed insert of a person contains the password hash.
    "hide_parameters": True,
}

INDEXER = {
    "host": os.getenv("INDEXER_HOST", "localhost"),
    "port": int(os.getenv("INDEXER_PORT", 7700)),
    "protocol": os.getenv("INDEXER_PROTOCOL", "http"),
    "key": os.getenv("INDEXER_KEY"),
    "timeout": int(os.getenv("INDEXER_TIMEOUT", 5000)),
}

NB_RECORDS_PER_PAGE = int(os.getenv("NB_RECORDS_PER_PAGE", 100))

PREVIEW_FOLDER = os.getenv(
    "PREVIEW_FOLDER",
    os.getenv("THUMBNAIL_FOLDER", os.path.join(os.getcwd(), "previews")),
)
PREVIEW_SAVE_SOURCE_FILE = envtobool("PREVIEW_SAVE_SOURCE_FILE", False)
# Do not normalize the movies at all: Zou stores the uploaded movie
# unchanged and uses it as the preview.
SKIP_NORMALIZATION_FULL = envtobool("SKIP_NORMALIZATION_FULL", False)
# Skip only the high definition encoding. Zou still makes the low
# definition version, and this version is the only movie that Zou stores.
# The full quality preview route then uses it instead.
SKIP_NORMALIZATION_HIGHDEF = envtobool("SKIP_NORMALIZATION_HIGHDEF", False)
# During a sync from another instance, also copy the source movies. This is
# necessary if the other instance skips the normalization, because its
# preview routes then serve the source movie.
SYNC_SOURCE_MOVIE_FILES = envtobool("SYNC_SOURCE_MOVIE_FILES", False)
# The default values for movie encoding. The bitrates are in Mbit/s, like
# the hd_bitrate_compression and ld_bitrate_compression columns of projects
# and task type links, which override them. The bitrate is also the VBV
# cap, with a buffer of MOVIE_VBV_BUFSIZE_FACTOR times the bitrate. A factor
# of 0 removes the cap and keeps a plain average bitrate target.
MOVIE_HIGHDEF_BITRATE = int(os.getenv("MOVIE_HIGHDEF_BITRATE", 28))
MOVIE_LOWDEF_BITRATE = int(os.getenv("MOVIE_LOWDEF_BITRATE", 6))
MOVIE_ENCODING_PRESET = os.getenv("MOVIE_ENCODING_PRESET", "medium")
MOVIE_VBV_BUFSIZE_FACTOR = int(os.getenv("MOVIE_VBV_BUFSIZE_FACTOR", 2))
MAX_IMAGE_PIXELS = int(os.getenv("MAX_IMAGE_PIXELS", 20000 * 20000))
# The maximum size of a request body (Flask MAX_CONTENT_LENGTH). The
# default is large, so multi-GB movie uploads continue to work, but a body
# without a limit cannot fill the disk. Set it to 0 to disable the limit.
MAX_CONTENT_LENGTH = int(os.getenv("MAX_CONTENT_LENGTH", 10 * 1024**3)) or None
# The maximum size of a body that is not a file upload. The API reads such a
# body in memory, before any login check on some routes. 0 removes the limit.
MAX_JSON_CONTENT_LENGTH = int(
    os.getenv("MAX_JSON_CONTENT_LENGTH", 50 * 1024**2)
)
TMP_DIR = os.getenv("TMP_DIR", os.path.join(tempfile.gettempdir(), "zou"))

EVENT_STREAM_HOST = os.getenv("EVENT_STREAM_HOST", "localhost")
EVENT_STREAM_PORT = int(os.getenv("EVENT_STREAM_PORT", 5001))
EVENT_HANDLERS_FOLDER = os.getenv(
    "EVENT_HANDLERS_FOLDER", os.path.join(os.getcwd(), "event_handlers")
)

MAIL_ENABLED = envtobool("MAIL_ENABLED", True)
MAIL_SERVER = os.getenv("MAIL_SERVER", "localhost")
MAIL_PORT = int(os.getenv("MAIL_PORT", 25))
MAIL_USERNAME = os.getenv("MAIL_USERNAME", "")
MAIL_PASSWORD = os.getenv("MAIL_PASSWORD", "")
MAIL_DEBUG = envtobool("MAIL_DEBUG", False)
MAIL_DEBUG_BODY = envtobool("MAIL_DEBUG_BODY", False)
MAIL_USE_TLS = envtobool("MAIL_USE_TLS", False)
MAIL_USE_SSL = envtobool("MAIL_USE_SSL", False)
MAIL_DEFAULT_SENDER = os.getenv(
    "MAIL_DEFAULT_SENDER", "no-reply@your-studio.com"
)
MAIL_CHECK_DELIVERABILITY = envtobool("MAIL_CHECK_DELIVERABILITY", True)
DOMAIN_NAME = os.getenv("DOMAIN_NAME", "localhost:8080")
DOMAIN_PROTOCOL = os.getenv("DOMAIN_PROTOCOL", "https")

PLUGIN_FOLDER = os.getenv(
    "PLUGIN_FOLDER", os.path.join(os.getcwd(), "plugins")
)

FS_BACKEND = os.getenv("FS_BACKEND", "local")
FS_ROOT = PREVIEW_FOLDER
FS_BUCKET_PREFIX = os.getenv("FS_BUCKET_PREFIX", "")
FS_SWIFT_AUTHURL = os.getenv("FS_SWIFT_AUTHURL")
FS_SWIFT_USER = os.getenv("FS_SWIFT_USER")
FS_SWIFT_TENANT_NAME = os.getenv("FS_SWIFT_TENANT_NAME")
FS_SWIFT_KEY = os.getenv("FS_SWIFT_KEY")
FS_SWIFT_REGION_NAME = os.getenv("FS_SWIFT_REGION_NAME")
FS_SWIFT_CREATE_CONTAINER = envtobool("FS_SWIFT_CREATE_CONTAINER", False)
FS_SWIFT_AUTH_VERSION = os.getenv("FS_SWIFT_AUTH_VERSION", "3")
FS_SWIFT_AES256_ENCRYPTED = envtobool("FS_SWIFT_AES256_ENCRYPTED", False)
FS_SWIFT_AES256_KEY = os.getenv("FS_SWIFT_AES256_KEY")
FS_SWIFT_POOL_SIZE = int(os.getenv("FS_SWIFT_POOL_SIZE", 20))
FS_SWIFT_TIMEOUT = int(os.getenv("FS_SWIFT_TIMEOUT", 60))
FS_SWIFT_RETRIES = int(os.getenv("FS_SWIFT_RETRIES", 5))
# The number of seconds during which the processes share a Keystone token
# through Redis (each RQ job runs in its own fork). If 0, Zou authenticates
# for each new connection. Keep it below the token lifetime that Keystone
# sets.
FS_SWIFT_TOKEN_CACHE_TTL = int(os.getenv("FS_SWIFT_TOKEN_CACHE_TTL", 3600))
# The action to do if the ETag that Swift returns does not match the
# uploaded content: "log", "raise" or "raise_and_delete" (see flask-fs2
# SwiftBackend).
FS_SWIFT_ETAG_MISMATCH_POLICY = os.getenv(
    "FS_SWIFT_ETAG_MISMATCH_POLICY", "log"
)
FS_S3_REGION = os.getenv("FS_S3_REGION")
FS_S3_ENDPOINT = os.getenv("FS_S3_ENDPOINT")
FS_S3_ACCESS_KEY = os.getenv("FS_S3_ACCESS_KEY")
FS_S3_SECRET_KEY = os.getenv("FS_S3_SECRET_KEY")
FS_S3_CREATE_BUCKET = envtobool("FS_S3_CREATE_BUCKET", False)
FS_S3_AES256_ENCRYPTED = envtobool("FS_S3_AES256_ENCRYPTED", False)
FS_S3_AES256_KEY = os.getenv("FS_S3_AES256_KEY")

ENABLE_JOB_QUEUE = envtobool("ENABLE_JOB_QUEUE", False)
ENABLE_JOB_QUEUE_REMOTE = envtobool("ENABLE_JOB_QUEUE_REMOTE", False)
JOB_QUEUE_NOMAD_PLAYLIST_JOB = os.getenv(
    "JOB_QUEUE_NOMAD_PLAYLIST_JOB", "zou-playlist"
)
JOB_QUEUE_NOMAD_NORMALIZE_JOB = os.getenv("JOB_QUEUE_NOMAD_NORMALIZE_JOB", "")
JOB_QUEUE_NOMAD_TILE_JOB = os.getenv("JOB_QUEUE_NOMAD_TILE_JOB", "")
JOB_QUEUE_NOMAD_HOST = os.getenv("JOB_QUEUE_NOMAD_HOST", "zou-nomad-01.zou")
JOB_QUEUE_TIMEOUT = int(os.getenv("JOB_QUEUE_TIMEOUT", 3600))

# The number of seconds during which Zou answers 404 for a preview file
# known as missing, and does not ask the storage again.
PREVIEW_MISSING_FILE_RECHECK_DELAY = int(
    os.getenv("PREVIEW_MISSING_FILE_RECHECK_DELAY", 3600)
)

LDAP_HOST = os.getenv("LDAP_HOST", "127.0.0.1")
LDAP_PORT = int(os.getenv("LDAP_PORT", 389))
LDAP_BASE_DN = os.getenv("LDAP_BASE_DN", "cn=Users,dc=zou,dc=local")
LDAP_GROUP = os.getenv("LDAP_GROUP", "")
LDAP_ADMIN_GROUP = os.getenv("LDAP_ADMIN_GROUP", "")
LDAP_MANAGER_GROUP = os.getenv("LDAP_MANAGER_GROUP", "")
LDAP_SUPERVISOR_GROUP = os.getenv("LDAP_SUPERVISOR_GROUP", "")
LDAP_CLIENT_GROUP = os.getenv("LDAP_CLIENT_GROUP", "")
LDAP_VENDOR_GROUP = os.getenv("LDAP_VENDOR_GROUP", "")
LDAP_NESTED_GROUPS = envtobool("LDAP_NESTED_GROUPS", False)
LDAP_DOMAIN = os.getenv("LDAP_DOMAIN", "zou.local")
LDAP_FALLBACK = envtobool("LDAP_FALLBACK", False)
LDAP_IS_AD = envtobool("LDAP_IS_AD", False)
LDAP_IS_AD_SIMPLE = envtobool("LDAP_IS_AD_SIMPLE", False)
LDAP_SSL = envtobool("LDAP_SSL", False)
LDAP_CONNECT_TIMEOUT = int(os.getenv("LDAP_CONNECT_TIMEOUT", "5"))
LDAP_TIMEOUT = int(os.getenv("LDAP_TIMEOUT", "10"))
LDAP_FOLLOW_REFERRALS = envtobool("LDAP_FOLLOW_REFERRALS", True)
LDAP_ALLOWED_REFERRAL_HOSTS = os.getenv("LDAP_ALLOWED_REFERRAL_HOSTS", "")
LDAP_START_TLS = envtobool("LDAP_START_TLS", False)
LDAP_VERIFY_CERTIFICATES = envtobool("LDAP_VERIFY_CERTIFICATES", False)
LDAP_CA_FILE = os.getenv("LDAP_CA_FILE", "")
LDAP_SEARCH_BIND = envtobool("LDAP_SEARCH_BIND", False)
LDAP_USER_FILTER = os.getenv("LDAP_USER_FILTER", "")
LDAP_LOGIN_ATTRIBUTE = os.getenv("LDAP_LOGIN_ATTRIBUTE", "")
LDAP_FIRST_NAME_ATTRIBUTE = os.getenv("LDAP_FIRST_NAME_ATTRIBUTE", "")
LDAP_LAST_NAME_ATTRIBUTE = os.getenv("LDAP_LAST_NAME_ATTRIBUTE", "")
LDAP_EMAIL_ATTRIBUTE = os.getenv("LDAP_EMAIL_ATTRIBUTE", "")
LDAP_THUMBNAIL_ATTRIBUTE = os.getenv("LDAP_THUMBNAIL_ATTRIBUTE", "")
LDAP_IMPORT_THUMBNAIL = envtobool("LDAP_IMPORT_THUMBNAIL", True)
LDAP_USER = os.getenv("LDAP_USER", "")
LDAP_PASSWORD = os.getenv("LDAP_PASSWORD", "")
LDAP_EXCLUDED_ACCOUNTS = os.getenv("LDAP_EXCLUDED_ACCOUNTS", "")
EMAIL_DOMAIN = os.getenv("EMAIL_DOMAIN", "studio.local")

SAML_ENABLED = envtobool("SAML_ENABLED", False)
SAML_IDP_NAME = os.getenv("SAML_IDP_NAME", "")
SAML_METADATA_URL = os.getenv("SAML_METADATA_URL", "")
SAML_SKIP_2FA = envtobool("SAML_SKIP_2FA", False)
# The assertion attribute that holds the stable user id of the provider.
# SAML has no equivalent of the OIDC sub claim. Thus Zou binds the accounts
# to an identity only if this attribute is set. Without it, Zou matches the
# accounts by email.
SAML_SUBJECT_ATTRIBUTE = os.getenv("SAML_SUBJECT_ATTRIBUTE", "")

OIDC_ENABLED = envtobool("OIDC_ENABLED", False)
OIDC_IDP_NAME = os.getenv("OIDC_IDP_NAME", "")
OIDC_DISCOVERY_URL = os.getenv("OIDC_DISCOVERY_URL", "")
OIDC_CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "")
OIDC_CLIENT_SECRET = os.getenv("OIDC_CLIENT_SECRET", "")
OIDC_SCOPES = os.getenv("OIDC_SCOPES", "openid email profile")
OIDC_EMAIL_CLAIM = os.getenv("OIDC_EMAIL_CLAIM", "email")
OIDC_GIVEN_NAME_CLAIM = os.getenv("OIDC_GIVEN_NAME_CLAIM", "given_name")
OIDC_FAMILY_NAME_CLAIM = os.getenv("OIDC_FAMILY_NAME_CLAIM", "family_name")
OIDC_REQUIRE_EMAIL_VERIFIED = envtobool("OIDC_REQUIRE_EMAIL_VERIFIED", True)
OIDC_SKIP_2FA = envtobool("OIDC_SKIP_2FA", False)

LOG_FILE_NOT_FOUND = envtobool("LOG_FILE_NOT_FOUND", False)
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

SENTRY_ENABLED = envtobool("SENTRY_ENABLED", False)
SENTRY_DSN = os.getenv("SENTRY_DSN", "")
SENTRY_SR = float(os.getenv("SENTRY_SR", 0.1))
SENTRY_DEBUG_URL = os.getenv("SENTRY_DEBUG_URL")

SENTRY_KITSU_ENABLED = envtobool("SENTRY_KITSU_ENABLED", False)
SENTRY_KITSU_DSN = os.getenv("SENTRY_KITSU_DSN", "")
SENTRY_KITSU_SR = float(os.getenv("SENTRY_KITSU_SR", 0.1))

PROMETHEUS_METRICS_ENABLED = envtobool("PROMETHEUS_METRICS_ENABLED", False)

CRISP_TOKEN = os.getenv("CRISP_TOKEN", "")
IS_SELF_HOSTED = envtobool("IS_SELF_HOSTED", True)
# Unlocks edits that are off by default, such as the real dates of tasks in
# Kitsu and in the estimations import.
EXPERT_MODE_ENABLED = envtobool("EXPERT_MODE_ENABLED", False)

DEFAULT_TIMEZONE = os.getenv("DEFAULT_TIMEZONE", "Europe/Paris")
DEFAULT_LOCALE = os.getenv("DEFAULT_LOCALE", "en_US")

USER_LIMIT = int(os.getenv("USER_LIMIT", "100"))
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
MIN_PASSWORD_LENGTH = int(os.getenv("MIN_PASSWORD_LENGTH", 8))
PROTECTED_ACCOUNTS = env_to_list("PROTECTED_ACCOUNTS")
ENFORCE_2FA = envtobool("ENFORCE_2FA", False)
# A comma-separated list of the user emails that are exempt from the
# mandatory 2FA.
TWO_FA_EXEMPT_USERS = env_to_list("2FA_EXEMPT_USERS", separator=",")

TELEMETRY_URL = os.getenv(
    "TELEMETRY_URL",
    f"{'http://localhost:8000' if DEBUG else 'https://account.cg-wire.com'}/api/selfhosted/telemetry/new/",
)

REMOVE_FILES = envtobool("REMOVE_FILES", False)

# Legacy defaults. task_types_service, files_service and the Shotgun
# importer still read them, so they stay for backwards compatibility.
TO_REVIEW_TASK_STATUS = "To review"
DEFAULT_FILE_STATUS = "To review"
DEFAULT_FILE_TREE = os.getenv("DEFAULT_FILE_TREE", "default")
