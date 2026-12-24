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
from redis.backoff import ExponentialWithJitterBackoff
from redis.retry import Retry

from zou.app import config

# If Redis accepts the connection and does not answer, the command fails
# after 5 s. By default, redis 8 then sends the command again: a stalled
# Redis would run a write twice. Thus, retry only when the connection fails.
TIMEOUT_OPTIONS = {
    "socket_timeout": 5,
    "retry": Retry(
        ExponentialWithJitterBackoff(base=0.01, cap=1),
        10,
        supported_errors=(redis.ConnectionError,),
    ),
}

# What a command raises if Redis is down, or if it does not answer.
UNAVAILABLE_ERRORS = (redis.ConnectionError, redis.TimeoutError)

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
            **TIMEOUT_OPTIONS,
        )
        _clients[key] = client
    return client
