"""Tests for distance maths, Wi-Fi matching and the Wi-Fi OR GPS decision."""
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import AccessLog, Restaurant
from app.services.location_service import AccessDecision, evaluate_access, log_access
from app.utils.geo import haversine_m, valid_coordinates
from app.utils.network import ip_kind, ip_matches, parse_ip

CAFE_LAT, CAFE_LNG = 27.7172, 85.3240
CAFE_IP = "203.0.113.10"
OTHER_IP = "198.51.100.7"
METRES_PER_DEGREE = 111_195.0     # one degree of latitude


def north(metres):
    """A latitude this many metres north of the cafe."""
    return CAFE_LAT + metres / METRES_PER_DEGREE


def make_settings(**overrides):
    values = dict(latitude=CAFE_LAT, longitude=CAFE_LNG, gps_radius_m=200,
                  max_gps_accuracy_m=100, registered_ips=[CAFE_IP], ordering_enabled=True)
    values.update(overrides)
    return SimpleNamespace(**values)


# ------------------------------------------------------------------ distance
def test_distance_to_same_point_is_zero():
    assert haversine_m(CAFE_LAT, CAFE_LNG, CAFE_LAT, CAFE_LNG) == 0


def test_one_degree_of_latitude_is_about_111_km():
    assert haversine_m(27.0, 85.0, 28.0, 85.0) == pytest.approx(111_195, abs=50)


def test_distance_is_symmetric():
    a = haversine_m(27.7, 85.3, 27.71, 85.31)
    b = haversine_m(27.71, 85.31, 27.7, 85.3)
    assert a == pytest.approx(b)


def test_valid_coordinates_accepts_real_values():
    assert valid_coordinates(27.7172, 85.3240)
    assert valid_coordinates("27.7172", "85.3240")
    assert valid_coordinates(-90, 180)


@pytest.mark.parametrize("lat,lng", [
    ("abc", 85.3), (91, 85.3), (-91, 85.3), (27.7, 181), (27.7, -181),
    ("nan", 85.3), ("inf", 85.3), (True, 85.3), (None, 85.3), (27.7, None),
])
def test_valid_coordinates_rejects_nonsense(lat, lng):
    assert valid_coordinates(lat, lng) is False


# ----------------------------------------------------------------- Wi-Fi match
def test_ip_exact_match():
    assert ip_matches(CAFE_IP, [CAFE_IP]) is True


def test_ip_ignores_surrounding_spaces():
    assert ip_matches(f"  {CAFE_IP} ", [CAFE_IP]) is True


def test_ip_no_match():
    assert ip_matches(OTHER_IP, [CAFE_IP]) is False


def test_ipv6_matches_on_64_bit_prefix():
    assert ip_matches("2001:db8:1:2::99", ["2001:db8:1:2::1"]) is True


def test_ipv6_other_prefix_does_not_match():
    assert ip_matches("2001:db8:1:3::1", ["2001:db8:1:2::1"]) is False


def test_ipv4_mapped_ipv6_matches_ipv4():
    assert ip_matches(f"::ffff:{CAFE_IP}", [CAFE_IP]) is True


@pytest.mark.parametrize("client", [None, "", "nope"])
def test_garbage_client_ip_never_matches(client):
    assert ip_matches(client, [CAFE_IP]) is False


def test_bad_saved_entries_are_ignored():
    assert ip_matches(CAFE_IP, ["garbage", CAFE_IP]) is True


def test_no_registered_addresses_never_matches():
    assert ip_matches(CAFE_IP, []) is False
    assert ip_matches(CAFE_IP, None) is False


def test_parse_ip_cleans_input():
    assert parse_ip("  203.0.113.10 ") == "203.0.113.10"
    assert parse_ip("2001:DB8::1") == "2001:db8::1"


@pytest.mark.parametrize("text", ["", "hello", "999.1.1.1", "1.2.3"])
def test_parse_ip_rejects_invalid(text):
    with pytest.raises(ValueError):
        parse_ip(text)


@pytest.mark.parametrize("text,kind", [
    ("127.0.0.1", "loopback"), ("192.168.1.4", "private"),
    ("8.8.8.8", "public"), ("not-an-ip", "invalid"),
])
def test_ip_kind(text, kind):
    assert ip_kind(text) == kind


# ------------------------------------------------ the six scenarios and more
def test_wifi_only_is_allowed():
    d = evaluate_access(make_settings(), CAFE_IP)
    assert d.allowed and d.method == "wifi"
    assert d.wifi_passed is True and d.gps_passed is None


def test_gps_inside_radius_on_mobile_data_is_allowed():
    d = evaluate_access(make_settings(), OTHER_IP, north(150), CAFE_LNG, 20)
    assert d.allowed and d.method == "gps"
    assert d.wifi_passed is False and d.gps_passed is True
    assert d.distance_m == pytest.approx(150, abs=2)


def test_gps_outside_radius_is_blocked():
    d = evaluate_access(make_settings(), OTHER_IP, north(300), CAFE_LNG, 20)
    assert not d.allowed
    assert d.code == "outside_radius"
    assert d.gps_passed is False


def test_both_passing_reports_both():
    d = evaluate_access(make_settings(), CAFE_IP, north(50), CAFE_LNG, 20)
    assert d.allowed and d.method == "wifi+gps"


def test_gps_denied_but_on_wifi_is_allowed():
    d = evaluate_access(make_settings(), CAFE_IP)   # no coordinates sent
    assert d.allowed and d.method == "wifi" and d.gps_passed is None


def test_outside_and_not_on_wifi_is_blocked():
    d = evaluate_access(make_settings(), OTHER_IP, north(500), CAFE_LNG, 20)
    assert not d.allowed and d.method is None
    assert "browse the menu" in d.message


def test_wifi_rescues_a_failed_gps_check():
    d = evaluate_access(make_settings(), CAFE_IP, north(900), CAFE_LNG, 20)
    assert d.allowed and d.method == "wifi"
    assert d.gps_passed is False


def test_nothing_sent_and_not_on_wifi_is_blocked():
    d = evaluate_access(make_settings(), OTHER_IP)
    assert not d.allowed and d.code == "no_location"


def test_inaccurate_gps_does_not_count():
    d = evaluate_access(make_settings(), OTHER_IP, CAFE_LAT, CAFE_LNG, 500)
    assert not d.allowed and d.code == "gps_inaccurate"


def test_inaccurate_gps_is_rescued_by_wifi():
    d = evaluate_access(make_settings(), CAFE_IP, CAFE_LAT, CAFE_LNG, 500)
    assert d.allowed and d.method == "wifi" and d.gps_passed is False


def test_missing_accuracy_does_not_count():
    d = evaluate_access(make_settings(), OTHER_IP, CAFE_LAT, CAFE_LNG, None)
    assert not d.allowed and d.code == "gps_inaccurate"


@pytest.mark.parametrize("lat,lng", [
    ("abc", "85.3"), (91, 85.3), (27.7, 181), ("nan", "85.3"),
    ("inf", "85.3"), (True, 85.3), (27.7172, None),
])
def test_bad_coordinates_never_pass(lat, lng):
    d = evaluate_access(make_settings(), OTHER_IP, lat, lng, 20)
    assert not d.allowed and d.code == "bad_coordinates"


def test_gps_blocked_when_cafe_location_not_set():
    s = make_settings(latitude=None, longitude=None)
    d = evaluate_access(s, OTHER_IP, CAFE_LAT, CAFE_LNG, 20)
    assert not d.allowed and d.code == "not_configured"


def test_wifi_still_works_when_cafe_location_not_set():
    s = make_settings(latitude=None, longitude=None)
    assert evaluate_access(s, CAFE_IP).allowed


def test_ordering_switched_off_blocks_even_on_wifi():
    d = evaluate_access(make_settings(ordering_enabled=False), CAFE_IP)
    assert not d.allowed and d.code == "ordering_disabled"


def test_radius_is_configurable():
    point = (north(100), CAFE_LNG, 20)
    assert not evaluate_access(make_settings(gps_radius_m=50), OTHER_IP, *point).allowed
    assert evaluate_access(make_settings(gps_radius_m=300), OTHER_IP, *point).allowed


def test_just_inside_and_just_outside_200_metres():
    assert evaluate_access(make_settings(), OTHER_IP, north(190), CAFE_LNG, 20).allowed
    assert not evaluate_access(make_settings(), OTHER_IP, north(210), CAFE_LNG, 20).allowed


def test_changed_public_ip_blocks_wifi_but_gps_still_works():
    s = make_settings()                       # the cafe's IP has changed to OTHER_IP
    d = evaluate_access(s, OTHER_IP, north(30), CAFE_LNG, 20)
    assert d.allowed and d.method == "gps" and d.wifi_passed is False


def test_log_access_records_the_decision(app):
    cafe = db.session.scalar(db.select(Restaurant))
    decision = evaluate_access(make_settings(), CAFE_IP)
    log_access(cafe.id, None, CAFE_IP, decision)
    blocked = evaluate_access(make_settings(), OTHER_IP)
    log_access(cafe.id, None, OTHER_IP, blocked)
    db.session.commit()

    rows = db.session.scalars(db.select(AccessLog).order_by(AccessLog.id)).all()
    assert [r.result for r in rows] == ["allowed", "blocked"]
    assert rows[0].reason == "wifi" and rows[0].wifi_passed is True and rows[0].gps_passed is None
    assert rows[1].reason == "no_location"
    assert isinstance(decision, AccessDecision)