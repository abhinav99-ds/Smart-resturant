"""Tests for the forced password change, the new schema parts and the recovery command."""
import re

import pytest

from app.extensions import db, socketio
from app.models import AuditLog, Order, StaffRole, User

PASSWORD, NEW = "Test@12345", "Brand-New-Pass-1"


def flag(username, value=True):
    user = db.session.scalar(db.select(User).filter_by(username=username))
    user.must_change_password = value
    db.session.commit()


def user(username):
    db.session.expire_all()
    return db.session.scalar(db.select(User).filter_by(username=username))


def change(client, current=PASSWORD, new=NEW):
    return client.post("/staff/password", data={
        "current_password": current, "new_password": new, "confirm_password": new})


def test_schema_has_the_column_and_the_index():
    column = User.__table__.c.must_change_password
    assert column.nullable is False and column.server_default is not None
    assert "ix_orders_restaurant_placed" in {i.name for i in Order.__table__.indexes}


def test_ordinary_accounts_are_not_flagged(app):
    assert not any(u.must_change_password for u in db.session.scalars(db.select(User)))


def test_new_and_reset_accounts_are_flagged(client, login):
    login("admin")
    client.post("/admin/staff/", data={"full_name": "Sita Sharma", "username": "sita", "role": "cashier"})
    assert user("sita").must_change_password is True
    client.post(f"/admin/staff/{user('cashier').id}/reset-password")
    assert user("cashier").must_change_password is True
    assert b"Must change password" in client.get("/admin/staff/").data


def test_a_flagged_user_is_sent_to_the_password_page(client, login):
    flag("cashier")
    assert login("cashier").status_code == 302
    for path in ("/", "/counter/", "/counter/kitchen", "/counter/history/orders"):
        response = client.get(path)
        assert response.status_code == 302 and response.headers["Location"].endswith("/staff/password"), path
    page = client.get("/staff/password")
    assert page.status_code == 200 and b"must choose a new password" in page.data


def test_flagged_admins_are_held_too(client, login):
    flag("admin")
    login("admin")
    assert client.get("/admin/staff/").status_code == 302
    assert client.get("/admin/").headers["Location"].endswith("/staff/password")


def test_background_requests_get_json_not_a_page(client, login):
    flag("cashier")
    login("cashier")
    response = client.get("/counter/api/board")
    assert response.status_code == 403 and response.get_json()["code"] == "password_change_required"
    assert client.post("/counter/orders/1/status", json={"status": "accepted"}).status_code == 403


def test_signing_out_static_files_and_customer_pages_still_work(client, login):
    flag("cashier")
    login("cashier")
    assert client.get("/static/css/tokens.css").status_code == 200
    assert client.get("/t/not-a-real-token").status_code == 404
    assert client.post("/staff/logout").headers["Location"].endswith("/staff/login")


def test_the_live_connection_is_refused_until_the_password_is_changed(app, client, login):
    flag("cashier")
    login("cashier")
    assert not socketio.test_client(app, flask_test_client=client).is_connected()
    change(client)
    assert socketio.test_client(app, flask_test_client=client).is_connected()


def test_choosing_a_new_password_releases_the_account(client, login):
    flag("cashier")
    login("cashier")
    assert change(client).status_code == 302
    assert user("cashier").must_change_password is False
    assert client.get("/counter/").status_code == 200
    entry = db.session.scalar(db.select(AuditLog).where(AuditLog.action == "password_change"))
    assert entry.details == {"forced": True}


@pytest.mark.parametrize("current,new", [("wrong-password-1", NEW), (PASSWORD, "short"), (PASSWORD, PASSWORD)])
def test_a_bad_attempt_keeps_the_hold(client, login, current, new):
    flag("cashier")
    login("cashier")
    assert change(client, current, new).status_code == 200
    assert user("cashier").must_change_password is True
    assert client.get("/counter/").status_code == 302


def test_a_normal_change_logs_forced_false(client, login):
    login("cashier")
    change(client)
    entry = db.session.scalar(db.select(AuditLog).where(AuditLog.action == "password_change"))
    assert entry.details == {"forced": False}


# --------------------------------------------------------- recovery command
def run(app, *args):
    return app.test_cli_runner().invoke(args=["reset-password", *args])


def test_recovery_reenables_resets_and_audits(app):
    flag("admin", False)
    admin = user("admin")
    admin.is_active = False
    db.session.commit()
    result = run(app, "--username", "Admin")
    assert result.exit_code == 0
    password = re.search(r"One-time password: (\S+)", result.output).group(1)
    refreshed = user("admin")
    assert refreshed.is_active and refreshed.must_change_password
    assert refreshed.check_password(password) and not refreshed.check_password(PASSWORD)
    entry = db.session.scalar(db.select(AuditLog).where(AuditLog.action == "cli_password_reset"))
    assert entry.user_id is None and password not in str(entry.details)


def test_the_recovered_account_can_sign_in_and_is_held(app):
    password = re.search(r"one-time password: (\S+)", run(app, "--username", "cashier").output).group(1)
    browser = app.test_client()
    browser.post("/staff/login", data={"username": "cashier", "password": password})
    assert browser.get("/counter/").headers["Location"].endswith("/staff/password")


def test_recovery_for_an_unknown_user_fails_cleanly(app):
    result = run(app, "--username", "nobody")
    assert result.exit_code != 0 and "No staff member" in result.output