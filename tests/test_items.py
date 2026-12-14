"""Tests for admin menu items and safe image upload."""
import io
import re
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import func

from app.extensions import db
from app.models import AuditLog, Category, MenuItem, Restaurant


@pytest.fixture(autouse=True)
def upload_dir(app, tmp_path):
    """Send uploads to a temporary folder, never into the real project."""
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    return tmp_path


def cafe():
    return db.session.scalar(db.select(Restaurant))


def make_category(name="Momo", order=1, restaurant=None):
    restaurant = restaurant or cafe()
    category = Category(restaurant_id=restaurant.id, name=name, sort_order=order)
    db.session.add(category)
    db.session.commit()
    return category


def make_item(category, name="Chicken Momo", price=15000):
    item = MenuItem(restaurant_id=category.restaurant_id, category_id=category.id,
                    name=name, price_paisa=price)
    db.session.add(item)
    db.session.commit()
    return item


def png(size=(40, 30), mode="RGB", color=(200, 30, 30)):
    buffer = io.BytesIO()
    Image.new(mode, size, color).save(buffer, "PNG")
    buffer.seek(0)
    return buffer


def add_item(client, category, **overrides):
    data = {"name": "Chicken Momo", "category_id": category.id, "price": "150",
            "description": "", "is_available": "y"}
    data.update(overrides)
    return client.post("/admin/items/new", data=data, content_type="multipart/form-data")


def edit_item(client, item_id, category_id, **overrides):
    data = {"name": "Chicken Momo", "category_id": category_id, "price": "150",
            "description": "", "is_available": "y"}
    data.update(overrides)
    return client.post(f"/admin/items/{item_id}/edit", data=data,
                       content_type="multipart/form-data")


def live_items():
    db.session.expire_all()
    return db.session.scalars(db.select(MenuItem).where(MenuItem.is_deleted.is_(False))).all()


def stored_files(folder):
    return [p for p in Path(folder).rglob("*") if p.is_file()]


def test_admin_can_add_item(client, login):
    category = make_category()
    login("admin")
    response = add_item(client, category, price="250.50")
    assert response.status_code == 302
    item = live_items()[0]
    assert item.price_paisa == 25050
    assert item.is_available is True


@pytest.mark.parametrize("price", ["abc", "-5", "0", "12.345", "1e3", ""])
def test_invalid_prices_refused(client, login, price):
    category = make_category()
    login("admin")
    response = add_item(client, category, price=price)
    assert response.status_code == 200
    assert live_items() == []


@pytest.mark.parametrize("role", ["cashier", "kitchen"])
def test_only_admin_can_manage_items(client, login, role):
    category = make_category()
    login(role)
    assert client.get("/admin/items/").status_code == 403
    assert add_item(client, category).status_code == 403
    assert live_items() == []


def test_logged_out_visitor_is_sent_to_login(client):
    response = client.get("/admin/items/")
    assert response.status_code == 302
    assert "/staff/login" in response.headers["Location"]


def test_duplicate_name_in_same_category_refused(client, login):
    category = make_category()
    login("admin")
    assert add_item(client, category).status_code == 302
    response = add_item(client, category, name="chicken momo")
    assert response.status_code == 200
    assert b"already exists" in response.data
    assert len(live_items()) == 1


def test_same_name_in_other_category_allowed(client, login):
    momo = make_category("Momo", 1)
    snacks = make_category("Snacks", 2)
    login("admin")
    add_item(client, momo, name="Special")
    add_item(client, snacks, name="Special")
    assert len(live_items()) == 2


def test_image_is_re_encoded_with_random_name(client, login, upload_dir):
    category = make_category()
    login("admin")
    add_item(client, category, image=(png(), "../../evil name.png"))
    item = live_items()[0]
    assert re.fullmatch(r"menu/[0-9a-f]{32}\.jpg", item.image_path)
    saved = upload_dir / item.image_path
    assert saved.is_file()
    assert Image.open(saved).format == "JPEG"


def test_large_image_is_resized(client, login, upload_dir):
    category = make_category()
    login("admin")
    add_item(client, category, image=(png(size=(3000, 2000)), "big.png"))
    saved = upload_dir / live_items()[0].image_path
    assert Image.open(saved).size == (1200, 800)


def test_transparent_png_gets_white_background(client, login, upload_dir):
    category = make_category()
    login("admin")
    add_item(client, category, image=(png(mode="RGBA", color=(0, 0, 0, 0)), "logo.png"))
    saved = upload_dir / live_items()[0].image_path
    pixel = Image.open(saved).convert("RGB").getpixel((5, 5))
    assert min(pixel) >= 250


def test_fake_image_is_refused(client, login, upload_dir):
    category = make_category()
    login("admin")
    fake = io.BytesIO(b"<?php echo 'hello'; ?>")
    response = add_item(client, category, image=(fake, "evil.png"))
    assert response.status_code == 200
    assert b"not a valid image" in response.data
    assert live_items() == []
    assert stored_files(upload_dir) == []


def test_disallowed_file_type_is_refused(client, login, upload_dir):
    category = make_category()
    login("admin")
    response = add_item(client, category, image=(io.BytesIO(b"x"), "evil.php"))
    assert response.status_code == 200
    assert b"JPG, PNG or WebP" in response.data
    assert live_items() == []
    assert stored_files(upload_dir) == []


def test_edit_item(client, login):
    category = make_category()
    item = make_item(category)
    item_id, category_id = item.id, category.id
    login("admin")
    response = edit_item(client, item_id, category_id, name="Buff Momo", price="175")
    assert response.status_code == 302
    db.session.expire_all()
    edited = db.session.get(MenuItem, item_id)
    assert edited.name == "Buff Momo"
    assert edited.price_paisa == 17500


def test_edit_replaces_image_and_deletes_old_file(client, login, upload_dir):
    category = make_category()
    login("admin")
    add_item(client, category, image=(png(), "first.png"))
    item = live_items()[0]
    item_id, category_id, old_path = item.id, category.id, item.image_path

    edit_item(client, item_id, category_id, image=(png(color=(0, 0, 200)), "second.png"))
    db.session.expire_all()
    new_path = db.session.get(MenuItem, item_id).image_path
    assert new_path != old_path
    assert not (upload_dir / old_path).exists()
    assert (upload_dir / new_path).is_file()


def test_remove_image(client, login, upload_dir):
    category = make_category()
    login("admin")
    add_item(client, category, image=(png(), "first.png"))
    item = live_items()[0]
    item_id, category_id, old_path = item.id, category.id, item.image_path

    edit_item(client, item_id, category_id, remove_image="y")
    db.session.expire_all()
    assert db.session.get(MenuItem, item_id).image_path is None
    assert not (upload_dir / old_path).exists()


def test_toggle_availability(client, login):
    item = make_item(make_category())
    item_id = item.id
    login("admin")
    client.post(f"/admin/items/{item_id}/toggle")
    db.session.expire_all()
    assert db.session.get(MenuItem, item_id).is_available is False
    client.post(f"/admin/items/{item_id}/toggle")
    db.session.expire_all()
    assert db.session.get(MenuItem, item_id).is_available is True


def test_delete_is_soft_and_removes_photo(client, login, upload_dir):
    category = make_category()
    login("admin")
    add_item(client, category, image=(png(), "first.png"))
    item = live_items()[0]
    item_id, old_path = item.id, item.image_path

    client.post(f"/admin/items/{item_id}/delete")
    db.session.expire_all()
    row = db.session.get(MenuItem, item_id)
    assert row is not None                 # the row is kept for old bills
    assert row.is_deleted is True
    assert row.image_path is None
    assert live_items() == []
    assert not (upload_dir / old_path).exists()


def test_cannot_touch_other_restaurants_item(client, login):
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.flush()
    secret = make_item(make_category("Secret", 1, restaurant=other), name="Secret Dish")
    secret_id = secret.id
    login("admin")
    assert client.get(f"/admin/items/{secret_id}/edit").status_code == 404
    assert client.post(f"/admin/items/{secret_id}/toggle").status_code == 404
    assert client.post(f"/admin/items/{secret_id}/delete").status_code == 404
    db.session.expire_all()
    assert db.session.get(MenuItem, secret_id).is_deleted is False


def test_category_from_other_restaurant_refused(client, login):
    make_category("Mine", 1)
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.flush()
    foreign = make_category("Foreign", 1, restaurant=other)
    login("admin")
    response = add_item(client, foreign)
    assert response.status_code == 200
    assert live_items() == []


def test_new_item_without_categories_redirects(client, login):
    login("admin")
    response = client.get("/admin/items/new")
    assert response.status_code == 302
    assert "/admin/categories" in response.headers["Location"]


def test_actions_are_audit_logged(client, login):
    category = make_category()
    login("admin")
    add_item(client, category)
    item = live_items()[0]
    item_id, category_id = item.id, category.id
    edit_item(client, item_id, category_id, price="200")
    client.post(f"/admin/items/{item_id}/toggle")
    client.post(f"/admin/items/{item_id}/delete")
    actions = set(db.session.scalars(db.select(AuditLog.action)))
    assert {"item_create", "item_update", "item_unavailable", "item_delete"} <= actions