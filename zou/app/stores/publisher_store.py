import logging
import time

import redis
from flask_socketio import SocketIO

from zou.app import config
from zou.app.stores import redis_client
from zou.app.utils.redis import get_redis_url

logger = logging.getLogger(__name__)

RETRY_DELAY = 30

socketio = None
last_attempt = 0


def publish(event, data):
    """
    Send the event to the ``/events`` namespace through the Redis message
    queue. If ``init`` could not connect to Redis, call it again, at most
    once every RETRY_DELAY seconds. While Redis is down, drop the events.
    """
    if socketio is None and time.monotonic() - last_attempt > RETRY_DELAY:
        init()
    if socketio is not None:
        socketio.emit(event, data, namespace="/events")


def init():
    """
    Connect to the key value store of the events. The main API uses
    Redis pub/sub to push the events to the event stream API.
    Return the Socket.IO client. If Redis is unreachable, log a warning
    and return None: ``publish`` drops the events and tries again later.
    """
    global socketio, last_attempt

    last_attempt = time.monotonic()

    try:
        publisher_store = redis.StrictRedis(
            host=config.KEY_VALUE_STORE["host"],
            port=config.KEY_VALUE_STORE["port"],
            db=config.KV_EVENTS_DB_INDEX,
            password=config.KEY_VALUE_STORE["password"],
            decode_responses=True,
            **redis_client.TIMEOUT_OPTIONS,
        )
        publisher_store.get("test")
        socketio = SocketIO(
            message_queue=get_redis_url(config.KV_EVENTS_DB_INDEX),
            cors_allowed_origins=[],
            cors_credentials=False,
        )
    except (redis.ConnectionError, redis.TimeoutError):
        logger.warning("Redis unreachable: live events are not published.")

    return socketio
