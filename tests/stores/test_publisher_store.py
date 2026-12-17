import unittest
from unittest import mock

import redis

from zou.app.stores import publisher_store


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
            "task:update", {"task_id": "1"}, namespace="/events"
        )

    def test_an_unreachable_redis_is_logged(self):
        with mock.patch.object(
            publisher_store.redis_client, "get_client"
        ) as get_client, self.assertLogs(
            publisher_store.logger, level="WARNING"
        ):
            get_client.return_value.ping.side_effect = redis.ConnectionError()
            self.assertIsNone(publisher_store.init())
