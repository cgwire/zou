import redis
from flask_socketio import SocketIO

from zou.app import config
from zou.app.utils.redis import get_redis_url

socketio = None


def publish(event, data):
    """
    Send the event to the ``/events`` namespace through the Redis message
    queue. Do nothing if ``init`` could not connect to Redis.
    """
    if socketio is not None:
        socketio.emit(event, data, namespace="/events")


def init():
    """
    Initialize key value store that will be used for the event publishing.
    That way the main API takes advantage of Redis pub/sub capabilities to push
    events to the event stream API.
    Return the Socket.IO client. If Redis is unreachable, return None and
    leave the module without a client: ``publish`` then drops every event.
    """
    global socketio

    try:
        publisher_store = redis.StrictRedis(
            host=config.KEY_VALUE_STORE["host"],
            port=config.KEY_VALUE_STORE["port"],
            db=config.KV_EVENTS_DB_INDEX,
            password=config.KEY_VALUE_STORE["password"],
            decode_responses=True,
        )
        publisher_store.get("test")
        socketio = SocketIO(
            message_queue=get_redis_url(config.KV_EVENTS_DB_INDEX),
            cors_allowed_origins=[],
            cors_credentials=False,
        )
    except redis.ConnectionError:
        pass

    return socketio
