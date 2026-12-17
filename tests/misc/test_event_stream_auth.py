import ast
import functools
import pathlib
import unittest
from unittest.mock import MagicMock

EVENT_STREAM = pathlib.Path(__file__).parents[2] / "zou" / "event_stream.py"


def module():
    """
    The suite cannot import the event stream (gevent patch, own app, Redis
    queue): it is read as source, as in test_event_stream_rooms.
    """
    return ast.parse(EVENT_STREAM.read_text())


def function_node(name):
    for node in module().body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"zou/event_stream.py has no {name}")


def socket_handlers():
    """
    The handlers of the namespace, except connect: they run after the
    connection, thus they read the identity that the connection kept.
    """
    handlers = {}
    for node in module().body:
        if not isinstance(node, ast.FunctionDef) or node.name == "connected":
            continue
        for decorator in node.decorator_list:
            if (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr == "on"
            ):
                handlers[node.name] = node
    return handlers


def called_names(node):
    names = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            function = child.func
            if isinstance(function, ast.Attribute):
                names.add(function.attr)
            elif isinstance(function, ast.Name):
                names.add(function.id)
    return names


def joined_rooms(node):
    """
    The room expressions that the given handler joins, as source.
    """
    return [
        ast.unparse(child.args[0])
        for child in ast.walk(node)
        if isinstance(child, ast.Call)
        and isinstance(child.func, ast.Name)
        and child.func.id == "join_room"
    ]


def raised_names(node):
    """
    The names raised as such: ConnectionRefusedError for
    `raise ConnectionRefusedError(message)`, but nothing for
    `raise builtins.ConnectionRefusedError(message)`.
    """
    return {
        child.exc.func.id
        for child in ast.walk(node)
        if isinstance(child, ast.Raise)
        and isinstance(child.exc, ast.Call)
        and isinstance(child.exc.func, ast.Name)
    }


def imported_from(name):
    """
    The module given name is imported from, None for a builtin.
    """
    for node in module().body:
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if (alias.asname or alias.name) == name:
                    return node.module
    return None


def decorator_names(node):
    names = set()
    for decorator in node.decorator_list:
        target = (
            decorator.func if isinstance(decorator, ast.Call) else decorator
        )
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, ast.Attribute):
            names.add(target.attr)
    return names


class EventStreamAuthTestCase(unittest.TestCase):
    """
    A client without a cookie or a header (a browser WebSocket, the Kitsu
    File Manager) sends its token in the socket.io auth payload.
    """

    def test_connect_reads_the_auth_payload(self):
        node = function_node("connected")
        self.assertEqual([arg.arg for arg in node.args.args], ["auth"])
        self.assertIn("socket_token", called_names(node))
        self.assertIn("load_socket_token", called_names(node))

    def test_connect_keeps_the_identity_of_the_connection(self):
        node = function_node("connected")
        self.assertIn(
            "socket_tokens",
            {n.id for n in ast.walk(node) if isinstance(n, ast.Name)},
        )

    def test_connect_joins_the_rooms_of_the_project_events(self):
        """
        publisher_store sends the events of a project to these rooms only.
        """
        connected = function_node("connected")
        self.assertEqual(
            joined_rooms(connected),
            ["get_person_room(_current_user_id())", "ADMIN_ROOM"],
        )
        self.assertIn("has_admin_permissions", called_names(connected))

    def test_a_refused_connection_tells_why(self):
        node = function_node("connected")
        self.assertIn("auth_error_message", called_names(node))
        self.assertIn("ConnectionRefusedError", called_names(node))

    def test_a_refused_connection_raises_the_socketio_error(self):
        """
        flask-socketio hands any other exception of the connect handler, the
        builtin ConnectionRefusedError included, to the on_error handler of
        the namespace, and the connection is then accepted.
        """
        node = function_node("connected")
        self.assertIn("ConnectionRefusedError", raised_names(node))
        self.assertIn(
            imported_from("ConnectionRefusedError"),
            ["flask_socketio", "socketio.exceptions"],
        )

    def test_the_handlers_use_the_identity_of_the_connection(self):
        handlers = socket_handlers()
        self.assertIn("on_join", handlers)
        self.assertIn("disconnected", handlers)
        for name, node in handlers.items():
            self.assertNotIn("jwt_required", decorator_names(node), name)
            self.assertNotIn("get_jwt_identity", called_names(node), name)
            self.assertNotIn("verify_jwt_in_request", called_names(node), name)

    def test_the_room_handlers_need_a_connection_identity(self):
        for name, node in socket_handlers().items():
            if name != "disconnected":
                self.assertIn("authenticated", decorator_names(node), name)

    def test_the_room_relays_need_a_connection_identity(self):
        loops = [
            node
            for node in module().body
            if isinstance(node, ast.For)
            and ast.unparse(node.iter) == "ROOM_RELAY_EVENTS"
        ]
        self.assertEqual(len(loops), 1)
        self.assertIn("authenticated", called_names(loops[0]))
        self.assertIn("_relay_to_room", ast.unparse(loops[0]))

    def test_disconnect_uses_the_user_kept_at_connect(self):
        """
        At disconnect, the token can be expired or revoked: authenticating
        again fails and the user stays in the review rooms for good.
        """
        connect = function_node("connected")
        disconnect = function_node("disconnected")
        self.assertIn("_current_user_id", called_names(connect))
        for node in (connect, disconnect):
            self.assertIn(
                "socket_users",
                {n.id for n in ast.walk(node) if isinstance(n, ast.Name)},
            )
        self.assertNotIn("_authenticate", called_names(disconnect))
        self.assertNotIn("_current_user_id", called_names(disconnect))

    def test_the_connection_count_is_the_accepted_connections(self):
        """
        An error in a handler does not end the connection: the count comes
        from the accepted connections, kept from connect to disconnect.
        """
        self.assertIn(
            "socket_users",
            {
                n.id
                for n in ast.walk(function_node("stats"))
                if isinstance(n, ast.Name)
            },
        )
        self.assertLessEqual(
            {
                n.id
                for statement in function_node("on_error").body
                for n in ast.walk(statement)
                if isinstance(n, ast.Name)
            },
            {"app", "error"},
        )

    def test_an_event_with_a_refused_token_never_reaches_its_handler(self):
        """
        A token revoked or expired after the connection closes the socket:
        the room handler must not run for it.
        """

        def refuse():
            raise PermissionError("Token has been revoked")

        namespace = {
            "_authenticate": refuse,
            "app": MagicMock(),
            "auth_error_message": str,
            "disconnect": MagicMock(),
            "functools": functools,
        }
        module = ast.Module(
            body=[function_node("authenticated")], type_ignores=[]
        )
        exec(compile(module, str(EVENT_STREAM), "exec"), namespace)
        calls = []
        handler = namespace["authenticated"](calls.append)
        handler({"playlist_id": "playlist-id"})
        self.assertEqual(calls, [])
        namespace["disconnect"].assert_called_once()
