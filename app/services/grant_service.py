"""A signed, time-limited proof that this phone passed the location check.

The proof lives in a cookie the customer cannot edit: it is signed with the
server's SECRET_KEY. The server re-checks it on every request:
  - the signature must be valid and the grant must belong to this restaurant,
  - it must be younger than the cafe's `order_grant_minutes`,
  - ordering must still be switched on,
  - if the daily PIN is enabled, the PIN for the current period must be accepted.

The cookie also remembers a random device id (used for PIN lockout) and which PIN
period was accepted, so a customer is not asked for the PIN again every 30 minutes.
"""
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from flask import current_app, request
from itsdangerous import BadData, URLSafeSerializer

from . import pin_service

COOKIE_NAME = "order_grant"
COOKIE_MAX_AGE = 2 * 24 * 3600     # the cookie lives 2 days; the GRANT itself expires much sooner
VALID_METHODS = ("wifi", "gps", "wifi+gps","open")
CLOCK_SKEW = 60                    # seconds of tolerance for a grant "from the future"
_SALT = "order-grant-v1"

NEEDS_LOCATION = "needs_location"
NEEDS_PIN = "needs_pin"
VERIFIED = "verified"


@dataclass(frozen=True)
class Grant:
    restaurant_id: int
    method: str                    # wifi, gps or wifi+gps
    device_id: str                 # random, identifies this phone's browser
    issued_at: int                 # when the LOCATION check passed (unix seconds)
    pin_period: Optional[int]      # which PIN period was accepted, if any


def _serializer():
    return URLSafeSerializer(current_app.config["SECRET_KEY"], salt=_SALT)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _timestamp(now=None):
    return int((now or datetime.now(timezone.utc)).timestamp())


def now_ts():
    return _timestamp()


def new_device_id():
    return secrets.token_hex(8)


def make_cookie_value(grant):
    return _serializer().dumps({
        "r": grant.restaurant_id, "m": grant.method, "d": grant.device_id,
        "i": grant.issued_at, "p": grant.pin_period,
    })


def read_grant(raw, restaurant_id):
    """Return a Grant, or None if the cookie is missing, forged or for another cafe."""
    if not raw or len(raw) > 600:
        return None
    try:
        data = _serializer().loads(raw)
    except BadData:
        return None
    if not isinstance(data, dict):
        return None

    r, m, d, i, p = (data.get(key) for key in ("r", "m", "d", "i", "p"))
    if not _is_int(r) or r != restaurant_id:
        return None
    if not isinstance(m, str) or m not in VALID_METHODS:
        return None
    if not isinstance(d, str) or not 1 <= len(d) <= 32:
        return None
    if not _is_int(i):
        return None
    if p is not None and not _is_int(p):
        return None
    return Grant(r, m, d, i, p)


def request_grant(restaurant_id):
    """The grant carried by the current request, or None."""
    return read_grant(request.cookies.get(COOKIE_NAME), restaurant_id)


def peek_device_id():
    """The device id inside a correctly signed cookie (any cafe), or None.

    Used ONLY as a rate-limit key, never to allow anything.
    """
    raw = request.cookies.get(COOKIE_NAME)
    if not raw or len(raw) > 600:
        return None
    try:
        data = _serializer().loads(raw)
    except BadData:
        return None
    device = data.get("d") if isinstance(data, dict) else None
    return device if isinstance(device, str) and 1 <= len(device) <= 32 else None


def set_grant_cookie(response, grant):
    response.set_cookie(
        COOKIE_NAME, make_cookie_value(grant),
        max_age=COOKIE_MAX_AGE, httponly=True, samesite="Lax",
        secure=current_app.config.get("SESSION_COOKIE_SECURE", False),
    )


def location_valid(grant, settings, now=None):
    """Did this phone pass the location check recently, with ordering still on?"""
    if grant is None or grant.method == "open" or not settings.ordering_enabled:
        return False
    age = _timestamp(now) - grant.issued_at
    return -CLOCK_SKEW <= age <= int(settings.order_grant_minutes) * 60


def pin_satisfied(grant, settings, now=None):
    if not settings.daily_pin_enabled:
        return True
    return grant is not None and grant.pin_period == pin_service.pin_period(settings, now)


def access_state(grant, settings, now=None):
    """One of NEEDS_LOCATION, NEEDS_PIN or VERIFIED."""
    if not location_valid(grant, settings, now):
        return NEEDS_LOCATION
    if not pin_satisfied(grant, settings, now):
        return NEEDS_PIN
    return VERIFIED