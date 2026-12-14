"""Tests for the customer access flow: location check, grant cookie, daily PIN."""
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from itsdangerous import URLSafeSerializer

from app.extensions import db
from app.models import AccessLog, Restaurant, RestaurantSettings, RestaurantTable
from app.services import grant_service, pin_guard, pin_service
from app.services.grant_service import Grant

CAFE_LAT, CAFE_LNG = 27.7172, 85.3240
CAFE_IP, OTHER_IP = "203.0.113.10", "198.51.100.7"
METRES_PER_DEGREE = 111_195.0
NOON = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def north(metres):
    return CAFE_LAT + metres / METRES_PER_DEGREE


def setup_cafe(**overrides):
    """Give the test cafe a location, one registered IP and one table."""
    settings = db.session.scalar(db.select(RestaurantSettings))
    settings.latitude, settings.longitude = CAFE_LAT, CAFE_LNG
    settings.registered_ips = [CAFE_IP]
    for key, value in overrides.items():
        setattr(settings, key, value)
    cafe = db.session.scalar(db.select(Restaurant))
    table = RestaurantTable(restaurant_id=cafe.id, table_number="05")
    db.session.add(table)
    db.session.commit()
    return table.qr_token, cafe.id


def post_access(client, token, ip=OTHER_IP, **body):
    return client.post(f"/t/{token}/access", json=body or None,
                       environ_base={"REMOTE_ADDR": ip})


def post_pin(client, token, pin, ip=CAFE_IP):
    return client.post(f"/t/{token}/pin", json={"pin": pin},
                       environ_base={"REMOTE_ADDR": ip})


def page_state(client, token):
    html = client.get(f"/t/{token}", environ_base={"REMOTE_ADDR": OTHER_IP}).data
    return re.search(rb'data-state="(\w+)"', html).group(1).decode()


def todays_pin(restaurant_id):
    settings = db.session.scalar(db.select(RestaurantSettings))
    return pin_service.current_pin(settings, restaurant_id)


def wrong_pin(pin):
    return f"{(int(pin) + 1) % 1_000_000:06d}"


def logs():
    db.session.expire_all()
    return db.session.scalars(db.select(AccessLog).order_by(AccessLog.id)).all()


# ------------------------------------------------------------- the menu page
def test_menu_page_has_access_panel_and_csrf_token(client):
    token, _ = setup_cafe()
    page = client.get(f"/t/{token}")
    assert b'id="access-panel"' in page.data
    assert b'name="csrf-token"' in page.data
    assert b"js/access.js" in page.data


def test_menu_loads_for_everyone_even_when_blocked(client):
    token, _ = setup_cafe()
    assert post_access(client, token).get_json()["ok"] is False
    assert client.get(f"/t/{token}").status_code == 200


def test_fresh_visitor_needs_location(client):
    token, _ = setup_cafe()
    assert page_state(client, token) == "needs_location"


# ------------------------------------------------------ the location scenarios
def test_cafe_wifi_is_verified_without_sharing_location(client):
    token, _ = setup_cafe()
    response = post_access(client, token, ip=CAFE_IP)
    data = response.get_json()
    assert response.status_code == 200
    assert data["ok"] is True and data["state"] == "verified" and data["method"] == "wifi"
    assert client.get_cookie("order_grant") is not None
    assert page_state(client, token) == "verified"


def test_gps_inside_radius_is_verified(client):
    token, _ = setup_cafe()
    data = post_access(client, token, latitude=north(150), longitude=CAFE_LNG,
                       accuracy=20).get_json()
    assert data["ok"] is True and data["method"] == "gps"
    assert page_state(client, token) == "verified"


def test_gps_outside_radius_is_blocked_and_gets_no_cookie(client):
    token, _ = setup_cafe()
    data = post_access(client, token, latitude=north(500), longitude=CAFE_LNG,
                       accuracy=20).get_json()
    assert data["ok"] is False and data["code"] == "outside_radius"
    assert "browse the menu" in data["message"]
    assert client.get_cookie("order_grant") is None


def test_both_wifi_and_gps_reports_both(client):
    token, _ = setup_cafe()
    data = post_access(client, token, ip=CAFE_IP, latitude=north(50),
                       longitude=CAFE_LNG, accuracy=20).get_json()
    assert data["method"] == "wifi+gps"


def test_wifi_rescues_a_failed_gps_check(client):
    token, _ = setup_cafe()
    data = post_access(client, token, ip=CAFE_IP, latitude=north(900),
                       longitude=CAFE_LNG, accuracy=20).get_json()
    assert data["ok"] is True and data["method"] == "wifi"


@pytest.mark.parametrize("body,code", [
    ({"latitude": "abc", "longitude": "1", "accuracy": 20}, "bad_coordinates"),
    ({"latitude": 91, "longitude": 85, "accuracy": 20}, "bad_coordinates"),
    ({"latitude": CAFE_LAT, "longitude": CAFE_LNG, "accuracy": 500}, "gps_inaccurate"),
    ({"latitude": CAFE_LAT, "longitude": CAFE_LNG}, "gps_inaccurate"),
])
def test_bad_or_inaccurate_gps_is_refused(client, body, code):
    token, _ = setup_cafe()
    data = post_access(client, token, **body).get_json()
    assert data["ok"] is False and data["code"] == code


def test_ordering_switched_off_blocks_even_on_wifi(client):
    token, _ = setup_cafe(ordering_enabled=False)
    data = post_access(client, token, ip=CAFE_IP).get_json()
    assert data["ok"] is False and data["code"] == "ordering_disabled"


def test_browser_supplied_ip_is_ignored(client):
    token, _ = setup_cafe()
    response = client.post(
        f"/t/{token}/access",
        json={"ip": CAFE_IP, "remote_addr": CAFE_IP},
        headers={"X-Forwarded-For": CAFE_IP, "X-Real-IP": CAFE_IP},
        environ_base={"REMOTE_ADDR": OTHER_IP},
    )
    assert response.get_json()["ok"] is False


def test_changed_public_ip_still_allows_gps(client):
    token, _ = setup_cafe(registered_ips=["192.0.2.99"])    # the cafe's IP has changed
    data = post_access(client, token, latitude=north(30), longitude=CAFE_LNG,
                       accuracy=20).get_json()
    assert data["ok"] is True and data["method"] == "gps"


def test_switching_ordering_off_cancels_existing_grants(client):
    token, _ = setup_cafe()
    post_access(client, token, ip=CAFE_IP)
    assert page_state(client, token) == "verified"
    settings = db.session.scalar(db.select(RestaurantSettings))
    settings.ordering_enabled = False
    db.session.commit()
    assert page_state(client, token) == "needs_location"


# --------------------------------------------------------------- the cookie
def test_forged_cookie_is_rejected(client):
    token, _ = setup_cafe()
    client.set_cookie("order_grant", "garbage")
    assert page_state(client, token) == "needs_location"


def test_cookie_signed_with_another_key_is_rejected(client):
    token, rid = setup_cafe()
    forged = URLSafeSerializer("some-other-key", salt="order-grant-v1").dumps(
        {"r": rid, "m": "wifi", "d": "abcd", "i": grant_service.now_ts(), "p": None})
    client.set_cookie("order_grant", forged)
    assert page_state(client, token) == "needs_location"


def test_cookie_is_httponly_and_samesite(client):
    token, _ = setup_cafe()
    response = post_access(client, token, ip=CAFE_IP)
    header = next(h for h in response.headers.getlist("Set-Cookie") if h.startswith("order_grant="))
    assert "HttpOnly" in header and "SameSite=Lax" in header


def test_grant_roundtrip(app):
    grant = Grant(1, "gps", "dev12345", 1_800_000_000, 12345)
    value = grant_service.make_cookie_value(grant)
    assert grant_service.read_grant(value, 1) == grant


def test_grant_for_another_restaurant_is_rejected(app):
    value = grant_service.make_cookie_value(Grant(1, "wifi", "dev12345", 1_800_000_000, None))
    assert grant_service.read_grant(value, 2) is None


@pytest.mark.parametrize("payload", [
    {"r": 1, "m": "evil", "d": "abcd", "i": 1, "p": None},
    {"r": 1, "m": "wifi", "d": "x" * 40, "i": 1, "p": None},
    {"r": 1, "m": "wifi", "d": "abcd", "i": "now", "p": None},
    {"r": True, "m": "wifi", "d": "abcd", "i": 1, "p": None},
    {"r": 1, "m": "wifi", "d": "abcd", "i": 1, "p": "x"},
    ["not", "a", "dict"],
])
def test_validly_signed_but_malformed_grants_are_rejected(app, payload):
    value = grant_service._serializer().dumps(payload)
    assert grant_service.read_grant(value, 1) is None


# ------------------------------------------------------- grant rules (no web)
def loc_settings(**overrides):
    values = dict(order_grant_minutes=30, ordering_enabled=True, daily_pin_enabled=False,
                  pin_secret="secret", pin_valid_hours=24)
    values.update(overrides)
    return SimpleNamespace(**values)


def grant_at(moment, pin_period=None):
    return Grant(1, "wifi", "dev12345", int(moment.timestamp()), pin_period)


def test_grant_expires_after_the_configured_minutes():
    s, g = loc_settings(), grant_at(NOON)
    assert grant_service.location_valid(g, s, NOON + timedelta(minutes=29))
    assert not grant_service.location_valid(g, s, NOON + timedelta(minutes=31))


def test_longer_grant_time_is_respected():
    s, g = loc_settings(order_grant_minutes=60), grant_at(NOON)
    assert grant_service.location_valid(g, s, NOON + timedelta(minutes=59))


def test_grant_from_the_future_is_rejected():
    assert not grant_service.location_valid(grant_at(NOON), loc_settings(), NOON - timedelta(minutes=10))


def test_no_grant_is_never_valid():
    assert not grant_service.location_valid(None, loc_settings(), NOON)


def test_pin_satisfied_only_in_the_same_period():
    s = loc_settings(daily_pin_enabled=True)
    period = pin_service.pin_period(s, NOON)
    g = grant_at(NOON, pin_period=period)
    assert grant_service.pin_satisfied(g, s, NOON)
    assert not grant_service.pin_satisfied(g, s, NOON + timedelta(days=1))
    assert not grant_service.pin_satisfied(grant_at(NOON), s, NOON)
    assert grant_service.pin_satisfied(None, loc_settings(), NOON)     # PIN switched off


def test_access_state_combinations():
    s = loc_settings(daily_pin_enabled=True)
    period = pin_service.pin_period(s, NOON)
    assert grant_service.access_state(None, s, NOON) == "needs_location"
    assert grant_service.access_state(grant_at(NOON), s, NOON) == "needs_pin"
    assert grant_service.access_state(grant_at(NOON, period), s, NOON) == "verified"
    expired = NOON + timedelta(minutes=45)
    assert grant_service.access_state(grant_at(NOON, period), s, expired) == "needs_location"


# ------------------------------------------------------------------ the PIN
def test_pin_is_asked_after_location_and_remembered(client):
    token, rid = setup_cafe(daily_pin_enabled=True)
    pin = todays_pin(rid)

    data = post_access(client, token, ip=CAFE_IP).get_json()
    assert data["ok"] is True and data["state"] == "needs_pin"
    assert page_state(client, token) == "needs_pin"

    bad = post_pin(client, token, wrong_pin(pin)).get_json()
    assert bad["ok"] is False and bad["code"] == "pin_wrong"
    assert page_state(client, token) == "needs_pin"

    good = post_pin(client, token, pin).get_json()
    assert good["ok"] is True and good["state"] == "verified"
    assert page_state(client, token) == "verified"

    # Verifying the location again does not ask for the PIN again.
    again = post_access(client, token, ip=CAFE_IP).get_json()
    assert again["state"] == "verified"


def test_pin_cannot_be_tried_before_location(client):
    token, rid = setup_cafe(daily_pin_enabled=True)
    data = post_pin(client, token, todays_pin(rid)).get_json()
    assert data["ok"] is False and data["state"] == "needs_location"


def test_pin_endpoint_is_harmless_when_pin_is_off(client):
    token, _ = setup_cafe()
    post_access(client, token, ip=CAFE_IP)
    assert post_pin(client, token, "123456").get_json()["ok"] is True


def test_pin_attempts_are_logged(client):
    token, rid = setup_cafe(daily_pin_enabled=True)
    pin = todays_pin(rid)
    post_access(client, token, ip=CAFE_IP)
    post_pin(client, token, wrong_pin(pin))
    post_pin(client, token, pin)
    reasons = [row.reason for row in logs()]
    assert reasons[0] == "wifi"
    assert reasons[1].startswith("pin_failed:")
    assert reasons[2] == "pin_ok"


def test_five_wrong_pins_lock_the_device_even_for_the_right_pin(client):
    token, rid = setup_cafe(daily_pin_enabled=True)
    pin = todays_pin(rid)
    post_access(client, token, ip=CAFE_IP)
    for _ in range(5):
        assert post_pin(client, token, wrong_pin(pin)).get_json()["code"] == "pin_wrong"

    locked = post_pin(client, token, pin)
    data = locked.get_json()
    assert locked.status_code == 429
    assert data["ok"] is False and data["code"] == "pin_locked"
    assert "minute" in data["message"]
    assert int(locked.headers["Retry-After"]) > 0

    failures_before = len([r for r in logs() if r.reason.startswith("pin_failed")])
    post_pin(client, token, wrong_pin(pin))
    failures_after = len([r for r in logs() if r.reason.startswith("pin_failed")])
    assert failures_after == failures_before      # attempts during a lock do not extend it


def test_one_locked_device_does_not_lock_another_phone_on_the_same_wifi(app, client):
    token, rid = setup_cafe(daily_pin_enabled=True)
    pin = todays_pin(rid)
    post_access(client, token, ip=CAFE_IP)
    for _ in range(5):
        post_pin(client, token, wrong_pin(pin))
    assert post_pin(client, token, pin).status_code == 429

    other_phone = app.test_client()
    post_access(other_phone, token, ip=CAFE_IP)
    assert post_pin(other_phone, token, pin).get_json()["ok"] is True


# ------------------------------------------------------------ lockout maths
def seed_failures(rid, count, device="devA", ip=CAFE_IP, minutes_ago=1, reason=None):
    for k in range(count):
        stamp = (NOON - timedelta(minutes=minutes_ago, seconds=k)).replace(tzinfo=None)
        db.session.add(AccessLog(
            restaurant_id=rid, ip_address=ip, result="blocked",
            reason=reason or f"pin_failed:{device}", created_at=stamp))
    db.session.commit()


def rid_of_cafe():
    return db.session.scalar(db.select(Restaurant)).id


def test_four_failures_do_not_lock(app):
    rid = rid_of_cafe()
    seed_failures(rid, 4)
    assert pin_guard.lockout_seconds(rid, CAFE_IP, "devA", NOON) == 0


def test_five_failures_lock_until_the_oldest_ages_out(app):
    rid = rid_of_cafe()
    seed_failures(rid, 5)    # the 5th newest failure is 1 minute 4 seconds old
    assert pin_guard.lockout_seconds(rid, CAFE_IP, "devA", NOON) == 15 * 60 - 64


def test_lock_lifts_after_fifteen_minutes(app):
    rid = rid_of_cafe()
    seed_failures(rid, 5)
    later = NOON + timedelta(minutes=15)
    assert pin_guard.lockout_seconds(rid, CAFE_IP, "devA", later) == 0


def test_old_failures_do_not_count(app):
    rid = rid_of_cafe()
    seed_failures(rid, 5, minutes_ago=20)
    assert pin_guard.lockout_seconds(rid, CAFE_IP, "devA", NOON) == 0


def test_other_device_on_same_ip_is_not_locked(app):
    rid = rid_of_cafe()
    seed_failures(rid, 5, device="devA")
    assert pin_guard.lockout_seconds(rid, CAFE_IP, "devB", NOON) == 0


def test_many_failures_from_one_ip_lock_every_device_there(app):
    rid = rid_of_cafe()
    for k in range(15):
        seed_failures(rid, 1, device=f"dev{k}", minutes_ago=1 + k * 0.1)
    assert pin_guard.lockout_seconds(rid, CAFE_IP, "brand-new-device", NOON) > 0


def test_successful_pins_do_not_count_as_failures(app):
    rid = rid_of_cafe()
    seed_failures(rid, 20, reason="pin_ok")
    assert pin_guard.lockout_seconds(rid, CAFE_IP, "devA", NOON) == 0


# ----------------------------------------------------------------- logging
def test_failed_silent_probe_is_not_logged(client):
    token, _ = setup_cafe()
    post_access(client, token)                         # no coordinates, not on cafe Wi-Fi
    assert logs() == []


def test_passes_and_gps_failures_are_logged(client):
    token, _ = setup_cafe()
    post_access(client, token, ip=CAFE_IP)
    post_access(client, token, latitude=north(500), longitude=CAFE_LNG, accuracy=20)
    rows = logs()
    assert [r.result for r in rows] == ["allowed", "blocked"]
    assert rows[0].reason == "wifi" and rows[0].wifi_passed is True
    assert rows[1].reason == "outside_radius" and rows[1].gps_passed is False
    assert rows[1].distance_m == pytest.approx(500, abs=3)
    assert rows[1].table_id is not None


def test_exact_coordinates_are_never_stored():
    columns = AccessLog.__table__.columns.keys()
    assert "latitude" not in columns and "longitude" not in columns


# --------------------------------------------------- errors, CSRF, rate limit
def test_inactive_table_cannot_verify(client):
    token, _ = setup_cafe()
    table = db.session.scalar(db.select(RestaurantTable))
    table.is_active = False
    db.session.commit()
    response = post_access(client, token, ip=CAFE_IP)
    assert response.status_code == 404 and response.get_json()["ok"] is False


def test_unknown_token_returns_json_404(client):
    response = client.post("/t/not-a-real-token/access", json={})
    assert response.status_code == 404
    assert response.get_json()["ok"] is False


def test_post_without_csrf_token_is_refused_as_json(app, client):
    token, _ = setup_cafe()
    app.config["WTF_CSRF_ENABLED"] = True
    response = client.post(f"/t/{token}/access", json={},
                           environ_base={"REMOTE_ADDR": CAFE_IP})
    assert response.status_code == 400
    assert response.get_json()["ok"] is False


def test_post_with_csrf_header_is_accepted(app, client):
    token, _ = setup_cafe()
    app.config["WTF_CSRF_ENABLED"] = True
    page = client.get(f"/t/{token}", environ_base={"REMOTE_ADDR": CAFE_IP})
    csrf = re.search(rb'name="csrf-token" content="([^"]+)"', page.data).group(1).decode()
    response = client.post(f"/t/{token}/access", json={}, headers={"X-CSRFToken": csrf},
                           environ_base={"REMOTE_ADDR": CAFE_IP})
    assert response.status_code == 200
    assert response.get_json()["ok"] is True


def test_access_endpoint_is_rate_limited(client):
    token, _ = setup_cafe()
    responses = [post_access(client, token) for _ in range(21)]
    assert [r.status_code for r in responses[:20]] == [200] * 20
    assert responses[20].status_code == 429
    assert responses[20].get_json()["ok"] is False