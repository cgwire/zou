"""
This module is a wrapper for flask_caching. It configures it and renames
the memoize function. The aim of this cache is to decrease the number of
requests to the target database.

SimpleCache (in memory) and Redis both pickle the values, so each hit
is a new copy and callers cannot corrupt the cached objects.

Callers that hold SQLAlchemy ORM instances must session.merge() them. This
makes a copy that the session owns and does not change the cached object.
"""

import logging
import uuid
from functools import wraps

import redis
from flask_caching import Cache

from zou.app import config
from zou.app.stores import redis_client

logger = logging.getLogger(__name__)

cache = None


class PermanentVersionCache(Cache):
    """
    A cache whose version keys never expire. The key of each memoized result
    contains the version of its function. flask-caching gives to this version
    the TTL of the function: when it expired, all the results of the function
    were lost at the same time, also the ones stored a second before.
    """

    def _memoize_version(self, f, *args, **kwargs):
        kwargs["timeout"] = 0
        return super()._memoize_version(f, *args, **kwargs)


if config.CACHE_TYPE is not None:
    cache = PermanentVersionCache(config={"CACHE_TYPE": config.CACHE_TYPE})
else:
    try:
        redis_cache = redis.StrictRedis(
            host=config.KEY_VALUE_STORE["host"],
            port=config.KEY_VALUE_STORE["port"],
            db=config.MEMOIZE_DB_INDEX,
            password=config.KEY_VALUE_STORE["password"],
            decode_responses=True,
            **redis_client.TIMEOUT_OPTIONS,
        )
        redis_cache.get("test")
        cache = PermanentVersionCache(
            config={
                "CACHE_TYPE": "redis",
                "CACHE_REDIS_HOST": config.KEY_VALUE_STORE["host"],
                "CACHE_REDIS_PORT": config.KEY_VALUE_STORE["port"],
                "CACHE_REDIS_DB": config.MEMOIZE_DB_INDEX,
                "CACHE_REDIS_PASSWORD": config.KEY_VALUE_STORE["password"],
                "CACHE_OPTIONS": redis_client.TIMEOUT_OPTIONS,
            }
        )
    except redis.ConnectionError:
        # SimpleCache is per process: with more than one worker, each
        # worker keeps its own copy, and delete_memoized() only invalidates
        # the local copy. Thus, after a mutation by one worker, the other
        # workers serve stale data until their TTL expires.
        logger.warning(
            "Cache Redis is unreachable, falling back to in-memory "
            "SimpleCache. With multiple workers, cache invalidation is "
            "BROKEN across processes: stale data may be served. Fix the "
            "Redis connection or set CACHE_TYPE explicitly."
        )
        cache = PermanentVersionCache(config={"CACHE_TYPE": "simple"})


def _normalize_cache_arguments(args, kwargs):
    """
    Return the arguments, with each uuid.UUID changed into its string.

    flask-caching keys on the repr of the arguments. If a function is
    memoized with an ID from an active record (a UUID) and invalidated
    with the same ID from a dict (a string), the two keys are different.
    Then, the invalidation misses the cached entry.
    """
    args = tuple(str(a) if isinstance(a, uuid.UUID) else a for a in args)
    kwargs = {
        key: str(value) if isinstance(value, uuid.UUID) else value
        for key, value in kwargs.items()
    }
    return args, kwargs


def memoize_function(timeout=120):
    """
    Cache the results of the decorated function for timeout seconds. The
    key is the arguments, with UUIDs as strings.
    """

    def decorator(func):
        cached_func = cache.memoize(timeout)(func)

        @wraps(func)
        def wrapper(*args, **kwargs):
            args, kwargs = _normalize_cache_arguments(args, kwargs)
            return cached_func(*args, **kwargs)

        def make_cache_key(f, *args, **kwargs):
            args, kwargs = _normalize_cache_arguments(args, kwargs)
            return cached_func.make_cache_key(f, *args, **kwargs)

        # Copy the flask-caching attributes, so that delete_memoized works.
        # Use the same normalization as the call, so that both sides get
        # the same key.
        wrapper.make_cache_key = make_cache_key
        wrapper.uncached = cached_func.uncached
        wrapper.cache_timeout = cached_func.cache_timeout
        return wrapper

    return decorator


def memoize_function_single_flight(timeout=120):
    """
    Same as memoize_function, with a Redis lock around the rebuild after a
    cache miss. When a hot entry expires, concurrent requests rebuild it
    one time, not all at the same time (anti-stampede). Use it only for
    functions that never return None: the cache cannot tell a None hit
    from a miss.
    """

    def decorator(func):
        cached_func = memoize_function(timeout)(func)

        @wraps(func)
        def wrapper(*args, **kwargs):
            from zou.app.stores.redis_lock import with_lock

            key = cached_func.make_cache_key(
                cached_func.uncached, *args, **kwargs
            )
            result = cache.get(key)
            if result is not None:
                return result
            with with_lock(f"single-flight-{key}"):
                return cached_func(*args, **kwargs)

        wrapper.make_cache_key = cached_func.make_cache_key
        wrapper.uncached = cached_func.uncached
        wrapper.cache_timeout = cached_func.cache_timeout
        return wrapper

    return decorator


def clear():
    """
    Delete every cached entry.
    """
    cache.clear()
