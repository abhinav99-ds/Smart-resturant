"""Nepal time helpers (Nepal is UTC+5:45)."""
from datetime import datetime, timedelta, timezone

NEPAL_TZ = timezone(timedelta(hours=5, minutes=45))


def to_nepal_time(value, fmt="%d %b %Y, %I:%M %p"):
    """Naive datetimes from the database are UTC. Returns '-' for None."""
    if value is None:
        return "-"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(NEPAL_TZ).strftime(fmt)


def nepal_today(now=None):
    """Today's date in Nepal. Used for daily order numbers."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(NEPAL_TZ).date()