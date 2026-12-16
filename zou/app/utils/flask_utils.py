import ipaddress
import json

# meteorjson is the fork of orjson that Trail of Bits maintains: same API,
# another package name.
import meteorjson as orjson
from flask import Response, abort, request
from flask.json.provider import JSONProvider
from ua_parser import user_agent_parser
from werkzeug.user_agent import UserAgent
from werkzeug.utils import cached_property

orjson_options = orjson.OPT_NON_STR_KEYS


def dumps_bytes(obj):
    """
    Serialize a response payload to JSON bytes.

    orjson refuses integers outside the 64-bit range, but JSONB columns
    can contain them (if a metadata value is a very large number,
    PostgreSQL gives it back as an int with arbitrary precision). For these
    payloads, use the stdlib instead, so that they do not cause a 500.
    """
    try:
        return orjson.dumps(obj, option=orjson_options)
    except TypeError:
        return json.dumps(obj, default=str).encode("utf-8")


class ORJSONProvider(JSONProvider):
    def __init__(self, *args, **kwargs):
        self.options = kwargs
        super().__init__(*args, **kwargs)

    def loads(self, s, **kwargs):
        return orjson.loads(s)

    def dumps(self, obj, **kwargs):
        return dumps_bytes(obj).decode("utf-8")


class ParsedUserAgent(UserAgent):
    @cached_property
    def _details(self):
        return user_agent_parser.Parse(self.string)

    @property
    def platform(self):
        return self._details["os"]["family"]

    @property
    def browser(self):
        return self._details["user_agent"]["family"]

    @property
    def version(self):
        return ".".join(
            part
            for key in ("major", "minor", "patch")
            if (part := self._details["user_agent"][key]) is not None
        )


def is_from_browser(user_agent):
    """
    Tell whether the parsed user agent is one of the listed web browsers.
    """
    return user_agent.browser in [
        "Brave",
        "Chrome",
        "Chrome Mobile",
        "Chrome Mobile iOS",
        "Chromium",
        "Edge",
        "Edge Mobile",
        "Firefox",
        "Firefox Mobile",
        "Firefox iOS",
        "Mobile Safari",
        "Opera",
        "Safari",
        "Samsung Internet",
        "Vivaldi",
    ]


def rows_response(header, rows, stream=False):
    """
    Answer a listing that a header describes. The answer is a single JSON
    object that contains all the rows, or NDJSON: the header on the first
    line, then one row on each line.

    The stream exists so that a full production is never in memory at one
    time. Thus, rows stays a generator until the last moment: only the
    branch without a stream consumes it.
    """
    if not stream:
        return {**header, "rows": list(rows)}

    def generate():
        yield dumps_bytes(header) + b"\n"
        for row in rows:
            yield dumps_bytes(row) + b"\n"

    return Response(generate(), mimetype="application/x-ndjson")


def wrong_auth_handler(identity_user=None):
    """
    Abort with a 401, except on the login and logout routes: there,
    return identity_user.
    """
    if request.path not in ["/auth/login", "/auth/logout"]:
        abort(401)
    else:
        return identity_user


def get_forwarded_ip():
    """
    Return the first address of the X-Forwarded-For header, or None if it
    is not a valid IP address. The caller writes this header: without the
    check, its text goes into the emails of the studio.
    """
    person_IP = request.headers.get("X-Forwarded-For", None)
    if person_IP:
        person_IP = person_IP.split(",")[0].strip()
        try:
            address = ipaddress.ip_address(person_IP)
        except ValueError:
            return None
        # The scope of an IPv6 address (after the %) can be any text.
        if getattr(address, "scope_id", None):
            return None
    return person_IP


def get_client_network():
    """
    Return the address of the client, to count its requests, or None if the
    server does not know it. An IPv6 client owns a full /64 network, so
    return this network.

    The client can write the start of the X-Forwarded-For header and each
    proxy adds an address to its end. So read the header from its end, and
    take the first public address: the ones after it are internal proxies.
    With no public address, the studio is on a private network.
    """
    addresses = []
    header = request.headers.get("X-Forwarded-For") or request.remote_addr
    for value in reversed((header or "").split(",")):
        try:
            address = ipaddress.ip_address(value.strip())
        except ValueError:
            break
        addresses.append(getattr(address, "ipv4_mapped", None) or address)
    public_addresses = [address for address in addresses if address.is_global]
    address = next(iter(public_addresses or addresses), None)
    if address is None or address.is_loopback:
        return None
    if address.version == 6:
        return str(ipaddress.ip_network((int(address), 64), strict=False))
    return str(address)
