"""Tests for admin category management."""
import pytest
from sqlalchemy import func

from app.extensions import db
from app.models import AuditLog, Category, MenuItem, Restaurant


def make_category(name, order=1, restaurant=None):
    restaurant = restaurant or db.session.scalar(db.select(Restaurant))
    category = Category(restaurant_id=restaurant.id, name=name, sort_order=order)
    db.session.add(category)
    db.session.commit()
    return category


def ordered_names():
    db.session.expire_all()
    return [c.name for c in db.session.scalars(
        db.select(Category).order_by(Category.sort_order, Category.id))]


def category_count():
    return db.session.scalar(db.select(func.count()).select_from(Category))


def test_admin_can_add_category(client, login):
    login("admin")
    response = client.post("/admin/categories", data={"name": "Momo"})
    assert response.status_code == 302
    assert ordered_names() == ["Momo"]


def test_category_name_is_cleaned(client, login):
    login("admin")
    client.post("/admin/categories", data={"name": "  Fast   Food "})
    assert ordered_names() == ["Fast Food"]


def test_duplicate_name_refused_ignoring_case(client, login):
    login("admin")
    client.post("/admin/categories", data={"name": "Momo"})
    response = client.post("/admin/categories", data={"name": "momo"})
    assert response.status_code == 200
    assert b"already exists" in response.data
    assert category_count() == 1


def test_empty_name_refused(client, login):
    login("admin")
    response = client.post("/admin/categories", data={"name": "   "})
    assert response.status_code == 200
    assert b"Enter a category name" in response.data
    assert category_count() == 0


@pytest.mark.parametrize("role", ["cashier", "kitchen"])
def test_only_admin_can_manage_categories(client, login, role):
    login(role)
    assert client.get("/admin/categories").status_code == 403
    assert client.post("/admin/categories", data={"name": "Hack"}).status_code == 403
    assert category_count() == 0


def test_logged_out_visitor_is_sent_to_login(client):
    response = client.get("/admin/categories")
    assert response.status_code == 302
    assert "/staff/login" in response.headers["Location"]


def test_rename_category(client, login):
    category = make_category("Momo")
    login("admin")
    client.post(f"/admin/categories/{category.id}/edit", data={"name": "Dumplings"})
    assert ordered_names() == ["Dumplings"]


def test_rename_to_existing_name_refused(client, login):
    make_category("Momo", 1)
    pizza = make_category("Pizza", 2)
    login("admin")
    response = client.post(f"/admin/categories/{pizza.id}/edit", data={"name": "MOMO"})
    assert b"already exists" in response.data
    assert ordered_names() == ["Momo", "Pizza"]


def test_toggle_visibility(client, login):
    category = make_category("Momo")
    login("admin")
    client.post(f"/admin/categories/{category.id}/toggle")
    db.session.expire_all()
    assert db.session.get(Category, category.id).is_active is False
    client.post(f"/admin/categories/{category.id}/toggle")
    db.session.expire_all()
    assert db.session.get(Category, category.id).is_active is True


def test_move_category_changes_order(client, login):
    make_category("A", 1)
    make_category("B", 2)
    c = make_category("C", 3)
    login("admin")
    client.post(f"/admin/categories/{c.id}/move", data={"direction": "up"})
    assert ordered_names() == ["A", "C", "B"]


def test_move_first_up_is_harmless(client, login):
    a = make_category("A", 1)
    make_category("B", 2)
    login("admin")
    response = client.post(f"/admin/categories/{a.id}/move", data={"direction": "up"})
    assert response.status_code == 302
    assert ordered_names() == ["A", "B"]


def test_delete_empty_category(client, login):
    category = make_category("Momo")
    login("admin")
    client.post(f"/admin/categories/{category.id}/delete")
    assert category_count() == 0


def test_cannot_delete_category_with_items(client, login):
    category = make_category("Momo")
    cafe = db.session.scalar(db.select(Restaurant))
    db.session.add(MenuItem(restaurant_id=cafe.id, category_id=category.id,
                            name="Chicken Momo", price_paisa=15000))
    db.session.commit()
    login("admin")
    client.post(f"/admin/categories/{category.id}/delete")
    assert category_count() == 1


def test_cannot_touch_other_restaurants_category(client, login):
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.flush()
    secret = make_category("Secret", 1, restaurant=other)
    login("admin")
    assert client.get(f"/admin/categories/{secret.id}/edit").status_code == 404
    assert client.post(f"/admin/categories/{secret.id}/toggle").status_code == 404
    assert client.post(f"/admin/categories/{secret.id}/delete").status_code == 404
    assert category_count() == 1


def test_actions_are_audit_logged(client, login):
    login("admin")
    client.post("/admin/categories", data={"name": "Momo"})
    category = db.session.scalar(db.select(Category))
    client.post(f"/admin/categories/{category.id}/edit", data={"name": "Dumplings"})
    client.post(f"/admin/categories/{category.id}/toggle")
    client.post(f"/admin/categories/{category.id}/delete")
    actions = set(db.session.scalars(db.select(AuditLog.action)))
    assert {"category_create", "category_rename", "category_hide",
            "category_delete"} <= actions