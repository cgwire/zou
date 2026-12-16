"""
Conditional GET support for the JSON endpoints that check permissions.

The copy of the response is in the browser cache of each client. The
ETag must include every input that changes the response: a cheap signal
of data freshness, the identity of the caller and the effective role.
Thus, if the role or the account changes on the same browser, the
revalidation fails. It does not validate a payload made for a different
person. The build_etag function also adds the Zou version to the hash.

The responses have the "private, no-cache" policy: the browser keeps the
copy but revalidates it on each request. Thus, the server always decides
with the current authentication before it serves a response.
"""

import hashlib

from flask import current_app, request

from zou import __version__
from zou.app.utils.flask_utils import dumps_bytes


def build_etag(*parts):
    """
    Hash the given inputs that change the response into an ETag value.
    The hash also includes the Zou version, because a Zou update can
    change the response for the same data.
    """
    raw = "|".join(str(part) for part in (__version__, *parts))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_fresh(etag):
    """
    Tell whether the If-None-Match header of the client has the given
    ETag. The comparison is weak (RFC 9110, section 13.1.2). Thus, the tag
    matches with or without the W/ prefix.
    """
    return request.if_none_match.contains_weak(etag)


def not_modified(etag):
    """
    Build an empty 304 response with the given ETag.
    """
    return mark(current_app.response_class(status=304), etag)


def json_response(body, etag):
    """
    Build a JSON response with the given ETag.
    """
    response = current_app.response_class(
        dumps_bytes(body), mimetype="application/json"
    )
    return mark(response, etag)


def mark(response, etag):
    """
    Add the given ETag and the revalidation cache policy to an existing
    response. The ETag is weak because it comes from the inputs of the
    response, not from its bytes.
    """
    response.set_etag(etag, weak=True)
    response.cache_control.private = True
    response.cache_control.no_cache = True
    return response


def make_private(response):
    """
    Let only the browser keep a file response. A JWT or a share link token
    protects the file: a shared proxy must not store it. send_file sets
    `public, max-age=N` by default, this function makes it `private,
    max-age=N`.
    """
    response.cache_control.public = False
    response.cache_control.private = True
    return response
