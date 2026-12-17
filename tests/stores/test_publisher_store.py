import unittest
from unittest import mock

import redis
import socketio

from tests.base import ApiDBTestCase
from zou.app.services import projects_service
from zou.app.stores import publisher_store
from zou.app.utils import fields


class PublisherStoreTestCase(unittest.TestCase):
    def setUp(self):
        for name in ("socketio", "last_attempt"):
            self.addCleanup(
                setattr, publisher_store, name, getattr(publisher_store, name)
            )
        publisher_store.socketio = None
        publisher_store.last_attempt = 0

    def test_a_worker_started_with_redis_down_publishes_once_it_is_back(self):
        with mock.patch.object(
            publisher_store.redis_client, "get_client"
        ), mock.patch.object(publisher_store, "SocketIO") as socketio_class:
            publisher_store.publish("task:update", {"task_id": "1"})
        socketio_class.return_value.emit.assert_called_once_with(
            "task:update", {"task_id": "1"}, namespace="/events", to=None
        )

    def test_an_unreachable_redis_is_logged(self):
        with mock.patch.object(
            publisher_store.redis_client, "get_client"
        ) as get_client, self.assertLogs(
            publisher_store.logger, level="WARNING"
        ):
            get_client.return_value.ping.side_effect = redis.ConnectionError()
            self.assertIsNone(publisher_store.init())


class EventRoomsTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_person()
        self.project_id = str(self.project.id)
        self.person_id = str(self.person.id)

    def test_the_events_of_a_project_go_to_its_team_and_to_the_admins(self):
        room = publisher_store.get_person_room(self.person_id)
        data = {"project_id": self.project_id}
        self.assertEqual(publisher_store.get_event_rooms(data), ["admins"])

        # The sockets that are already open get the events of a new project.
        projects_service.add_team_member(self.project_id, self.person_id)
        self.assertEqual(
            publisher_store.get_event_rooms(data), ["admins", room]
        )
        projects_service.remove_team_member(self.project_id, self.person_id)
        self.assertEqual(publisher_store.get_event_rooms(data), ["admins"])

    def test_a_person_gets_the_events_about_them(self):
        data = {"project_id": self.project_id, "person_id": self.person_id}
        self.assertEqual(
            publisher_store.get_event_rooms(data),
            ["admins", publisher_store.get_person_room(self.person_id)],
        )

    def test_the_events_without_a_project_go_to_everybody(self):
        for data in (
            {},
            {"project_id": None},
            {"project_id": "None"},
            {"project_id": str(fields.gen_uuid())},
        ):
            with self.subTest(data=data):
                self.assertIsNone(publisher_store.get_event_rooms(data))

    def test_an_emitted_event_reaches_only_the_sockets_of_its_rooms(self):
        server = socketio.Server()
        received = {}
        manager = server.manager
        manager.initialize()
        person_room = publisher_store.get_person_room(self.person_id)
        for name, room in (
            ("admin", publisher_store.ADMIN_ROOM),
            ("member", person_room),
            ("other", publisher_store.get_person_room(fields.gen_uuid())),
        ):
            sid = manager.connect(name, "/events")
            manager.enter_room(sid, "/events", room)
            received[name] = False
        projects_service.add_team_member(self.project_id, self.person_id)
        rooms = publisher_store.get_event_rooms(
            {"project_id": self.project_id}
        )
        for _, eio_sid in manager.get_participants("/events", rooms):
            received[eio_sid] = True
        self.assertEqual(
            received, {"admin": True, "member": True, "other": False}
        )
