"""Tests for the hardening changes: headers, proxy handling, production checks, log cleanup."""
from datetime import timedelta

import pytest
from werkzeug.middleware.proxy_fix import ProxyFix

from app import apply_proxy_fix, create_app
from app.extensions import db
from app.models import AccessLog, Restaurant, RestaurantSettings, RestaurantTable, utcnow

CAFE_IP, OTHER_IP, PROXY_IP = "203.0.113.10", "198.51.100.7", "10.0.0.1"


def cafe_with_table():
    settings = db.session.scalar(db.select(RestaurantSettings))
    settings.registered_ips = [CAFE_IP]
    cafe = db.session.scalar(db.select(Restaurant))
    table = RestaurantTable(restaurant_id=cafe.id, table_number="05")
    db.session.add(table)
    db.session.commit()
    return table.qr_token, cafe.id


def test_hardening_headers_are_sent(client):
    headers = client.get("/staff/login").headers
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Referrer-Policy"] == "same-origin"
    assert headers["Permissions-Policy"].startswith("geolocation=(self)")
    assert headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert "Strict-Transport-Security" not in headers


def test_hsts_is_sent_only_when_cookies_are_secure(app, client):
    app.config["SESSION_COOKIE_SECURE"] = True
    assert "max-age=31536000" in client.get("/staff/login").headers["Strict-Transport-Security"]


def test_signed_in_pages_are_not_cached(client, login):
    login("admin")
    assert client.get("/admin/").headers["Cache-Control"] == "no-store"


def test_the_leftover_preview_pages_are_gone(client, login):
    assert client.get("/design-preview").status_code == 404
    login("admin")
    assert client.get("/design-preview").status_code == 404


# ------------------------------------------------------------------ proxies
def test_proxyfix_is_applied_only_when_configured(monkeypatch):
    from config import TestingConfig
    assert not isinstance(create_app("testing").wsgi_app, ProxyFix)
    monkeypatch.setattr(TestingConfig, "TRUSTED_PROXIES", 2)
    wrapped = create_app("testing").wsgi_app
    assert isinstance(wrapped, ProxyFix) and wrapped.x_for == 2


def test_without_a_trusted_proxy_the_forwarded_header_is_ignored(app):
    token, _ = cafe_with_table()
    response = app.test_client().post(
        f"/t/{token}/access", headers={"X-Forwarded-For": CAFE_IP},
        environ_base={"REMOTE_ADDR": PROXY_IP})
    assert response.get_json()["ok"] is False


def test_with_one_trusted_proxy_the_real_visitor_address_is_used(app):
    token, _ = cafe_with_table()
    app.config["TRUSTED_PROXIES"] = 1
    apply_proxy_fix(app)
    real = app.test_client().post(
        f"/t/{token}/access", headers={"X-Forwarded-For": CAFE_IP},
        environ_base={"REMOTE_ADDR": PROXY_IP})
    assert real.get_json()["ok"] is True
    # A visitor who invents a leading address cannot pass: only the proxy's entry counts.
    spoof = app.test_client().post(
        f"/t/{token}/access", headers={"X-Forwarded-For": f"{CAFE_IP}, {OTHER_IP}"},
        environ_base={"REMOTE_ADDR": PROXY_IP})
    assert spoof.get_json()["ok"] is False


# --------------------------------------------------------------- production
def test_production_refuses_a_short_secret_key(monkeypatch):
    from config import ProductionConfig
    monkeypatch.setattr(ProductionConfig, "SECRET_KEY", "too-short")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app("production")


def test_production_refuses_a_plain_http_base_url(monkeypatch):
    from config import ProductionConfig
    monkeypatch.setattr(ProductionConfig, "SECRET_KEY", "k" * 40)
    monkeypatch.setattr(ProductionConfig, "BASE_URL", "http://example.com")
    with pytest.raises(RuntimeError, match="BASE_URL"):
        create_app("production")


# --------------------------------------------------------------- log cleanup
def add_log(days_old):
    cafe = db.session.scalar(db.select(Restaurant))
    db.session.add(AccessLog(restaurant_id=cafe.id, result="allowed", reason="wifi",
                             created_at=utcnow() - timedelta(days=days_old)))
    db.session.commit()


def log_count():
    db.session.expire_all()
    return db.session.scalar(db.select(db.func.count()).select_from(AccessLog))


def test_purge_removes_only_old_rows(app):
    add_log(100)
    add_log(95)
    add_log(10)
    result = app.test_cli_runner().invoke(args=["purge-logs", "--days", "90"])
    assert result.exit_code == 0 and "Removed 2" in result.output
    assert log_count() == 1


def test_purge_refuses_a_dangerously_short_period(app):
    add_log(100)
    result = app.test_cli_runner().invoke(args=["purge-logs", "--days", "3"])
    assert result.exit_code != 0
    assert log_count() == 1