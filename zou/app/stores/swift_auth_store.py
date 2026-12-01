"""
Keystone token that all the processes connected to Swift share.

A swiftclient.Connection authenticates against Keystone at its first
use. RQ runs each job in its own fork. Without this module, each job
opens new connections and asks Keystone for a new token: one identity
call for each stored file, and a failed job at each Keystone failure.
This module keeps the storage URL and the token. All the processes use
them again until the TTL expires or Swift refuses the token.

If Redis is unavailable, it is not an error: the connection
authenticates as it does without the cache.
"""

import hashlib
import json
import logging

import redis

from zou.app import config
from zou.app.stores import redis_client

logger = logging.getLogger(__name__)

KEY_PREFIX = "swift:auth:"

# The client connects on the first command, not at import.
swift_auth_store = redis_client.get_client(config.KV_CONFIG_DB_INDEX)


def make_key(authurl, user, os_options):
    """
    Make the cache key of an identity. Two storages with different
    credentials or projects never share a token. The key is a hash, so
    the user name does not show in Redis.
    """
    options = os_options or {}
    identity = json.dumps(
        [
            authurl,
            user,
            options.get("tenant_name"),
            options.get("project_name"),
            options.get("region_name"),
        ]
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"{KEY_PREFIX}{digest}"


def get(key):
    """
    Return the cached ``(storage_url, token)`` pair. If there is no pair
    or Redis cannot be read, return ``(None, None)``.
    """
    try:
        value = swift_auth_store.get(key)
    except redis.RedisError:
        logger.warning("Redis unavailable while reading the Swift token")
        return None, None
    if value is None:
        return None, None
    try:
        data = json.loads(value)
        return data["url"], data["token"]
    except (ValueError, KeyError, TypeError):
        return None, None


def add(key, url, token, ttl):
    """
    Share a new ``(storage_url, token)`` pair for ``ttl`` seconds.
    """
    if not url or not token or ttl <= 0:
        return
    try:
        swift_auth_store.set(
            key, json.dumps({"url": url, "token": token}), ex=ttl
        )
    except redis.RedisError:
        logger.warning("Redis unavailable while sharing the Swift token")
