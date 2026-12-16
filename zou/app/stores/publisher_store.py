import logging
import time

import redis
from flask_socketio import SocketIO

from zou.app import config
from zou.app.exceptions import ProjectNotFoundException
from zou.app.utils.redis import get_redis_url

logger = logging.getLogger(__name__)

RETRY_DELAY = 30

# The admins see all the projects: their sockets are in this room.
ADMIN_ROOM = "admins"

socketio = None
last_attempt = 0


def get_person_room(person_id):
    """
    Return the name of the room that holds all the sockets of a person.
    """
    return f"person:{person_id}"


def get_event_rooms(data):
    """
    Return the rooms that get the event with the given data: the team of its
    project, the person that it is about, and the admins. Return None, thus
    all the sockets, if the event has no project, or if its project does not
    exist: the event that announces its deletion gives only its ID.
    """
    # Import here, not at the top: the services import the events.
    from zou.app.services import projects_service

    project_id = data.get("project_id")
    if project_id in (None, "None"):
        return None
    try:
        # Not the memoized result: an event can come before the caller drops
        # the cached team, and it must not fill the cache with the old one.
        person_ids = set(
            projects_service.get_team_person_ids.uncached(str(project_id))
        )
    except ProjectNotFoundException:
        return None
    if data.get("person_id"):
        person_ids.add(str(data["person_id"]))
    return [ADMIN_ROOM, *map(get_person_room, sorted(person_ids))]


def publish(event, data):
    """
    Send the event to the ``/events`` namespace through the Redis message
    queue, for the sockets that get_event_rooms selects. If ``init`` could
    not connect to Redis, call it again, at most once every RETRY_DELAY
    seconds. While Redis is down, drop the events.
    """
    if socketio is None and time.monotonic() - last_attempt > RETRY_DELAY:
        init()
    if socketio is not None:
        socketio.emit(
            event, data, namespace="/events", to=get_event_rooms(data)
        )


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
            socket_timeout=None,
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
