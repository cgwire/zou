"""
Distributed locks in Redis: a thin wrapper around the native Lock of
redis-py.
"""

import logging
from contextlib import contextmanager

import redis

from zou.app import config
from zou.app.stores import redis_client

logger = logging.getLogger(__name__)


def get_redis_client():
    """
    Return the shared Redis client of the memoization database, which
    keeps the locks. The client connects on the first command, and all
    the locks use it. The tests replace this function with a fake store.
    """
    return redis_client.get_client(config.MEMOIZE_DB_INDEX)


@contextmanager
def with_lock(lock_key, timeout=30, wait_timeout=35):
    """
    Context manager: acquire a Redis lock by key, yield, then release it.

    - Yield True if the lock is acquired or if Redis is unavailable. In
      the second case (degraded mode), the operation runs without a
      distributed lock.
    - Yield False only if Redis is reachable but the wait for the lock
      timed out (real contention).

    The lock expires after timeout seconds, even if the body still runs.
    The function ignores the release errors (lock already expired, Redis
    unreachable).
    """
    client = get_redis_client()
    try:
        lock = client.lock(
            lock_key, timeout=timeout, blocking_timeout=wait_timeout
        )
        acquired = lock.acquire()
    except (redis.ConnectionError, redis.TimeoutError):
        # Degraded mode: if Redis is unreachable, run the operation
        # without a distributed lock. Do not fail.
        logger.warning(f"Redis unreachable, running {lock_key} unlocked.")
        yield True
        return
    try:
        yield acquired
    finally:
        if acquired:
            try:
                lock.release()
            except redis.exceptions.LockError:
                logger.warning(
                    f"Lock {lock_key} expired before the end of its work."
                )
            except (redis.ConnectionError, redis.TimeoutError):
                pass


@contextmanager
def with_playlist_lock(playlist_id, timeout=30, wait_timeout=35):
    """
    Context manager: acquire the lock of a playlist, yield, then release
    it.
    See `with_lock` for the True/False contract.
    """
    with with_lock(
        f"playlist_lock:{playlist_id}", timeout, wait_timeout
    ) as acquired:
        yield acquired


@contextmanager
def with_preview_file_lock(preview_file_id, timeout=30, wait_timeout=35):
    """
    Context manager: acquire the lock of a preview file (for example,
    for annotation changes), yield, then release it. See `with_lock` for
    the True/False contract.
    """
    with with_lock(
        f"preview_file_annotations_lock:{preview_file_id}",
        timeout,
        wait_timeout,
    ) as acquired:
        yield acquired
