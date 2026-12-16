"""
Realtime event stream (WebSocket) server.

This process sends the Zou events to the connected clients and hosts the
collaborative "preview rooms". SocketIO shares the message delivery
between processes through the Redis message_queue. BUT the state below
(socket_tokens, socket_users, rooms_data, joined_rooms) is in the memory
of this process.

The API publishes its events to the whole /events namespace: each
connected socket gets each event. If Redis is not available, the API
events do not get here, but the preview room events of this process
still get to their room.

Thus, run the event stream as a SINGLE process. It uses gevent (one
process, many greenlets). Do NOT put it behind more than one gunicorn
worker: each worker then keeps a different playback state of the rooms
and a different connection count. To scale horizontally, move this
presence state into Redis (see ARCH-12 / MEM-8).
"""

from gevent import monkey

monkey.patch_all()

import functools

from flask import jsonify, request
from flask_jwt_extended import (
    get_current_user,
    get_jwt_identity,
    verify_jwt_in_request,
)
from flask_socketio import (
    ConnectionRefusedError,
    SocketIO,
    disconnect,
    emit,
    join_room,
    leave_room,
    rooms as socket_rooms,
)

from zou.app import config, create_app
from zou.app.utils.redis import get_redis_url
from zou.app.utils.socket_auth import (
    auth_error_message,
    is_trusted_origin,
    load_socket_token,
    socket_token,
)

app = create_app()

from zou.app.services.permissions_service import check_playlist_room_access

# The access token of the connections that sent it in the socket.io auth
# payload, by socket id. The other connections use the handshake request.
socket_tokens = {}
# The user id of each accepted connection, by socket id: the disconnect
# needs it when the token is not valid any more.
socket_users = {}
rooms_data = {}
# The review rooms each socket joined, by socket id.
joined_rooms = {}

COMPARING_FIELDS = {
    "enable",
    "task_type",
    "revision",
    "mode",
    "comparison_preview_index",
}

redis_url = get_redis_url(config.KV_EVENTS_DB_INDEX)
socketio = SocketIO(
    logger=True, cors_allowed_origins=[], cors_credentials=False
)
socketio.init_app(app, message_queue=redis_url, async_mode="gevent")


def _check_room_access(playlist_id):
    """
    Check that the current user can join the review room of the given
    playlist (see check_playlist_room_access). Returns True if the user
    has access, else False.
    """
    try:
        check_playlist_room_access(playlist_id)
        return True
    except Exception:
        return False


def _is_in_room(room_id):
    """
    Tell if the socket of the current event is in the given room. The
    socket is in the room only if it opened that playlist and passed the
    room access check.
    """
    return room_id in socket_rooms()


def _add_to_room_index(sid, room_id):
    joined_rooms.setdefault(sid, set()).add(room_id)


def _remove_from_room_index(sid, room_id):
    if sid in joined_rooms:
        joined_rooms[sid].discard(room_id)
        if not joined_rooms[sid]:
            del joined_rooms[sid]


def _validate_comparing(data):
    """
    Remove the unknown fields from the comparing dict.
    """
    if not isinstance(data, dict):
        return None
    return {k: v for k, v in data.items() if k in COMPARING_FIELDS}


def _get_empty_room(current_frame=0):
    return {
        "playlist_id": None,
        "user_id": None,
        "local_id": None,
        "people": [],
        "is_playing": False,
        "current_entity_id": None,
        "current_entity_index": None,
        "current_preview_file_id": None,
        "current_preview_file_index": None,
        "current_frame": current_frame,
        "is_repeating": None,
        "is_annotations_displayed": False,
        "is_zoom_enabled": False,
        "is_waveform_displayed": False,
        "is_laser_mode": None,
        "handle_in": None,
        "handle_out": None,
        "speed": None,
        "comparing": {
            "enable": False,
            "task_type": None,
            "revision": None,
            "mode": "sidebyside",
            "comparison_preview_index": 0,
        },
    }


def _get_room_from_data(data):
    room_id = data.get("playlist_id", "0")
    return rooms_data.get(room_id, _get_empty_room()), room_id


def _leave_room(room_id, user_id):
    _remove_from_room_index(request.sid, room_id)
    room = rooms_data.get(room_id, _get_empty_room())
    # Another tab of the user can still be in the room.
    if not any(
        socket_users.get(sid) == user_id and room_id in room_ids
        for sid, room_ids in joined_rooms.items()
    ):
        room["people"] = [p for p in room["people"] if p != user_id]
    if len(room["people"]) > 0:
        rooms_data[room_id] = room
    elif room_id in rooms_data:
        del rooms_data[room_id]
    _emit_people_updated(room_id, room["people"])
    return room


def _emit_people_updated(room_id, people):
    event_data = {
        "people": people,
        "playlist_id": room_id,
        "id": room_id,
    }
    emit("preview-room:room-people-updated", event_data, room=room_id)
    return event_data


def _update_room_playing_status(data, room):
    room["playlist_id"] = data.get("playlist_id", "")
    room["user_id"] = data.get("user_id", None)
    room["local_id"] = data.get("local_id", None)
    room["is_playing"] = data.get("is_playing", False)
    room["is_repeating"] = data.get("is_repeating", None)
    room["is_laser_mode"] = data.get("is_laser_mode", None)
    room["is_annotations_displayed"] = data.get(
        "is_annotations_displayed", False
    )
    room["is_zoom_enabled"] = data.get("is_zoom_enabled", False)
    room["is_waveform_displayed"] = data.get("is_waveform_displayed", False)
    room["current_entity_id"] = data.get("current_entity_id", None)
    room["current_entity_index"] = data.get("current_entity_index", None)
    room["current_preview_file_id"] = data.get("current_preview_file_id", None)
    room["current_preview_file_index"] = data.get(
        "current_preview_file_index", None
    )
    room["handle_in"] = data.get("handle_in", None)
    room["handle_out"] = data.get("handle_out", None)
    if "current_frame" in data:
        room["current_frame"] = data["current_frame"]
    if "comparing" in data:
        comparing = _validate_comparing(data["comparing"])
        if comparing is not None:
            room["comparing"] = comparing
    if "speed" in data and isinstance(data["speed"], (int, float)):
        room["speed"] = data["speed"]
    return room


@app.route("/", methods=["GET"])
def index():
    return jsonify({"name": f"{config.APP_NAME} Event stream"})


@app.route("/stats", methods=["GET"])
def stats():
    return jsonify({"nb_connections": len(socket_users)})


def _authenticate():
    """
    Load the JWT of the connection for the current event: the token of the
    auth payload, or the cookie or the header of the handshake request.
    """
    token = socket_tokens.get(request.sid)
    if token is None:
        verify_jwt_in_request()
    else:
        load_socket_token(token)


def _current_user_id():
    return get_jwt_identity()


def authenticated(handler):
    """
    Run the given handler only for an authenticated connection, as
    @jwt_required() did for the handshake request only. If the token of
    the connection is not valid any more, close the connection. When the
    client connects again, it gets the reason in its connect_error. Ignore
    an event whose data does not name its room.
    """

    @functools.wraps(handler)
    def wrapper(data=None, *args, **kwargs):
        if not isinstance(data, dict) or not isinstance(
            data.get("playlist_id"), str
        ):
            return None
        try:
            _authenticate()
        except Exception as error:
            message = auth_error_message(error)
            app.logger.info(f"Websocket event refused: {message}")
            disconnect()
            return None
        return handler(data, *args, **kwargs)

    return wrapper


@socketio.on("connect", namespace="/events")
def connected(auth):
    """
    Accept the handshake request (cookie or header), else the access token
    of the auth payload. Do not read the cookie if a page of another site
    opens the connection. A refused connection gets the reason in its
    connect_error. To refuse, raise the ConnectionRefusedError of
    flask_socketio. Flask-SocketIO sends any other exception, the builtin
    one too, to on_error and then accepts the connection.
    """
    try:
        trusted = is_trusted_origin(request.headers)
        try:
            verify_jwt_in_request(locations=None if trusted else ["headers"])
        except Exception as request_error:
            token = socket_token(auth)
            if token is None:
                raise request_error
            load_socket_token(token)
            socket_tokens[request.sid] = token
    except Exception as error:
        message = auth_error_message(error)
        app.logger.info(f"New websocket client refused: {message}")
        raise ConnectionRefusedError(message)
    socket_users[request.sid] = _current_user_id()
    app.logger.info("New websocket client connected")


@socketio.on("disconnect", namespace="/events")
def disconnected(_):
    """
    Remove the user from all the review rooms of the user and update the
    connection count. Use the user id that connect kept: the token can be
    not valid any more.
    """
    user_id = socket_users.pop(request.sid, None)
    for room_id in list(joined_rooms.get(request.sid, set())):
        _leave_room(room_id, user_id)
    socket_tokens.pop(request.sid, None)
    app.logger.info("Websocket client disconnected")


@socketio.on_error("/events")
def on_error(error):
    """
    Log the error of a socket handler. The connection count does not
    change: the connection stays open.
    """
    app.logger.error(error)


@socketio.on("preview-room:open-playlist", namespace="/events")
@authenticated
def on_open_playlist(data):
    """
    When a person opens the playlist page and can access the playlist,
    the socket enters the websocket room immediately. Thus the person sees
    live which people are in the review room. To be in sync with the other
    users, the person must still join the review room.
    """
    room, room_id = _get_room_from_data(data)
    if not _check_room_access(room_id):
        return
    join_room(room_id)
    _emit_people_updated(room_id, room["people"])


@socketio.on("preview-room:close-playlist", namespace="/events")
@authenticated
def on_close_playlist(data):
    """
    When a person closes the playlist page, the socket leaves the
    websocket room immediately.
    """
    room_id = data.get("playlist_id", "0")
    leave_room(room_id)


@socketio.on("preview-room:join", namespace="/events")
@authenticated
def on_join(data):
    """
    When a person who can access the playlist joins the review room, add
    the person to the room. Then send the people list and the room state
    to the room. If the room was empty, its state comes from the given data.
    The socket must already be in the websocket room (open-playlist) to get
    these messages.
    """
    user_id = _current_user_id()
    room, room_id = _get_room_from_data(data)
    if not _check_room_access(room_id):
        return
    if len(room["people"]) == 0:
        _update_room_playing_status(data, room)
    if user_id not in room["people"]:
        room["people"].append(user_id)
    room["playlist_id"] = room_id
    rooms_data[room_id] = room
    _add_to_room_index(request.sid, room_id)
    _emit_people_updated(room_id, room["people"])
    emit("preview-room:room-updated", room, room=room_id)


@socketio.on("preview-room:leave", namespace="/events")
@authenticated
def on_leave(data):
    """
    Remove the user from the people list of the review room and send the
    new list to the room. The socket stays in the websocket room.
    """
    user_id = _current_user_id()
    room_id = data.get("playlist_id", "")
    _leave_room(room_id, user_id)


def _is_preview_user():
    """
    Preview accounts only watch a review room, they do not control it. The HTTP
    read-only rule does not apply here: request.method is the handshake GET.
    """
    return get_current_user().preview_project_id is not None


@socketio.on("preview-room:room-updated", namespace="/events")
@authenticated
def on_room_updated(data, only_newcomer=False):
    """
    Store the playing state of the given room and send it to the room.
    Only a socket in the room (see on_open_playlist) can change it. The
    handler refuses the preview accounts.
    """
    if _is_preview_user():
        return
    room, room_id = _get_room_from_data(data)
    if not _is_in_room(room_id):
        return
    rooms_data[room_id] = _update_room_playing_status(data, room)
    event_data = {"only_newcomer": only_newcomer, **rooms_data[room_id]}
    emit("preview-room:room-updated", event_data, room=room_id)


@socketio.on("preview-room:add-annotation", namespace="/events")
@authenticated
def on_add_annotation(data):
    """
    Send the data to the review room. Only a socket in the room (see
    on_open_playlist) can send it. The handler refuses the preview accounts.
    """
    if _is_preview_user():
        return
    room_id = data.get("playlist_id", "")
    if not _is_in_room(room_id):
        return
    emit("preview-room:add-annotation", data, room=room_id)


@socketio.on("preview-room:remove-annotation", namespace="/events")
@authenticated
def on_remove_annotation(data):
    """
    Send the data to the review room. Only a socket in the room (see
    on_open_playlist) can send it. The handler refuses the preview accounts.
    """
    if _is_preview_user():
        return
    room_id = data.get("playlist_id", "")
    if not _is_in_room(room_id):
        return
    emit("preview-room:remove-annotation", data, room=room_id)


@socketio.on("preview-room:update-annotation", namespace="/events")
@authenticated
def on_update_annotation(data):
    """
    Send the data to the review room. Only a socket in the room (see
    on_open_playlist) can send it. The handler refuses the preview accounts.
    """
    if _is_preview_user():
        return
    room_id = data.get("playlist_id", "")
    if not _is_in_room(room_id):
        return
    emit("preview-room:update-annotation", data, room=room_id)


@socketio.on("preview-room:change-version", namespace="/events")
@authenticated
def on_change_version(data):
    """
    Send the data to the review room. Only a socket in the room (see
    on_open_playlist) can send it. The handler refuses the preview accounts.
    """
    if _is_preview_user():
        return
    room_id = data.get("playlist_id", "")
    if not _is_in_room(room_id):
        return
    emit("preview-room:change-version", data, room=room_id)


@socketio.on("preview-room:panzoom-changed", namespace="/events")
@authenticated
def on_panzoom_changed(data):
    """
    Send the data to the review room. Only a socket in the room (see
    on_open_playlist) can send it. The handler refuses the preview accounts.
    """
    if _is_preview_user():
        return
    room_id = data.get("playlist_id", "")
    if not _is_in_room(room_id):
        return
    emit("preview-room:panzoom-changed", data, room=room_id)


@socketio.on("preview-room:comparison-panzoom-changed", namespace="/events")
@authenticated
def on_comparison_panzoom_changed(data):
    """
    Send the data to the review room. Only a socket in the room (see
    on_open_playlist) can send it. The handler refuses the preview accounts.
    """
    if _is_preview_user():
        return
    room_id = data.get("playlist_id", "")
    if not _is_in_room(room_id):
        return
    emit("preview-room:comparison-panzoom-changed", data, room=room_id)


if __name__ == "__main__":
    socketio.run(
        app,
        debug=False,
        host=config.EVENT_STREAM_HOST,
        port=config.EVENT_STREAM_PORT,
    )
