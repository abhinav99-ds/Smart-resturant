"""Tests for staff login, logout and role-based access."""
import pytest
from sqlalchemy import func

from app.extensions import db
from app.models import AuditLog, User


def test_login_page_loads(client):
    response = client.get("/staff/login")
    assert response.status_code == 200
    assert b"Staff sign in" in response.data


@pytest.mark.parametrize("username,target", [
    ("admin", "/admin/"),
    ("cashier", "/counter/"),
    ("kitchen", "/counter/kitchen"),
])
def test_login_redirects_to_role_home(login, username, target):
    response = login(username)
    assert response.status_code == 302
    assert response.headers["Location"].endswith(target)


def test_wrong_password_is_refused(client, login):
    response = login("admin", "wrong-password")
    assert response.status_code == 200
    assert b"Invalid username or password" in response.data
    assert client.get("/admin/").status_code == 302  # still not signed in


def test_unknown_user_gets_same_message(login):
    response = login("nobody", "whatever")
    assert response.status_code == 200
    assert b"Invalid username or password" in response.data


def test_protected_page_redirects_to_login(client):
    response = client.get("/admin/")
    assert response.status_code == 302
    assert "/staff/login" in response.headers["Location"]


def test_cashier_cannot_open_admin(client, login):
    login("cashier")
    assert client.get("/admin/").status_code == 403
    assert client.get("/counter/").status_code == 200


def test_kitchen_cannot_open_counter(client, login):
    login("kitchen")
    assert client.get("/counter/").status_code == 403
    assert client.get("/admin/").status_code == 403


def test_kitchen_can_open_kitchen_board(client, login):
    login("kitchen")
    assert client.get("/counter/kitchen").status_code == 200


def test_admin_can_open_everything(client, login):
    login("admin")
    for path in ("/admin/", "/counter/", "/counter/kitchen"):
        assert client.get(path).status_code == 200


def test_disabled_account_cannot_log_in(client, login):
    user = db.session.scalar(db.select(User).filter_by(username="cashier"))
    user.is_active = False
    db.session.commit()
    response = login("cashier")
    assert response.status_code == 200
    assert b"disabled" in response.data
    assert client.get("/counter/").status_code == 302


def test_logout_ends_the_session(client, login):
    login("admin")
    assert client.get("/admin/").status_code == 200
    response = client.post("/staff/logout")
    assert response.status_code == 302
    assert client.get("/admin/").status_code == 302


def test_login_cannot_redirect_to_another_website(login):
    response = login("admin", next_url="https://evil.example/steal")
    assert response.status_code == 302
    assert "evil.example" not in response.headers["Location"]


def test_login_follows_safe_next_link(login):
    response = login("cashier", next_url="/counter/kitchen")
    assert response.headers["Location"].endswith("/counter/kitchen")


def test_login_is_written_to_audit_log(login):
    login("admin")
    count = db.session.scalar(
        db.select(func.count()).select_from(AuditLog).filter_by(action="login")
    )
    assert count == 1


def test_login_is_rate_limited(login):
    statuses = [login("admin", "wrong-password").status_code for _ in range(12)]
    assert statuses[:10] == [200] * 10   # first 10 attempts are allowed
    assert statuses[10] == 429           # the 11th is blocked