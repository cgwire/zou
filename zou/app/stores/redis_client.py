"""
Make the shared Redis clients. The clients connect lazily.

redis.StrictRedis opens a connection only on the first command. Thus a
new client costs little and does not block, and the process starts even
when Redis is unreachable. In that case, the first command raises the
connection error.

The module memoizes one client per (db index, decode_responses) pair.
Each logical store uses the same client and its connection pool again,
and does not open a new one at each call.
"""

import redis

from zou.app import config

_clients = {}


def get_client(db_index, decode_responses=True):
    """
    Return the memoized Redis client of the given db index. The client
    opens its connection on the first command, not here.
    """
    key = (db_index, decode_responses)
    client = _clients.get(key)
    if client is None:
        client = redis.StrictRedis(
            host=config.KEY_VALUE_STORE["host"],
            port=config.KEY_VALUE_STORE["port"],
            db=db_index,
            password=config.KEY_VALUE_STORE["password"],
            decode_responses=decode_responses,
            # redis 8 times out a read after 5 s by default, then sends
            # the command again: a stalled Redis would run a write twice.
            socket_timeout=None,
        )
        _clients[key] = client
    return client
