"""
Authentication of the event stream through the socket.io auth payload.

A browser WebSocket cannot send a header. A client without a Kitsu
cookie (a desktop application) cannot connect with only the handshake
request. Thus, the client sends `{"token": "<access token>"}` in the
auth payload of the connection. The checks are the same as the checks of
verify_jwt_in_request: signature, expiry, token type, blocklist and user
lookup (account found, active, 2FA configured if it is mandatory).
"""

from urllib.parse import urlsplit

import jwt
from flask import g
from flask_jwt_extended import decode_token
from flask_jwt_extended.exceptions import (
    NoAuthorizationError,
    RevokedTokenError,
    WrongTokenError,
)
from flask_jwt_extended.internal_utils import (
    verify_token_not_blocklisted,
    verify_token_type,
)
from flask_jwt_extended.view_decorators import _load_user
from werkzeug.exceptions import Unauthorized

from zou.app import config
from zou.app.exceptions import (
    InactiveUserException,
    TwoFactorAuthenticationRequiredException,
)

MISSING_TOKEN_MESSAGE = (
    "Missing access token: send the Kitsu cookie, an Authorization header, "
    'or {"token": "<access token>"} in the socket.io auth payload.'
)


def is_trusted_origin(headers):
    """
    Tell if the page that opens the connection is a page of this instance.
    The browsers send the cookie with the WebSocket handshake of any page of
    the same site, for example a neighbour subdomain, and CORS does not apply
    to a WebSocket. A client that is not a browser sends no origin, or the
    host that it connects to. Compare the host names only: the proxies can
    remove the port and change the scheme.
    """
    origin = headers.get("Origin")
    if not origin or origin in config.CORS_ALLOWED_ORIGINS:
        return True
    hosts = [
        headers.get("Host"),
        headers.get("X-Forwarded-Host"),
        config.DOMAIN_NAME,
    ]
    return urlsplit(origin).hostname in [
        urlsplit(f"//{host}").hostname for host in hosts if host
    ]


def socket_token(auth):
    """
    Return the access token of the given socket.io auth payload, or None
    if the payload has no token.
    """
    token = auth.get("token") if isinstance(auth, dict) else None
    if isinstance(token, str) and token:
        return token
    return None


def load_socket_token(token):
    """
    Check the given access token as verify_jwt_in_request does for a
    request, and make it the JWT of the current event. Then,
    get_jwt_identity() and current_user work in the handler. If the token
    is not valid (or no longer valid), raise an error: see
    auth_error_message for the cases.
    """
    header = jwt.get_unverified_header(token)
    decoded = decode_token(token)
    verify_token_type(decoded, refresh=False)
    verify_token_not_blocklisted(header, decoded)
    # The attributes that verify_jwt_in_request sets (flask-jwt-extended 4).
    g._jwt_extended_jwt_user = _load_user(header, decoded)
    g._jwt_extended_jwt_header = header
    g._jwt_extended_jwt = decoded
    g._jwt_extended_jwt_location = "socket_auth"


def auth_error_message(error):
    """
    Return the message for the client of the given authentication error,
    one message for each cause, without the internals of the token.
    """
    if isinstance(error, NoAuthorizationError):
        return MISSING_TOKEN_MESSAGE
    if isinstance(error, jwt.ExpiredSignatureError):
        return "Access token expired."
    if isinstance(error, RevokedTokenError):
        return "Access token revoked."
    if isinstance(error, WrongTokenError):
        return "A refresh token was given: send the access token."
    if isinstance(error, InactiveUserException):
        return "Inactive account."
    if isinstance(error, TwoFactorAuthenticationRequiredException):
        return "Two-factor authentication setup is required."
    if isinstance(error, Unauthorized):
        return "Unknown account."
    return "Invalid access token."
