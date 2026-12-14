"""Tests for ordering with the location check switched off (and back on)."""
import uuid
from types import SimpleNamespace

from sqlalchemy import func

from app.extensions import db
from app.models import (
    Category, MenuItem, Order, Restaurant, RestaurantSettings, RestaurantTable,
    TableSession,
)
from app.services import grant_service
from app.services.grant_service import Grant

FAR_IP = "198.51.100.7"      # not the cafe's address, no GPS: would fail the old check


def setup_cafe():
    cafe = db.session.scalar(db.select(Restaurant))
    table = RestaurantTable(restaurant_id=cafe.id, table_number="05")
    category = Category(restaurant_id=cafe.id, name="Menu")
    db.session.add_all([table, category])
    db.session.flush()
    coffee = MenuItem(restaurant_id=cafe.id, category_id=category.id,
                      name="Cold Coffee", price_paisa=20000)
    db.session.add(coffee)
    db.session.commit()
    return SimpleNamespace(rid=cafe.id, token=table.qr_token, coffee=coffee.id)


def open_mode(app):
    app.config["REQUIRE_LOCATION_CHECK"] = False


def visit(client, token):
    return client.get(f"/t/{token}", environ_base={"REMOTE_ADDR": FAR_IP})


def order(client, shop, key=None):
    return client.post(
        f"/t/{shop.token}/orders",
        json={"items": [{"id": shop.coffee, "qty": 1}],
              "idempotency_key": key or uuid.uuid4().hex},
        environ_base={"REMOTE_ADDR": FAR_IP})


def count(model):
    return db.session.scalar(db.select(func.count()).select_from(model))


def test_menu_has_no_access_panel_and_gives_the_phone_a_device_cookie(app, client):
    open_mode(app)
    shop = setup_cafe()
    html = visit(client, shop.token).data.decode()
    assert 'id="access-panel"' not in html and "js/access.js" not in html
    assert 'id="place-order"' in html
    assert client.get_cookie("order_grant") is not None


def test_anyone_can_order_without_wifi_or_gps(app, client):
    open_mode(app)
    shop = setup_cafe()
    visit(client, shop.token)
    response = order(client, shop)
    assert response.status_code == 201 and response.get_json()["ok"] is True
    placed = db.session.scalar(db.select(Order))
    assert placed.verification_method == "open"
    assert count(TableSession) == 1


def test_retry_with_the_same_key_is_still_duplicate_safe(app, client):
    open_mode(app)
    shop = setup_cafe()
    visit(client, shop.token)
    key = uuid.uuid4().hex
    assert order(client, shop, key).status_code == 201
    retry = order(client, shop, key)
    assert retry.status_code == 200 and retry.get_json()["replayed"] is True
    assert count(Order) == 1


def test_two_phones_still_share_one_session(app, client):
    open_mode(app)
    shop = setup_cafe()
    second = app.test_client()
    visit(client, shop.token)
    visit(second, shop.token)
    assert order(client, shop).status_code == 201
    assert order(second, shop).status_code == 201
    assert count(TableSession) == 1 and count(Order) == 2


def test_ordering_without_opening_the_menu_first_is_refused(app, client):
    open_mode(app)
    shop = setup_cafe()
    response = order(client, shop)
    assert response.status_code == 400
    assert response.get_json()["code"] == "no_device"
    assert count(Order) == 0


def test_forged_cookie_is_treated_as_no_cookie(app, client):
    open_mode(app)
    shop = setup_cafe()
    client.set_cookie("order_grant", "garbage")
    assert order(client, shop).get_json()["code"] == "no_device"


def test_switching_ordering_off_still_blocks_orders(app, client):
    open_mode(app)
    shop = setup_cafe()
    visit(client, shop.token)
    db.session.scalar(db.select(RestaurantSettings)).ordering_enabled = False
    db.session.commit()
    response = order(client, shop)
    assert response.status_code == 403
    assert response.get_json()["code"] == "ordering_disabled"
    assert count(Order) == 0


def test_with_the_check_on_the_old_rules_still_apply(client):
    shop = setup_cafe()                     # test setup has the check ON
    html = visit(client, shop.token).data.decode()
    assert 'id="access-panel"' in html and "js/access.js" in html
    response = order(client, shop)
    assert response.status_code == 403
    assert response.get_json()["code"] == "not_verified"


def test_an_open_cookie_never_counts_as_verified_when_the_check_is_on(app, client):
    shop = setup_cafe()                     # check ON
    value = grant_service.make_cookie_value(
        Grant(shop.rid, "open", "dev12345", grant_service.now_ts(), None))
    client.set_cookie("order_grant", value)
    assert order(client, shop).status_code == 403
    assert count(Order) == 0