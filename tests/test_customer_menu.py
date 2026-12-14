"""Tests for the customer menu page (what customers may see)."""
import json
import re

from app.extensions import db
from app.models import Category, MenuItem, Restaurant, RestaurantTable


def cafe():
    return db.session.scalar(db.select(Restaurant).where(Restaurant.slug == "test-cafe"))


def make_table(number="05", active=True):
    table = RestaurantTable(restaurant_id=cafe().id, table_number=number, is_active=active)
    db.session.add(table)
    db.session.commit()
    return table.qr_token


def make_category(name, order=1, active=True, restaurant=None):
    restaurant = restaurant or cafe()
    category = Category(restaurant_id=restaurant.id, name=name,
                        sort_order=order, is_active=active)
    db.session.add(category)
    db.session.commit()
    return category


def make_item(category, name, price=15000, available=True, deleted=False):
    item = MenuItem(restaurant_id=category.restaurant_id, category_id=category.id,
                    name=name, price_paisa=price,
                    is_available=available, is_deleted=deleted)
    db.session.add(item)
    db.session.commit()
    return item


def menu_json(response):
    match = re.search(
        rb'<script id="menu-data" type="application/json">(.*?)</script>',
        response.data, re.S,
    )
    assert match, "menu data block not found"
    return json.loads(match.group(1))


def test_menu_shows_without_login(client):
    token = make_table("05")
    make_item(make_category("Momo"), "Chicken Momo")
    response = client.get(f"/t/{token}")
    assert response.status_code == 200
    assert b"Table 05" in response.data
    assert b"Test Cafe" in response.data
    assert b"Chicken Momo" in response.data


def test_price_is_shown_in_rupees(client):
    token = make_table()
    make_item(make_category("Momo"), "Chicken Momo", price=15000)
    make_item(make_category("Coffee", 2), "Pricey Coffee", price=125050)
    page = client.get(f"/t/{token}")
    assert b"NPR 150" in page.data
    assert b"NPR 1,250.50" in page.data


def test_hidden_category_is_not_shown(client):
    token = make_table()
    make_item(make_category("Secret Menu", active=False), "Hidden Dish")
    response = client.get(f"/t/{token}")
    assert b"Secret Menu" not in response.data
    assert b"Hidden Dish" not in response.data


def test_unavailable_item_is_not_shown(client):
    token = make_table()
    category = make_category("Momo")
    make_item(category, "Chicken Momo")
    make_item(category, "Sold Out Momo", available=False)
    response = client.get(f"/t/{token}")
    assert b"Chicken Momo" in response.data
    assert b"Sold Out Momo" not in response.data


def test_deleted_item_is_not_shown(client):
    token = make_table()
    category = make_category("Momo")
    make_item(category, "Chicken Momo")
    make_item(category, "Deleted Momo", deleted=True)
    assert b"Deleted Momo" not in client.get(f"/t/{token}").data


def test_category_without_orderable_items_is_not_shown(client):
    token = make_table()
    make_item(make_category("Momo"), "Chicken Momo")
    make_item(make_category("Seasonal", 2), "Out Of Season", available=False)
    response = client.get(f"/t/{token}")
    assert b"Seasonal" not in response.data


def test_categories_follow_admin_order(client):
    token = make_table()
    make_item(make_category("Zebra Snacks", order=1), "Item One")
    make_item(make_category("Apple Drinks", order=2), "Item Two")
    data = client.get(f"/t/{token}").data
    assert data.index(b"Zebra Snacks") < data.index(b"Apple Drinks")


def test_other_restaurants_items_are_never_shown(client):
    token = make_table()
    make_item(make_category("Momo"), "Chicken Momo")
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.commit()
    make_item(make_category("Rival Menu", restaurant=other), "Rival Dish")
    response = client.get(f"/t/{token}")
    assert b"Rival Dish" not in response.data
    assert b"Rival Menu" not in response.data
    assert b"Chicken Momo" in response.data


def test_inactive_table_shows_no_menu(client):
    token = make_table("05", active=False)
    make_item(make_category("Momo"), "Chicken Momo")
    response = client.get(f"/t/{token}")
    assert response.status_code == 200
    assert b"not available" in response.data
    assert b"Chicken Momo" not in response.data


def test_invalid_token_gives_customer_friendly_page(client):
    response = client.get("/t/not-a-real-token")
    assert response.status_code == 404
    assert b"no longer valid" in response.data
    assert b"/staff/login" not in response.data


def test_menu_data_comes_from_the_database(client):
    token = make_table()
    category = make_category("Coffee")
    item = make_item(category, "Cold Coffee", price=20000)
    item_id = item.id
    make_item(category, "Not Orderable", price=1000, available=False)
    data = menu_json(client.get(f"/t/{token}"))
    assert data["currency"] == "NPR"
    assert data["items"] == {str(item_id): {"name": "Cold Coffee", "price_paisa": 20000}}
    assert data["cart_key"].startswith("cart:")


def test_item_names_are_escaped(client):
    token = make_table()
    make_item(make_category("Momo"), "<script>alert(1)</script>")
    response = client.get(f"/t/{token}")
    assert b"<script>alert(1)" not in response.data
    assert b"&lt;script&gt;" in response.data


def test_page_loads_the_cart_script(client):
    token = make_table()
    make_item(make_category("Momo"), "Chicken Momo")
    assert b"js/cart.js" in client.get(f"/t/{token}").data


def test_empty_menu_shows_a_message(client):
    token = make_table()
    response = client.get(f"/t/{token}")
    assert response.status_code == 200
    assert b"menu is being updated" in response.data