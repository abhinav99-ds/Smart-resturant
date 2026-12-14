"""Optional daily PIN: derived from a secret and the date, never stored."""
import hashlib
import hmac
import re
from datetime import datetime, timezone

NEPAL_OFFSET_SECONDS = 5 * 3600 + 45 * 60    # Nepal time is UTC+5:45
_PIN_FORMAT = re.compile(r"[0-9]{6}")


def _hours(settings):
    return max(1, int(settings.pin_valid_hours or 24))


def _period(settings, now):
    """Which PIN window are we in? With 24 hours, windows start at midnight Nepal time."""
    local_seconds = int(now.timestamp()) + NEPAL_OFFSET_SECONDS
    return local_seconds // (_hours(settings) * 3600)


def pin_period(settings, now=None):
    """A number that changes whenever the PIN changes."""
    now = now or datetime.now(timezone.utc)
    return _period(settings, now)


def current_pin(settings, restaurant_id, now=None):
    """The 6-digit PIN for right now."""
    now = now or datetime.now(timezone.utc)
    message = f"{restaurant_id}:{_period(settings, now)}".encode()
    digest = hmac.new(settings.pin_secret.encode(), message, hashlib.sha256).digest()
    number = int.from_bytes(digest[:8], "big") % 1_000_000
    return f"{number:06d}"


def pin_expires_at(settings, now=None):
    """When the current PIN stops working (a UTC datetime)."""
    now = now or datetime.now(timezone.utc)
    end_local = (_period(settings, now) + 1) * _hours(settings) * 3600
    return datetime.fromtimestamp(end_local - NEPAL_OFFSET_SECONDS, tz=timezone.utc)


def verify_pin(settings, restaurant_id, submitted, now=None):
    """Constant-time comparison, so response time leaks nothing about the PIN."""
    submitted = (submitted or "").strip()
    if not _PIN_FORMAT.fullmatch(submitted):
        return False
    return hmac.compare_digest(submitted, current_pin(settings, restaurant_id, now))