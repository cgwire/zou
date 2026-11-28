import json
import logging
import math
import time

from zou.app import config
from zou.app.stores import redis_client

logger = logging.getLogger(__name__)

# The client connects on the first command, not at import.
revoked_tokens_store = redis_client.get_client(
    config.AUTH_TOKEN_BLACKLIST_KV_INDEX
)


def add(key, token, ttl=None):
    """
    Store the given value at the given key. If ttl is set (seconds or
    timedelta), the key expires after ttl.
    """
    return revoked_tokens_store.set(key, token, ex=ttl)


def add_once(key, token, ttl):
    """
    Store the given value at the given key, for ttl seconds, if the key does
    not exist. Return True if this call stored it: if two calls use the same
    key, only one of them returns True.
    """
    return bool(revoked_tokens_store.set(key, token, ex=ttl, nx=True))


def count_hit(key, ttl):
    """
    Add one to the counter stored at the given key, and return its new
    value. The counter starts again ttl seconds after its first hit.
    """
    pipe = revoked_tokens_store.pipeline()
    pipe.set(key, 0, ex=ttl, nx=True)
    pipe.incr(key)
    return pipe.execute()[1]


def get(key):
    """
    Return the value stored at the given key, or None if there is no
    value.
    """
    return revoked_tokens_store.get(key)


def add_to_token_set(key, token, ttl, size):
    """
    Add the given token to the token set stored at the given key. The
    token is valid for ttl seconds. Each token of the set expires on its
    own. The set holds size tokens at most: the tokens that expire first
    make room for the new one.

    The store keeps the set as a JSON string, so the commands that read
    every key of the store as a string still work. One transaction reads
    and writes the set. If another client changes the key between the
    read and the write, Redis refuses the write and the transaction
    starts again.
    """

    def add(pipe):
        now = time.time()
        tokens = _read_token_set(pipe, key, now)
        others = sorted(tokens.items(), key=lambda item: item[1])
        kept = dict(others[max(len(others) - size + 1, 0) :])
        kept[token] = now + ttl
        pipe.multi()
        _write_token_set(pipe, key, kept, now)

    revoked_tokens_store.transaction(add, key)


def get_token_set(key):
    """
    Return the valid tokens of the token set stored at the given key,
    with the number of seconds that each token has left.
    """
    now = time.time()
    tokens = _read_token_set(revoked_tokens_store, key, now)
    return {token: expiry - now for token, expiry in tokens.items()}


def remove_from_token_set(key, token):
    """
    Remove the given token from the token set stored at the given key.
    Return True if the token was valid. If two calls remove the same
    token, only one of them returns True.
    """

    def remove(pipe):
        now = time.time()
        tokens = _read_token_set(pipe, key, now)
        found = tokens.pop(token, None) is not None
        pipe.multi()
        if found:
            _write_token_set(pipe, key, tokens, now)
        return found

    return revoked_tokens_store.transaction(
        remove, key, value_from_callable=True
    )


def _read_token_set(client, key, now):
    value = client.get(key)
    tokens = json.loads(value) if value else {}
    return {token: expiry for token, expiry in tokens.items() if expiry > now}


def _write_token_set(pipe, key, tokens, now):
    if tokens:
        ttl = math.ceil(max(tokens.values()) - now)
        pipe.set(key, json.dumps(tokens), ex=ttl)
    else:
        pipe.delete(key)


def increment(key, ttl):
    """
    Add one to the counter stored at given key and return the new count.
    The counter expires ttl seconds after its last increment. Both commands
    run in one transaction: parallel increments all count.
    """
    pipe = revoked_tokens_store.pipeline()
    pipe.incr(key)
    pipe.expire(key, ttl)
    count, _ = pipe.execute()
    return count


def delete(key):
    """
    Remove the value stored at the given key. Return the number of
    removed keys: 1 or 0.
    """
    return revoked_tokens_store.delete(key)


def keys():
    """
    Return all the keys of the store.
    """
    return [x for x in revoked_tokens_store.keys()]


def clear():
    """
    Remove all the keys of the store: revoked token IDs, password reset
    tokens, email OTP counts and browser login codes.
    """
    for key in keys():
        delete(key)


def is_revoked(jti):
    """
    Return True if the given token ID (jti) is in the blocklist. If Redis
    is unreachable, the Redis error goes to the caller.
    """
    return get(jti) == "true"


def revoke_sessions(person_id, ttl, kept_jtis=()):
    """
    Refuse all the session tokens issued to this person until now, except
    the ones of kept_jtis. ttl is the longest life of a token, as a
    timedelta: after it, no old token is left to refuse.
    """
    value = {"issued_before": int(time.time()), "kept_jtis": list(kept_jtis)}
    add(f"revoked-sessions-{person_id}", json.dumps(value), ttl=ttl)


def is_session_revoked(payload):
    """
    Return True if the session token of the given JWT payload or its
    refresh token is in the blocklist, or if it comes from before the last
    call to revoke_sessions for its person.
    """
    jti = payload["jti"]
    # A logout gets only the last access token of the session. The older
    # ones hold the same refresh token.
    is_token_revoked, is_refresh_revoked, revocation = (
        revoked_tokens_store.mget(
            jti,
            payload.get("refresh_jti") or jti,
            f"revoked-sessions-{payload['sub']}",
        )
    )
    if "true" in (is_token_revoked, is_refresh_revoked):
        return True
    if revocation is None:
        return False
    revocation = json.loads(revocation)
    return (
        payload["iat"] < revocation["issued_before"]
        and payload["jti"] not in revocation["kept_jtis"]
    )
