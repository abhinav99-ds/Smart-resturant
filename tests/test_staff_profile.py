"""Tests for staff management, password changes and the restaurant profile."""
import io
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from app.extensions import db
from app.models import AuditLog, Restaurant, RestaurantSettings, StaffRole, User
from app.services import staff_service
from app.services.staff_service import StaffError

PASSWORD = "Test@12345"
NEW_PASSWORD = "Brand-New-Pass-1"


@pytest.fixture(autouse=True)
def upload_dir(app, tmp_path):
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    return tmp_path


# ------------------------------------------------------------------ helpers
def users():
    db.session.expire_all()
    return {u.username: u for u in db.session.scalars(db.select(User))}


def create(client, name="Sita Sharma", username="sita", role="cashier"):
    return client.post("/admin/staff/", data={"full_name": name, "username": username, "role": role})


def temp_password(response):
    return re.search(rb'id="temp-password">([^<]+)<', response.data).group(1).decode()


def sign_in(app, username, password=PASSWORD):
    browser = app.test_client()
    response = browser.post("/staff/login", data={"username": username, "password": password})
    return browser, response


def audit(action):
    db.session.expire_all()
    return db.session.scalar(db.select(AuditLog).where(AuditLog.action == action))


def other_cafe_user():
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.flush()
    role = db.session.scalar(db.select(StaffRole).filter_by(name="cashier"))
    user = User(restaurant_id=other.id, role_id=role.id, full_name="Spy", username="boss")
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user.id


# --------------------------------------------------------------- staff: access
@pytest.mark.parametrize("role", ["cashier", "kitchen"])
def test_only_admin_manages_staff(client, login, role):
    login(role)
    cashier_id = users()["cashier"].id
    assert client.get("/admin/staff/").status_code == 403
    assert create(client).status_code == 403
    for path in (f"/admin/staff/{cashier_id}/edit", f"/admin/staff/{cashier_id}/toggle",
                 f"/admin/staff/{cashier_id}/reset-password"):
        assert client.post(path, data={}).status_code == 403
    assert "sita" not in users()


def test_visitors_are_sent_to_login(client):
    assert client.get("/admin/staff/").status_code == 302
    assert client.get("/admin/restaurant/").status_code == 302
    assert client.get("/staff/password").status_code == 302


# ---------------------------------------------------------------- staff: create
def test_admin_creates_an_account_with_a_one_time_password(app, client, login):
    login("admin")
    response = create(client, username="Sita.Sharma")
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    password = temp_password(response)
    assert len(password) >= 10
    user = users()["sita.sharma"]
    assert (user.role.name, user.full_name, user.is_active) == ("cashier", "Sita Sharma", True)
    assert password not in user.password_hash
    assert sign_in(app, "sita.sharma", password)[1].status_code == 302
    entry = audit("user_create")
    assert entry.details == {"username": "sita.sharma", "role": "cashier"}
    assert password not in str(entry.details)


@pytest.mark.parametrize("username", ["ab", "bad name", "x" * 51, "../x", "", "-start", "a/b"])
def test_bad_usernames_are_refused(client, login, username):
    login("admin")
    assert create(client, username=username).status_code == 200
    assert len(users()) == 3


def test_bad_names_and_roles_are_refused(client, login):
    login("admin")
    for name, role in (("", "cashier"), ("A", "cashier"), ("Sita", "owner"), ("Sita", "")):
        assert create(client, name=name, username="sita", role=role).status_code == 200
    assert len(users()) == 3


def test_duplicate_usernames_are_refused_ignoring_case(client, login):
    login("admin")
    assert create(client, username="ADMIN").status_code == 200
    assert len(users()) == 3


def test_the_same_username_may_exist_in_another_restaurant(client, login):
    other_cafe_user()
    login("admin")
    assert create(client, username="boss").status_code == 200
    assert "boss" in users() and len(users()) == 5 - 1


# ------------------------------------------------------------------ staff: edit
def test_edit_name_and_role_is_audited(client, login):
    login("admin")
    uid = users()["cashier"].id
    response = client.post(f"/admin/staff/{uid}/edit", data={"full_name": "Ram Thapa", "role": "kitchen"})
    assert response.status_code == 302
    user = users()["cashier"]
    assert (user.full_name, user.role.name) == ("Ram Thapa", "kitchen")
    assert audit("user_update").details["role"] == {"old": "cashier", "new": "kitchen"}


def test_you_cannot_change_your_own_role(client, login):
    login("admin")
    uid = users()["admin"].id
    client.post(f"/admin/staff/{uid}/edit", data={"full_name": "Demo Admin", "role": "cashier"})
    assert users()["admin"].role.name == "admin"


def test_the_last_active_admin_is_protected_in_the_service(app):
    admin, cashier = users()["admin"], users()["cashier"]
    with pytest.raises(StaffError):
        staff_service.set_active(admin, cashier, False)
    with pytest.raises(StaffError):
        staff_service.update_user(admin, cashier, "Demo Admin", "kitchen")
    assert admin.is_active and admin.role.name == "admin"


def test_another_admin_can_be_demoted_when_one_remains(client, login):
    login("admin")
    create(client, username="boss2", role="admin")
    boss = users()["boss2"]
    client.post(f"/admin/staff/{boss.id}/edit", data={"full_name": boss.full_name, "role": "cashier"})
    assert users()["boss2"].role.name == "cashier"


def test_other_restaurants_staff_are_off_limits(client, login):
    foreign = other_cafe_user()
    login("admin")
    assert client.get(f"/admin/staff/{foreign}/edit").status_code == 404
    for action in ("toggle", "reset-password"):
        assert client.post(f"/admin/staff/{foreign}/{action}").status_code == 404
    assert users()["boss"].is_active


# ----------------------------------------------------- staff: disable and reset
def test_disabling_signs_the_person_out_at_once(app, client, login):
    cashier_browser, _ = sign_in(app, "cashier")
    assert cashier_browser.get("/counter/").status_code == 200
    login("admin")
    client.post(f"/admin/staff/{users()['cashier'].id}/toggle")
    assert users()["cashier"].is_active is False
    assert cashier_browser.get("/counter/").status_code == 302
    refused = sign_in(app, "cashier")[1]
    assert refused.status_code == 200 and b"disabled" in refused.data
    assert audit("user_disable") is not None
    client.post(f"/admin/staff/{users()['cashier'].id}/toggle")
    assert users()["cashier"].is_active and audit("user_enable") is not None


def test_you_cannot_disable_yourself(client, login):
    login("admin")
    client.post(f"/admin/staff/{users()['admin'].id}/toggle")
    assert users()["admin"].is_active


def test_reset_password_gives_a_new_one_and_ends_old_sessions(app, client, login):
    cashier_browser, _ = sign_in(app, "cashier")
    login("admin")
    response = client.post(f"/admin/staff/{users()['cashier'].id}/reset-password")
    assert response.status_code == 200
    new = temp_password(response)
    assert cashier_browser.get("/counter/").status_code == 302
    assert sign_in(app, "cashier", PASSWORD)[1].status_code == 200
    assert sign_in(app, "cashier", new)[1].status_code == 302
    assert audit("user_password_reset") is not None and new not in str(audit("user_password_reset").details)


def test_you_cannot_reset_your_own_password_here(client, login):
    login("admin")
    response = client.post(f"/admin/staff/{users()['admin'].id}/reset-password")
    assert response.status_code == 302
    assert users()["admin"].check_password(PASSWORD)


# ------------------------------------------------------ changing your own password
def change(client, current=PASSWORD, new=NEW_PASSWORD, confirm=None):
    return client.post("/staff/password", data={
        "current_password": current, "new_password": new,
        "confirm_password": new if confirm is None else confirm})


@pytest.mark.parametrize("role", ["admin", "cashier", "kitchen"])
def test_everyone_can_open_the_password_page(client, login, role):
    login(role)
    assert client.get("/staff/password").status_code == 200


def test_changing_the_password_keeps_this_session_and_ends_others(app, client, login):
    login("cashier")
    other_device, _ = sign_in(app, "cashier")
    assert change(client).status_code == 302
    assert users()["cashier"].check_password(NEW_PASSWORD)
    assert client.get("/counter/").status_code == 200
    assert other_device.get("/counter/").status_code == 302
    assert sign_in(app, "cashier", PASSWORD)[1].status_code == 200
    assert sign_in(app, "cashier", NEW_PASSWORD)[1].status_code == 302
    assert audit("password_change") is not None


@pytest.mark.parametrize("kwargs", [
    {"current": "wrong-password"}, {"new": "Short1!"}, {"confirm": "something-different"},
    {"new": PASSWORD},
])
def test_bad_password_changes_are_refused(client, login, kwargs):
    login("cashier")
    assert change(client, **kwargs).status_code == 200
    assert users()["cashier"].check_password(PASSWORD)


def test_the_password_cannot_be_the_username():
    user = SimpleNamespace(username="averylongusername", check_password=lambda p: p == "old-password-1")
    assert staff_service.validate_new_password(user, "old-password-1", "AverylongUsername", "AverylongUsername")
    assert staff_service.validate_new_password(user, "old-password-1", "different-pass-1", "different-pass-1") is None


# ------------------------------------------------------------- restaurant profile
def profile(**overrides):
    data = {"name": "Himalayan Brew Cafe", "address": "Lakeside, Pokhara", "phone": "061-123456",
            "currency": "npr", "tax_percent": "13", "service_percent": "0"}
    data.update(overrides)
    return data


def save(client, **overrides):
    return client.post("/admin/restaurant/", data=profile(**overrides),
                       content_type="multipart/form-data")


def cafe():
    db.session.expire_all()
    return db.session.scalar(db.select(Restaurant))


def png(size=(1200, 800), color=(200, 30, 30)):
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "PNG")
    buffer.seek(0)
    return buffer


def test_admin_opens_the_profile_page_with_current_values(client, login):
    login("admin")
    page = client.get("/admin/restaurant/")
    assert page.status_code == 200 and b"Test Cafe" in page.data and b'value="13"' in page.data


def test_only_admin_edits_the_profile(client, login):
    login("cashier")
    assert client.get("/admin/restaurant/").status_code == 403
    assert save(client).status_code == 403
    assert cafe().name == "Test Cafe"


def test_profile_saves_and_slug_stays(client, login):
    login("admin")
    assert save(client, currency="usd", tax_percent="10", service_percent="5.5").status_code == 302
    restaurant = cafe()
    assert (restaurant.name, restaurant.address, restaurant.phone) == (
        "Himalayan Brew Cafe", "Lakeside, Pokhara", "061-123456")
    assert restaurant.slug == "test-cafe"
    settings = db.session.scalar(db.select(RestaurantSettings))
    assert (settings.currency_code, settings.tax_bp, settings.service_charge_bp) == ("USD", 1000, 550)
    assert audit("restaurant_profile_update").details["tax_bp"] == {"old": 1300, "new": 1000}


@pytest.mark.parametrize("field,value", [
    ("tax_percent", "abc"), ("tax_percent", "51"), ("tax_percent", "-1"), ("tax_percent", "1e1"),
    ("service_percent", "31"), ("service_percent", ""), ("currency", "US"),
    ("currency", "U$D"), ("currency", "1234"), ("phone", "call me"), ("name", ""), ("name", "x"),
])
def test_bad_profile_values_change_nothing(client, login, field, value):
    login("admin")
    assert save(client, **{field: value}).status_code == 200
    assert cafe().name == "Test Cafe"
    assert db.session.scalar(db.select(RestaurantSettings)).tax_bp == 1300


def test_logo_is_re_encoded_resized_replaced_and_removed(client, login, upload_dir):
    login("admin")
    save(client, logo=(png(), "my logo.png"))
    first = cafe().logo_path
    assert re.fullmatch(r"logo/[0-9a-f]{32}\.jpg", first)
    assert max(Image.open(upload_dir / first).size) == 600

    save(client, logo=(png(color=(0, 0, 200)), "second.png"))
    second = cafe().logo_path
    assert second != first and not (upload_dir / first).exists() and (upload_dir / second).is_file()

    save(client, remove_logo="y")
    assert cafe().logo_path is None and not (upload_dir / second).exists()


def test_fake_logo_is_refused(client, login, upload_dir):
    login("admin")
    response = save(client, logo=(io.BytesIO(b"<?php echo 1; ?>"), "evil.png"))
    assert response.status_code == 200 and b"not a valid image" in response.data
    assert cafe().logo_path is None and list(upload_dir.rglob("*.jpg")) == []


def test_navigation_links_are_present(client, login):
    login("admin")
    html = client.get("/admin/").data.decode()
    for link in ('href="/admin/staff/"', 'href="/admin/restaurant/"', 'href="/staff/password"'):
        assert link in html