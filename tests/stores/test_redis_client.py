import socket
import unittest

import redis

from zou.app.stores import redis_client


class RedisClientTestCase(unittest.TestCase):
    def test_a_silent_redis_does_not_block_and_gets_one_command(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            client = redis.StrictRedis(
                port=server.getsockname()[1],
                **{**redis_client.TIMEOUT_OPTIONS, "socket_timeout": 0.1},
            )
            self.assertRaises(redis.TimeoutError, client.incr, "key")

            server.settimeout(0.1)
            server.accept()
            self.assertRaises(TimeoutError, server.accept)
