import ast
import pathlib
import unittest
from unittest.mock import MagicMock

from werkzeug.exceptions import Forbidden, NotFound

from zou.app.exceptions import WrongIdFormatException

EVENT_STREAM = pathlib.Path(__file__).parents[2] / "zou" / "event_stream.py"

# What a handler must not do before it checked the access to the room.
ROOM_WRITES = {"join_room", "emit", "_emit_people_updated"}


def function_node(function_name):
    """
    Return the module level function of given name of the event stream.
    The suite cannot import that module: on import it patches the process
    for gevent, builds an application of its own, and binds a Redis queue.
    So it is read as source.
    """
    tree = ast.parse(EVENT_STREAM.read_text())
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == function_name:
            return node
    raise AssertionError(f"zou/event_stream.py has no {function_name}")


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


def returns_when_refused(statement, check="_check_room_access"):
    """
    Tell whether given statement is `if not <check>(...):` followed by a
    return.
    """
    return (
        isinstance(statement, ast.If)
        and isinstance(statement.test, ast.UnaryOp)
        and isinstance(statement.test.op, ast.Not)
        and check in called_names(statement.test)
        and any(isinstance(child, ast.Return) for child in statement.body)
    )


class EventStreamRoomAccessTestCase(unittest.TestCase):
    """
    A review room shows the shot and the preview on screen and the
    annotations drawn during the review. Opening or joining one runs the
    room check of the permissions service, which its own tests cover.
    """

    def test_opening_and_joining_a_room_stop_when_refused(self):
        for handler in ("on_open_playlist", "on_join"):
            with self.subTest(handler=handler):
                checked = False
                for statement in function_node(handler).body:
                    if returns_when_refused(statement):
                        checked = True
                        break
                    self.assertFalse(called_names(statement) & ROOM_WRITES)
                self.assertTrue(checked)

    def test_a_socket_outside_the_room_cannot_drive_it(self):
        """
        Only a socket that opened the playlist, thus passed the room check,
        is in the room. Another socket must not change the room state,
        create a room entry, or reach the members of the room.
        """
        self.assertIn(
            "socket_rooms", called_names(function_node("_is_in_room"))
        )
        for handler in EventStreamPreviewAccountTestCase.WRITE_HANDLERS:
            with self.subTest(handler=handler):
                checked = False
                for statement in function_node(handler).body:
                    if returns_when_refused(statement, "_is_in_room"):
                        checked = True
                        break
                    self.assertFalse(called_names(statement) & ROOM_WRITES)
                    self.assertNotIn(
                        "rooms_data",
                        {
                            n.value.id
                            for n in ast.walk(statement)
                            if isinstance(n, ast.Subscript)
                            and isinstance(n.value, ast.Name)
                        },
                    )
                self.assertTrue(checked)

    def test_a_failed_room_check_refuses_the_room(self):
        """
        Any error of the room check (denied, unknown playlist, bad id)
        refuses the room: no error lets the socket in.
        """

        def deny(playlist_id):
            raise Forbidden()

        def crash(playlist_id):
            raise RuntimeError(playlist_id)

        app = MagicMock()
        namespace = {
            "Forbidden": Forbidden,
            "NotFound": NotFound,
            "WrongIdFormatException": WrongIdFormatException,
            "app": app,
            "check_playlist_room_access": deny,
        }
        module = ast.Module(
            body=[function_node("_check_room_access")], type_ignores=[]
        )
        exec(compile(module, str(EVENT_STREAM), "exec"), namespace)
        self.assertFalse(namespace["_check_room_access"]("playlist-id"))
        app.logger.error.assert_not_called()
        # An unexpected error refuses the room too, and reaches the logs.
        namespace["check_playlist_room_access"] = crash
        self.assertFalse(namespace["_check_room_access"]("playlist-id"))
        app.logger.error.assert_called_once()
        namespace["check_playlist_room_access"] = lambda playlist_id: None
        self.assertTrue(namespace["_check_room_access"]("playlist-id"))

    def test_a_tab_leaving_keeps_the_other_tabs_of_the_user(self):
        """
        The rooms are kept by socket: when a user closes one tab, the user
        stays in the rooms that another tab is still in.
        """
        join = function_node("on_join")
        index_calls = [
            n
            for n in ast.walk(join)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "_add_to_room_index"
        ]
        self.assertEqual(len(index_calls), 1)
        self.assertEqual(ast.unparse(index_calls[0].args[0]), "request.sid")
        self.assertIn(
            "request.sid",
            ast.unparse(function_node("disconnected")),
        )
        leave = {
            n.id
            for n in ast.walk(function_node("_leave_room"))
            if isinstance(n, ast.Name)
        }
        self.assertTrue({"socket_users", "joined_rooms"} <= leave)

    def test_opening_a_playlist_stores_no_room_state(self):
        """
        A socket that only opens the playlist page is not in the people of
        the room: the state is stored by a join and removed by the last
        leave. A state stored on open is never removed, one per playlist.
        """
        self.assertNotIn(
            "rooms_data",
            {
                n.value.id
                for n in ast.walk(function_node("on_open_playlist"))
                if isinstance(n, ast.Subscript)
                and isinstance(n.value, ast.Name)
            },
        )

    def test_an_update_stores_the_state_of_a_joined_room_only(self):
        writes = [
            ast.unparse(statement)
            for statement in function_node("on_room_updated").body
            if "rooms_data[" in ast.unparse(statement)
        ]
        self.assertEqual(
            writes,
            ["if room['people']:\n    rooms_data[room_id] = room"],
        )


def returns_for_preview(statement):
    """
    Tell whether given statement is `if _is_preview_user():` followed by a
    return.
    """
    return (
        isinstance(statement, ast.If)
        and isinstance(statement.test, ast.Call)
        and isinstance(statement.test.func, ast.Name)
        and statement.test.func.id == "_is_preview_user"
        and any(isinstance(child, ast.Return) for child in statement.body)
    )


class EventStreamPreviewAccountTestCase(unittest.TestCase):
    """
    The handlers read the identity through a live socket, which this suite
    cannot open (see function_node), so the guards are checked on the source.
    A preview account watches a review: it joins and leaves rooms, it does
    not drive them.
    """

    WRITE_HANDLERS = (
        "on_room_updated",
        "_relay_to_room",
    )
    WATCH_HANDLERS = (
        "connected",
        "disconnected",
        "on_open_playlist",
        "on_close_playlist",
        "on_join",
        "on_leave",
    )

    def test_preview_user_is_read_from_the_token_identity(self):
        node = function_node("_is_preview_user")
        self.assertIn("get_current_user", called_names(node))
        self.assertIn(
            "preview_project_id",
            {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)},
        )

    def test_preview_cannot_annotate_room(self):
        for handler in self.WRITE_HANDLERS:
            with self.subTest(handler=handler):
                node = function_node(handler)
                first = node.body[1 if ast.get_docstring(node) else 0]
                self.assertTrue(returns_for_preview(first))

    def test_preview_can_join_room(self):
        for handler in self.WATCH_HANDLERS:
            with self.subTest(handler=handler):
                self.assertNotIn(
                    "_is_preview_user", called_names(function_node(handler))
                )
