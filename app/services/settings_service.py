"""Reading and saving the café's location and ordering settings."""
import re

from ..extensions import db
from ..models import RestaurantSettings
from ..utils.network import parse_ip

MAX_IPS = 10


class SettingsError(Exception):
    """A rule was broken. The message is safe to show to the admin."""


def get_settings(restaurant_id):
    settings = db.session.scalar(
        db.select(RestaurantSettings).where(RestaurantSettings.restaurant_id == restaurant_id)
    )
    if settings is None:       # should not happen, but never crash on it
        settings = RestaurantSettings(restaurant_id=restaurant_id)
        db.session.add(settings)
        db.session.flush()
    return settings


def parse_ip_list(text):
    """'1.2.3.4, 5.6.7.8' or one per line -> ['1.2.3.4', '5.6.7.8'] (no duplicates)."""
    cleaned, bad = [], []
    for token in re.split(r"[\s,;]+", text or ""):
        if not token:
            continue
        try:
            ip = parse_ip(token)
        except ValueError:
            bad.append(token[:45])
            continue
        if ip not in cleaned:
            cleaned.append(ip)
    if bad:
        raise SettingsError("These are not valid IP addresses: " + ", ".join(bad[:5]))
    if len(cleaned) > MAX_IPS:
        raise SettingsError(f"You can register at most {MAX_IPS} Wi-Fi addresses.")
    return cleaned


def update_location(settings, *, latitude, longitude, gps_radius_m, max_gps_accuracy_m,
                    ip_text, order_grant_minutes, ordering_enabled,
                    daily_pin_enabled, pin_valid_hours):
    """Apply the new values. Returns what changed (for the audit log)."""
    if (latitude is None) != (longitude is None):
        raise SettingsError("Enter both latitude and longitude, or leave both empty.")

    new_values = {
        "latitude": latitude,
        "longitude": longitude,
        "gps_radius_m": gps_radius_m,
        "max_gps_accuracy_m": max_gps_accuracy_m,
        "registered_ips": parse_ip_list(ip_text),
        "order_grant_minutes": order_grant_minutes,
        "ordering_enabled": bool(ordering_enabled),
        "daily_pin_enabled": bool(daily_pin_enabled),
        "pin_valid_hours": pin_valid_hours,
    }

    changes = {}
    for field, new in new_values.items():
        old = getattr(settings, field)
        if old != new:
            changes[field] = {"old": old, "new": new}
            setattr(settings, field, new)
    return changes


def add_current_ip(settings, ip_text):
    """Add one address to the list. Returns (address, was_added)."""
    ip = parse_ip(ip_text)
    current = list(settings.registered_ips or [])
    if ip in current:
        return ip, False
    if len(current) >= MAX_IPS:
        raise SettingsError(f"You can register at most {MAX_IPS} Wi-Fi addresses.")
    settings.registered_ips = current + [ip]    # new list, so the change is detected
    return ip, True