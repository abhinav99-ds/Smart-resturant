"""Distance maths for the GPS check."""
import math

EARTH_RADIUS_M = 6_371_000  # mean radius of the Earth in metres


def _number(value):
    """A real finite number, or None. Booleans are not numbers here."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def valid_coordinates(latitude, longitude):
    """True only for real numbers inside the allowed ranges."""
    lat, lng = _number(latitude), _number(longitude)
    if lat is None or lng is None:
        return False
    return -90 <= lat <= 90 and -180 <= lng <= 180


def haversine_m(lat1, lng1, lat2, lng2):
    """Straight-line distance over the Earth's surface, in metres.

    The haversine formula treats the Earth as a sphere. Over 200 metres the
    error is a few centimetres, far smaller than GPS itself.
    """
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))