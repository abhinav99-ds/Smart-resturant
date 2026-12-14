"""The Wi-Fi OR GPS ordering check."""
import math
from dataclasses import dataclass
from typing import Optional

from ..extensions import db
from ..models import AccessLog
from ..utils.geo import haversine_m, valid_coordinates
from ..utils.network import ip_matches

CODE_OK = "ok"
CODE_ORDERING_DISABLED = "ordering_disabled"
CODE_NO_LOCATION = "no_location"
CODE_OUTSIDE_RADIUS = "outside_radius"
CODE_GPS_INACCURATE = "gps_inaccurate"
CODE_BAD_COORDINATES = "bad_coordinates"
CODE_NOT_CONFIGURED = "not_configured"

# Shown to customers. Plain words, and always a way forward.
MESSAGES = {
    CODE_ORDERING_DISABLED:
        "Ordering is switched off right now. Please ask a member of staff.",
    CODE_NO_LOCATION:
        "To place an order, connect to the cafe Wi-Fi or allow location access, "
        "then try again. You can still browse the menu.",
    CODE_OUTSIDE_RADIUS:
        "Your location looks too far from the cafe. Connect to the cafe Wi-Fi or ask "
        "a member of staff for help. You can still browse the menu.",
    CODE_GPS_INACCURATE:
        "Your phone could not find your location accurately enough. Move near a window "
        "or connect to the cafe Wi-Fi, then try again.",
    CODE_BAD_COORDINATES:
        "We could not read your location. Please try again or connect to the cafe Wi-Fi.",
    CODE_NOT_CONFIGURED:
        "Location ordering is not set up for this cafe yet. Please connect to the cafe "
        "Wi-Fi or ask a member of staff.",
}


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    method: Optional[str]            # "wifi", "gps" or "wifi+gps" when allowed
    code: str
    message: str                     # safe to show to the customer
    wifi_passed: bool
    gps_passed: Optional[bool] = None    # None = GPS was not attempted
    distance_m: Optional[float] = None
    accuracy_m: Optional[float] = None


def _accuracy(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def evaluate_access(settings, client_ip, latitude=None, longitude=None, accuracy_m=None):
    """Decide whether a visitor may place orders.

    `client_ip` must be the address the SERVER saw, never one sent by the browser.
    A visitor passes with Wi-Fi OR GPS (or both).
    """
    wifi_passed = ip_matches(client_ip, settings.registered_ips)

    if not settings.ordering_enabled:
        return AccessDecision(False, None, CODE_ORDERING_DISABLED,
                              MESSAGES[CODE_ORDERING_DISABLED], wifi_passed)

    gps_passed = None        # None means "no coordinates were sent"
    distance = None
    accuracy = None
    gps_problem = None

    if latitude is not None or longitude is not None:
        gps_passed = False
        if not valid_coordinates(latitude, longitude):
            gps_problem = CODE_BAD_COORDINATES
        elif settings.latitude is None or settings.longitude is None:
            gps_problem = CODE_NOT_CONFIGURED
        else:
            distance = haversine_m(float(latitude), float(longitude),
                                   settings.latitude, settings.longitude)
            accuracy = _accuracy(accuracy_m)
            if accuracy is None or accuracy > settings.max_gps_accuracy_m:
                gps_problem = CODE_GPS_INACCURATE
            elif distance > settings.gps_radius_m:
                gps_problem = CODE_OUTSIDE_RADIUS
            else:
                gps_passed = True

    if wifi_passed or gps_passed:
        if wifi_passed and gps_passed:
            method = "wifi+gps"
        elif wifi_passed:
            method = "wifi"
        else:
            method = "gps"
        return AccessDecision(True, method, CODE_OK, "Location verified.",
                              wifi_passed, gps_passed, distance, accuracy)

    code = gps_problem or CODE_NO_LOCATION
    return AccessDecision(False, None, code, MESSAGES[code],
                          wifi_passed, gps_passed, distance, accuracy)


def log_access(restaurant_id, table_id, ip_address, decision):
    """Add an access_logs row. The CALLER must commit.

    Only the distance and accuracy are stored, never the customer's exact coordinates.
    """
    db.session.add(AccessLog(
        restaurant_id=restaurant_id,
        table_id=table_id,
        ip_address=((ip_address or "")[:45] or None),
        wifi_passed=decision.wifi_passed,
        gps_passed=decision.gps_passed,
        distance_m=decision.distance_m,
        gps_accuracy_m=decision.accuracy_m,
        result="allowed" if decision.allowed else "blocked",
        reason=decision.method if decision.allowed else decision.code,
    ))