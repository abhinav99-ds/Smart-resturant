"""Temporary lockout after repeated wrong PINs.

No new table: failures are rows in access_logs. Counting is per DEVICE (strict)
and per IP address (a much higher limit). The IP limit is high on purpose,
because everyone on the cafe Wi-Fi shares one public IP address.
"""
from datetime import datetime, timedelta, timezone
from math import ceil

from ..extensions import db
from ..models import AccessLog

WINDOW = timedelta(minutes=15)
DEVICE_MAX_FAILS = 5
IP_MAX_FAILS = 15
FAIL_PREFIX = "pin_failed"


def _naive_utc(now=None):
    """The database stores UTC without a timezone, so compare like with like."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is not None:
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    return now


def _unlock_time(conditions, limit, now):
    """None if under the limit, else when the lock lifts (the limit-th newest failure ages out)."""
    times = db.session.scalars(
        db.select(AccessLog.created_at)
        .where(*conditions, AccessLog.created_at > now - WINDOW)
        .order_by(AccessLog.created_at.desc())
        .limit(limit)
    ).all()
    if len(times) < limit:
        return None
    return times[limit - 1] + WINDOW


def lockout_seconds(restaurant_id, ip_address, device_id, now=None):
    """0 if the PIN may be tried, otherwise seconds until it may be tried again."""
    now = _naive_utc(now)
    base = [AccessLog.restaurant_id == restaurant_id]
    unlocks = []
    if device_id:
        unlocks.append(_unlock_time(
            base + [AccessLog.reason == f"{FAIL_PREFIX}:{device_id}"], DEVICE_MAX_FAILS, now))
    if ip_address:
        unlocks.append(_unlock_time(
            base + [AccessLog.ip_address == ip_address[:45],
                    AccessLog.reason.startswith(FAIL_PREFIX, autoescape=True)],
            IP_MAX_FAILS, now))
    unlocks = [u for u in unlocks if u is not None]
    if not unlocks:
        return 0
    return max(0, ceil((max(unlocks) - now).total_seconds()))


def _add_row(restaurant_id, table_id, ip_address, result, reason):
    db.session.add(AccessLog(
        restaurant_id=restaurant_id, table_id=table_id,
        ip_address=((ip_address or "")[:45] or None),
        result=result, reason=reason,
    ))


def record_failure(restaurant_id, table_id, ip_address, device_id):
    """Add a failed-PIN row. The CALLER must commit."""
    _add_row(restaurant_id, table_id, ip_address, "blocked", f"{FAIL_PREFIX}:{device_id}")


def record_success(restaurant_id, table_id, ip_address):
    """Add a PIN-accepted row. The CALLER must commit."""
    _add_row(restaurant_id, table_id, ip_address, "allowed", "pin_ok")