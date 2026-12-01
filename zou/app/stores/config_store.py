import logging

import redis

from zou.app import config
from zou.app.stores import redis_client

logger = logging.getLogger(__name__)

USER_LIMIT_KEY = "config:user_limit"
DEFAULT_TIMEZONE_KEY = "config:default_timezone"
DEFAULT_LOCALE_KEY = "config:default_locale"
NOMAD_HOST_KEY = "config:nomad_host"
NOMAD_NORMALIZE_JOB_KEY = "config:nomad_normalize_job"
NOMAD_PLAYLIST_JOB_KEY = "config:nomad_playlist_job"
NOMAD_TILE_JOB_KEY = "config:nomad_tile_job"

# Lazily connected: the pool opens on the first command, not at import.
config_store = redis_client.get_client(config.KV_CONFIG_DB_INDEX)


def _get_redis_raw(key):
    if config_store is not None:
        try:
            return config_store.get(key)
        except redis.ConnectionError:
            logger.warning(f"Redis unavailable while reading {key}")
    return None


def _get(key, fallback):
    if config_store is not None:
        try:
            value = config_store.get(key)
            if value is not None:
                return value
        except redis.ConnectionError:
            logger.warning(f"Redis unavailable while reading {key}")
    return fallback


def _sync(key, env_value):
    if config_store is not None:
        try:
            current = config_store.get(key)
            if current is None or str(current) != str(env_value):
                config_store.set(key, env_value)
        except redis.ConnectionError:
            logger.warning(f"Redis unavailable while syncing {key}")
    return env_value


def get_user_limit():
    return int(_get(USER_LIMIT_KEY, config.USER_LIMIT))


def get_default_timezone():
    return _get(DEFAULT_TIMEZONE_KEY, config.DEFAULT_TIMEZONE)


def get_default_locale():
    return _get(DEFAULT_LOCALE_KEY, config.DEFAULT_LOCALE)


def get_nomad_host():
    return _get(NOMAD_HOST_KEY, config.JOB_QUEUE_NOMAD_HOST)


def get_nomad_normalize_job():
    return _get(NOMAD_NORMALIZE_JOB_KEY, config.JOB_QUEUE_NOMAD_NORMALIZE_JOB)


def get_nomad_playlist_job():
    return _get(NOMAD_PLAYLIST_JOB_KEY, config.JOB_QUEUE_NOMAD_PLAYLIST_JOB)


def get_nomad_tile_job():
    return _get(NOMAD_TILE_JOB_KEY, config.JOB_QUEUE_NOMAD_TILE_JOB)


def get_config_comparison():
    return {
        "user_limit": {
            "env": config.USER_LIMIT,
            "redis": _get_redis_raw(USER_LIMIT_KEY),
        },
        "default_timezone": {
            "env": config.DEFAULT_TIMEZONE,
            "redis": _get_redis_raw(DEFAULT_TIMEZONE_KEY),
        },
        "default_locale": {
            "env": config.DEFAULT_LOCALE,
            "redis": _get_redis_raw(DEFAULT_LOCALE_KEY),
        },
        "nomad_host": {
            "env": config.JOB_QUEUE_NOMAD_HOST,
            "redis": _get_redis_raw(NOMAD_HOST_KEY),
        },
        "nomad_normalize_job": {
            "env": config.JOB_QUEUE_NOMAD_NORMALIZE_JOB,
            "redis": _get_redis_raw(NOMAD_NORMALIZE_JOB_KEY),
        },
        "nomad_playlist_job": {
            "env": config.JOB_QUEUE_NOMAD_PLAYLIST_JOB,
            "redis": _get_redis_raw(NOMAD_PLAYLIST_JOB_KEY),
        },
        "nomad_tile_job": {
            "env": config.JOB_QUEUE_NOMAD_TILE_JOB,
            "redis": _get_redis_raw(NOMAD_TILE_JOB_KEY),
        },
    }


def sync_config():
    """
    Read config values from environment variables and push them to
    Redis if absent or different. Called at app startup and by the
    ``reload-config`` CLI command.
    Returns a dict of the environment values. If Redis is unreachable,
    log a warning and return them anyway.
    """
    return {
        "user_limit": _sync(USER_LIMIT_KEY, config.USER_LIMIT),
        "default_timezone": _sync(
            DEFAULT_TIMEZONE_KEY, config.DEFAULT_TIMEZONE
        ),
        "default_locale": _sync(DEFAULT_LOCALE_KEY, config.DEFAULT_LOCALE),
        "nomad_host": _sync(NOMAD_HOST_KEY, config.JOB_QUEUE_NOMAD_HOST),
        "nomad_normalize_job": _sync(
            NOMAD_NORMALIZE_JOB_KEY,
            config.JOB_QUEUE_NOMAD_NORMALIZE_JOB,
        ),
        "nomad_playlist_job": _sync(
            NOMAD_PLAYLIST_JOB_KEY,
            config.JOB_QUEUE_NOMAD_PLAYLIST_JOB,
        ),
        "nomad_tile_job": _sync(
            NOMAD_TILE_JOB_KEY,
            config.JOB_QUEUE_NOMAD_TILE_JOB,
        ),
    }
