"""Tests for the admin location and ordering settings page."""
import pytest

from app.extensions import db
from app.models import AuditLog, Restaurant, RestaurantSettings
from app.services.pin_service import current_pin


def settings():
    db.session.expire_all()
    return db.session.scalar(db.select(RestaurantSettings))


def payload(**overrides):
    data = {
        "latitude": "27.7172", "longitude": "85.3240",
        "gps_radius_m": "200", "max_gps_accuracy_m": "100",
        "registered_ips": "", "order_grant_minutes": "30",
        "pin_valid_hours": "24", "ordering_enabled": "y",
    }
    data.update(overrides)
    return {k: v for k, v in data.items() if v is not None}


def save(client, **overrides):
    return client.post("/admin/settings/location", data=payload(**overrides))


def test_admin_can_open_the_page(client, login):
    login("admin")
    response = client.get("/admin/settings/location")
    assert response.status_code == 200
    assert b"Location and ordering" in response.data


@pytest.mark.parametrize("role", ["cashier", "kitchen"])
def test_only_admin_can_use_settings(client, login, role):
    login(role)
    assert client.get("/admin/settings/location").status_code == 403
    assert save(client).status_code == 403
    assert client.post("/admin/settings/add-my-ip").status_code == 403
    assert settings().latitude is None


def test_logged_out_visitor_is_sent_to_login(client):
    response = client.get("/admin/settings/location")
    assert response.status_code == 302
    assert "/staff/login" in response.headers["Location"]


def test_admin_can_save_settings(client, login):
    login("admin")
    response = save(client, gps_radius_m="150", max_gps_accuracy_m="80",
                    registered_ips="203.0.113.10\n203.0.113.11",
                    order_grant_minutes="45", daily_pin_enabled="y", pin_valid_hours="12")
    assert response.status_code == 302
    s = settings()
    assert (s.latitude, s.longitude) == (27.7172, 85.324)
    assert (s.gps_radius_m, s.max_gps_accuracy_m) == (150, 80)
    assert s.registered_ips == ["203.0.113.10", "203.0.113.11"]
    assert s.order_grant_minutes == 45
    assert s.daily_pin_enabled is True and s.pin_valid_hours == 12


@pytest.mark.parametrize("field,value", [
    ("gps_radius_m", "19"), ("gps_radius_m", "2001"), ("gps_radius_m", "abc"), ("gps_radius_m", ""),
    ("max_gps_accuracy_m", "9"), ("max_gps_accuracy_m", "501"),
    ("order_grant_minutes", "4"), ("order_grant_minutes", "241"),
    ("pin_valid_hours", "0"), ("pin_valid_hours", "49"),
    ("latitude", "91"), ("latitude", "abc"), ("longitude", "181"),
])
def test_out_of_range_values_are_refused(client, login, field, value):
    login("admin")
    response = save(client, **{field: value})
    assert response.status_code == 200
    s = settings()
    assert s.gps_radius_m == 200 and s.latitude is None


def test_latitude_without_longitude_is_refused(client, login):
    login("admin")
    response = save(client, latitude="27.7", longitude="")
    assert response.status_code == 200
    assert b"both latitude and longitude" in response.data
    assert settings().latitude is None


def test_both_coordinates_can_be_cleared(client, login):
    login("admin")
    save(client)
    assert settings().latitude == 27.7172
    save(client, latitude="", longitude="")
    s = settings()
    assert s.latitude is None and s.longitude is None


def test_invalid_ip_is_refused(client, login):
    login("admin")
    response = save(client, registered_ips="203.0.113.10\nnot-an-ip")
    assert response.status_code == 200
    assert b"not valid IP addresses" in response.data
    assert settings().registered_ips == []


def test_duplicate_ips_are_merged_and_ipv6_is_normalised(client, login):
    login("admin")
    save(client, registered_ips="203.0.113.10, 203.0.113.10\n203.0.113.10\n2001:DB8::1")
    assert settings().registered_ips == ["203.0.113.10", "2001:db8::1"]


def test_more_than_ten_ips_are_refused(client, login):
    login("admin")
    many = "\n".join(f"203.0.113.{n}" for n in range(1, 12))
    assert save(client, registered_ips=many).status_code == 200
    assert settings().registered_ips == []


def test_ordering_can_be_switched_off(client, login):
    login("admin")
    save(client, ordering_enabled=None)
    assert settings().ordering_enabled is False


def test_add_my_ip_registers_the_visitors_address_once(client, login):
    login("admin")
    assert client.post("/admin/settings/add-my-ip").status_code == 302
    assert settings().registered_ips == ["127.0.0.1"]
    client.post("/admin/settings/add-my-ip")
    assert settings().registered_ips == ["127.0.0.1"]


def test_pin_is_shown_when_enabled_and_secret_never_is(client, login):
    login("admin")
    s = settings()
    s.daily_pin_enabled = True
    db.session.commit()
    cafe = db.session.scalar(db.select(Restaurant))
    s = settings()
    pin, secret = current_pin(s, cafe.id), s.pin_secret

    page = client.get("/admin/settings/location")
    assert pin.encode() in page.data
    assert secret.encode() not in page.data


def test_saving_is_audit_logged_without_the_secret(client, login):
    login("admin")
    secret = settings().pin_secret
    save(client, gps_radius_m="150")
    row = db.session.scalar(db.select(AuditLog).where(AuditLog.action == "settings_location_update"))
    assert row is not None
    assert "gps_radius_m" in row.details
    assert secret not in str(row.details) and "pin_secret" not in str(row.details)