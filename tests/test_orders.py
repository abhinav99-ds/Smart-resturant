"""Tests for table sessions and placing orders (server side)."""
import re
import uuid
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func

from app.extensions import db
from app.models import (
    Category, MenuItem, Order, OrderItem, OrderStatusHistory, Restaurant,
    RestaurantSettings, RestaurantTable, TableSession, utcnow,
)
from app.services import order_service, session_service
from app.services.order_service import OrderError, OrderLine, clean_key, parse_lines
from app.utils.timefmt import nepal_today

CAFE_IP, OTHER_IP = "203.0.113.10", "198.51.100.7"


# ------------------------------------------------------------------ helpers
def setup_cafe(**settings_overrides):
    """A cafe with two tables and three menu items. Cafe Wi-Fi is registered."""
    settings = db.session.scalar(db.select(RestaurantSettings))
    settings.registered_ips = [CAFE_IP]
    for key, value in settings_overrides.items():
        setattr(settings, key, value)
    cafe = db.session.scalar(db.select(Restaurant))
    t5 = RestaurantTable(restaurant_id=cafe.id, table_number="05")
    t6 = RestaurantTable(restaurant_id=cafe.id, table_number="06")
    category = Category(restaurant_id=cafe.id, name="Menu")
    db.session.add_all([t5, t6, category])
    db.session.flush()
    coffee = MenuItem(restaurant_id=cafe.id, category_id=category.id,
                      name="Cold Coffee", price_paisa=20000)
    momo = MenuItem(restaurant_id=cafe.id, category_id=category.id,
                    name="Chicken Momo", price_paisa=15000)
    pizza = MenuItem(restaurant_id=cafe.id, category_id=category.id,
                     name="Pizza", price_paisa=55000)
    db.session.add_all([coffee, momo, pizza])
    db.session.commit()
    return SimpleNamespace(
        rid=cafe.id, token=t5.qr_token, token6=t6.qr_token, table_id=t5.id,
        category_id=category.id, coffee=coffee.id, momo=momo.id, pizza=pizza.id)


def verify(client, token, ip=CAFE_IP):
    response = client.post(f"/t/{token}/access", environ_base={"REMOTE_ADDR": ip})
    assert response.get_json()["ok"] is True


def raw_order(client, token, payload, ip=OTHER_IP):
    return client.post(f"/t/{token}/orders", json=payload, environ_base={"REMOTE_ADDR": ip})


def line(item_id, qty=1, note=""):
    return {"id": item_id, "qty": qty, "note": note}


def order(client, token, items, key=None, ip=OTHER_IP):
    return raw_order(client, token,
                     {"items": items, "idempotency_key": key or uuid.uuid4().hex}, ip)


def count(model):
    return db.session.scalar(db.select(func.count()).select_from(model))


def all_of(model, *order_by):
    db.session.expire_all()
    return db.session.scalars(db.select(model).order_by(*order_by)).all()


# ----------------------------------------------- reading the cart (no web)
def test_good_lines_are_cleaned():
    lines = parse_lines([{"id": "7", "qty": 2, "note": "  extra   spicy \n"}, {"id": 8, "qty": 1}])
    assert lines == [OrderLine(7, 2, "extra spicy"), OrderLine(8, 1, None)]


def test_control_characters_are_removed_from_notes():
    assert parse_lines([{"id": 1, "qty": 1, "note": "a\x00b\x07c"}])[0].note == "a b c"


@pytest.mark.parametrize("raw", [None, [], "x", {}, [1], ["a"], [None]])
def test_unreadable_carts_are_refused(raw):
    with pytest.raises(OrderError):
        parse_lines(raw)


@pytest.mark.parametrize("entry", [
    {"id": 1, "qty": 0}, {"id": 1, "qty": 21}, {"id": 1, "qty": "2"},
    {"id": 1, "qty": 1.5}, {"id": 1, "qty": True}, {"id": 1},
    {"id": "abc", "qty": 1}, {"id": None, "qty": 1}, {"id": 0, "qty": 1},
    {"id": -3, "qty": 1}, {"id": True, "qty": 1}, {"id": "١٢", "qty": 1},
    {"id": 1, "qty": 1, "note": 5}, {"id": 1, "qty": 1, "note": "x" * 256},
])
def test_bad_lines_are_refused(entry):
    with pytest.raises(OrderError):
        parse_lines([entry])


def test_duplicate_items_are_refused():
    with pytest.raises(OrderError) as caught:
        parse_lines([{"id": 1, "qty": 1}, {"id": "1", "qty": 2}])
    assert caught.value.code == "duplicate_item"


def test_too_many_lines_are_refused():
    with pytest.raises(OrderError) as caught:
        parse_lines([{"id": n, "qty": 1} for n in range(1, 32)])
    assert caught.value.code == "too_many_items"


def test_thirty_lines_are_fine():
    assert len(parse_lines([{"id": n, "qty": 1} for n in range(1, 31)])) == 30


@pytest.mark.parametrize("key", [None, "", "short", "has space in it", "bad/char/chars", 12345678, "x" * 101])
def test_bad_keys_are_refused(key):
    with pytest.raises(OrderError):
        clean_key(key)


def test_good_key_is_accepted():
    assert clean_key("abc12345-XYZ_67") == "abc12345-XYZ_67"


def test_nepal_today_follows_nepal_time():
    before_midnight = datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)   # 11:45 PM in Nepal
    after_midnight = datetime(2026, 12, 3, 18, 30, tzinfo=timezone.utc)   # 12:15 AM in Nepal
    assert nepal_today(before_midnight) == date(2026, 12, 3)
    assert nepal_today(after_midnight) == date(2026, 12, 4)


# --------------------------------------------------------- who may order
def test_order_needs_a_verified_phone(client):
    shop = setup_cafe()
    response = order(client, shop.token, [line(shop.coffee)])
    data = response.get_json()
    assert response.status_code == 403
    assert data["ok"] is False and data["code"] == "not_verified"
    assert count(Order) == 0 and count(TableSession) == 0


def test_order_needs_the_pin_when_enabled(client):
    shop = setup_cafe(daily_pin_enabled=True)
    verify(client, shop.token)                       # location passes, PIN not entered
    response = order(client, shop.token, [line(shop.coffee)])
    data = response.get_json()
    assert response.status_code == 403 and data["state"] == "needs_pin"
    assert count(Order) == 0


def test_order_refused_after_ordering_is_switched_off(client):
    shop = setup_cafe()
    verify(client, shop.token)
    db.session.scalar(db.select(RestaurantSettings)).ordering_enabled = False
    db.session.commit()
    response = order(client, shop.token, [line(shop.coffee)])
    assert response.status_code == 403 and count(Order) == 0


def test_forged_cookie_cannot_order(client):
    shop = setup_cafe()
    client.set_cookie("order_grant", "garbage")
    assert order(client, shop.token, [line(shop.coffee)]).status_code == 403


def test_unknown_and_inactive_tables_cannot_take_orders(client):
    shop = setup_cafe()
    verify(client, shop.token)
    assert order(client, "not-a-real-token", [line(shop.coffee)]).status_code == 404
    db.session.get(RestaurantTable, shop.table_id).is_active = False
    db.session.commit()
    response = order(client, shop.token, [line(shop.coffee)])
    assert response.status_code == 404 and response.get_json()["ok"] is False


# ------------------------------------------------------- a normal order
def test_order_is_saved_with_prices_from_the_database(client):
    shop = setup_cafe()
    verify(client, shop.token)
    response = order(client, shop.token, [line(shop.coffee, 2, "less sugar")])
    data = response.get_json()
    assert response.status_code == 201
    assert data["ok"] is True and data["replayed"] is False and data["table"] == "05"

    placed = data["order"]
    assert placed["number"] == 1 and placed["status"] == "received"
    assert placed["total_paisa"] == 40000
    assert placed["items"] == [{
        "name": "Cold Coffee", "qty": 2, "unit_price_paisa": 20000,
        "line_total_paisa": 40000, "note": "less sugar"}]

    session = all_of(TableSession)[0]
    assert session.session_status == "active"
    assert session.access_verified is True and session.verification_method == "wifi"
    assert session.last_order_at is not None


def test_prices_and_other_fields_sent_by_the_browser_are_ignored(client):
    shop = setup_cafe()
    verify(client, shop.token)
    payload = {
        "items": [{"id": shop.coffee, "qty": 1, "price_paisa": 1,
                   "unit_price_paisa": 1, "line_total_paisa": 1}],
        "idempotency_key": uuid.uuid4().hex,
        "total_paisa": 1, "table_id": 999, "table": "99", "status": "served",
    }
    data = raw_order(client, shop.token, payload).get_json()
    assert data["order"]["total_paisa"] == 20000
    placed = all_of(Order)[0]
    assert placed.status == "received"
    assert placed.session.table_id == shop.table_id


def test_ids_sent_as_text_are_accepted(client):
    shop = setup_cafe()
    verify(client, shop.token)
    response = order(client, shop.token, [line(str(shop.coffee), 1)])
    assert response.status_code == 201


def test_notes_are_cleaned_and_saved(client):
    shop = setup_cafe()
    verify(client, shop.token)
    order(client, shop.token, [line(shop.coffee, 1, "  no   ice \n please ")])
    assert all_of(OrderItem)[0].special_instructions == "no ice please"


def test_order_records_how_it_was_authorised_and_by_which_device(client):
    shop = setup_cafe()
    verify(client, shop.token)
    order(client, shop.token, [line(shop.coffee)])
    placed = all_of(Order)[0]
    assert placed.verification_method == "wifi"
    assert placed.device_id and len(placed.device_id) == 16


def test_status_history_starts_with_received(client):
    shop = setup_cafe()
    verify(client, shop.token)
    order(client, shop.token, [line(shop.coffee)])
    rows = all_of(OrderStatusHistory)
    assert len(rows) == 1
    assert rows[0].old_status is None and rows[0].new_status == "received"
    assert rows[0].changed_by_user_id is None


def test_old_orders_keep_their_price_when_the_menu_changes(client):
    shop = setup_cafe()
    verify(client, shop.token)
    order(client, shop.token, [line(shop.coffee, 2)])
    db.session.get(MenuItem, shop.coffee).price_paisa = 99900
    db.session.commit()
    assert all_of(OrderItem)[0].unit_price_paisa == 20000
    order(client, shop.token, [line(shop.coffee, 1)])
    assert all_of(OrderItem, OrderItem.id)[1].unit_price_paisa == 99900


# --------------------------------------------- sessions (your scenarios 7-9, 17)
def test_several_orders_share_one_session_and_one_running_total(client):
    shop = setup_cafe()
    verify(client, shop.token)
    order(client, shop.token, [line(shop.coffee, 2)])      # drinks first
    order(client, shop.token, [line(shop.momo, 2)])        # food later
    order(client, shop.token, [line(shop.pizza, 1)])       # then more

    assert count(TableSession) == 1
    orders = all_of(Order, Order.id)
    assert [o.order_number for o in orders] == [1, 2, 3]
    assert len({o.session_id for o in orders}) == 1
    total = db.session.scalar(db.select(func.sum(OrderItem.line_total_paisa)))
    assert total == 125000                                  # NPR 1,250


def test_two_phones_at_the_same_table_share_one_session(app, client):
    shop = setup_cafe()
    second_phone = app.test_client()
    verify(client, shop.token)
    verify(second_phone, shop.token)
    assert order(client, shop.token, [line(shop.coffee)]).status_code == 201
    assert order(second_phone, shop.token, [line(shop.momo)]).status_code == 201

    assert count(TableSession) == 1
    orders = all_of(Order, Order.id)
    assert len({o.session_id for o in orders}) == 1
    assert len({o.device_id for o in orders}) == 2          # two different phones


def test_different_tables_get_different_sessions(client):
    shop = setup_cafe()
    verify(client, shop.token)
    order(client, shop.token, [line(shop.coffee)])
    order(client, shop.token6, [line(shop.coffee)])
    sessions = all_of(TableSession)
    assert len(sessions) == 2 and len({s.table_id for s in sessions}) == 2


def test_new_customer_gets_a_new_session_after_the_old_one_closes(app, client):
    shop = setup_cafe()
    next_customer = app.test_client()
    verify(client, shop.token)
    verify(next_customer, shop.token)
    order(client, shop.token, [line(shop.coffee)])

    first = all_of(TableSession)[0]
    first.session_status, first.closed_at = "closed", utcnow()
    db.session.commit()

    assert order(next_customer, shop.token, [line(shop.momo)]).status_code == 201
    sessions = all_of(TableSession, TableSession.id)
    assert len(sessions) == 2
    assert [s.session_status for s in sessions] == ["closed", "active"]
    orders = all_of(Order, Order.id)
    assert orders[0].session_id != orders[1].session_id


def test_bill_requested_session_still_accepts_orders(client):
    shop = setup_cafe()
    verify(client, shop.token)
    order(client, shop.token, [line(shop.coffee)])
    all_of(TableSession)[0].session_status = "bill_requested"
    db.session.commit()
    assert order(client, shop.token, [line(shop.momo)]).status_code == 201
    assert count(TableSession) == 1 and count(Order) == 2


def test_session_being_finalised_refuses_new_orders(client):
    shop = setup_cafe()
    verify(client, shop.token)
    order(client, shop.token, [line(shop.coffee)])
    all_of(TableSession)[0].session_status = "payment_pending"
    db.session.commit()
    response = order(client, shop.token, [line(shop.momo)])
    assert response.status_code == 409
    assert response.get_json()["code"] == "bill_finalising"
    assert count(Order) == 1


# ------------------------------------------- refusing bad or unavailable items
def test_unavailable_item_refuses_the_whole_order_and_leaves_nothing_behind(client):
    shop = setup_cafe()
    verify(client, shop.token)
    db.session.get(MenuItem, shop.pizza).is_available = False
    db.session.commit()
    response = order(client, shop.token, [line(shop.coffee), line(shop.pizza)])
    data = response.get_json()
    assert response.status_code == 409
    assert data["code"] == "items_unavailable" and data["unavailable_ids"] == [shop.pizza]
    assert count(Order) == 0 and count(OrderItem) == 0 and count(TableSession) == 0


def test_hidden_deleted_and_foreign_items_cannot_be_ordered(client):
    shop = setup_cafe()
    verify(client, shop.token)

    hidden_category = Category(restaurant_id=shop.rid, name="Secret", is_active=False)
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add_all([hidden_category, other])
    db.session.flush()
    foreign_category = Category(restaurant_id=other.id, name="Rival")
    db.session.add(foreign_category)
    db.session.flush()
    hidden = MenuItem(restaurant_id=shop.rid, category_id=hidden_category.id,
                      name="Hidden", price_paisa=100)
    deleted = MenuItem(restaurant_id=shop.rid, category_id=shop.category_id,
                       name="Deleted", price_paisa=100, is_deleted=True)
    foreign = MenuItem(restaurant_id=other.id, category_id=foreign_category.id,
                       name="Foreign", price_paisa=100)
    db.session.add_all([hidden, deleted, foreign])
    db.session.commit()

    for bad_id in (hidden.id, deleted.id, foreign.id):
        response = order(client, shop.token, [line(bad_id)])
        assert response.status_code == 409
        assert response.get_json()["unavailable_ids"] == [bad_id]
    assert count(Order) == 0 and count(TableSession) == 0


@pytest.mark.parametrize("items", [[], None, "x", [{"id": 1, "qty": 0}]])
def test_bad_carts_are_refused_over_http(client, items):
    shop = setup_cafe()
    verify(client, shop.token)
    response = order(client, shop.token, items)
    assert response.status_code == 400 and response.get_json()["ok"] is False
    assert count(Order) == 0 and count(TableSession) == 0


@pytest.mark.parametrize("key", [None, "", "short", "has space in it"])
def test_bad_keys_are_refused_over_http(client, key):
    shop = setup_cafe()
    verify(client, shop.token)
    payload = {"items": [line(shop.coffee)]}
    if key is not None:
        payload["idempotency_key"] = key
    response = raw_order(client, shop.token, payload)
    assert response.status_code == 400 and response.get_json()["code"] == "bad_key"
    assert count(Order) == 0


# ----------------------------------------------------- duplicate protection
def test_double_tap_creates_only_one_order(client):
    shop = setup_cafe()
    verify(client, shop.token)
    key = uuid.uuid4().hex
    first = order(client, shop.token, [line(shop.coffee, 2)], key=key)
    second = order(client, shop.token, [line(shop.coffee, 2)], key=key)

    assert first.status_code == 201 and first.get_json()["replayed"] is False
    assert second.status_code == 200 and second.get_json()["replayed"] is True
    assert second.get_json()["order"] == first.get_json()["order"]
    assert count(Order) == 1 and count(OrderItem) == 1


def test_stored_key_is_scoped_to_the_restaurant(client):
    shop = setup_cafe()
    verify(client, shop.token)
    key = uuid.uuid4().hex
    order(client, shop.token, [line(shop.coffee)], key=key)
    assert all_of(Order)[0].idempotency_key == f"{shop.rid}:{key}"


def test_another_phone_cannot_reuse_someone_elses_key(app, client):
    shop = setup_cafe()
    thief = app.test_client()
    verify(client, shop.token)
    verify(thief, shop.token)
    key = uuid.uuid4().hex
    order(client, shop.token, [line(shop.coffee)], key=key)

    response = order(thief, shop.token, [line(shop.momo)], key=key)
    assert response.status_code == 409 and response.get_json()["code"] == "key_conflict"
    assert count(Order) == 1


# ---------------------------------- races (your scenario 19, tested on purpose)
def test_order_number_collision_is_retried(client, monkeypatch):
    shop = setup_cafe()
    verify(client, shop.token)
    assert order(client, shop.token, [line(shop.coffee)]).get_json()["order"]["number"] == 1

    real = order_service.next_order_number
    calls = []

    def stale_number(restaurant_id, day):
        calls.append(1)
        return 1 if len(calls) == 1 else real(restaurant_id, day)   # first guess is already taken

    monkeypatch.setattr(order_service, "next_order_number", stale_number)
    response = order(client, shop.token, [line(shop.momo)])

    assert response.status_code == 201
    assert response.get_json()["order"]["number"] == 2
    assert len(calls) == 2                                          # it really did retry
    assert count(Order) == 2 and count(TableSession) == 1


def test_simultaneous_first_orders_still_make_only_one_session(client, monkeypatch):
    shop = setup_cafe()
    verify(client, shop.token)
    order(client, shop.token, [line(shop.coffee)])                  # the session now exists

    real = session_service.find_open_session
    calls = []

    def blind_the_first_time(table_id):
        calls.append(1)
        return None if len(calls) == 1 else real(table_id)          # pretends the table is free

    monkeypatch.setattr(session_service, "find_open_session", blind_the_first_time)
    response = order(client, shop.token, [line(shop.momo)])

    assert response.status_code == 201
    assert len(calls) == 2                      # the database refused the duplicate, then retried
    assert count(TableSession) == 1             # the database rule held
    assert count(Order) == 2
    assert len({o.session_id for o in all_of(Order)}) == 1


def test_order_numbers_restart_each_day(client, monkeypatch):
    shop = setup_cafe()
    verify(client, shop.token)
    days = iter([date(2026, 12, 1), date(2026, 12, 2)])
    monkeypatch.setattr(order_service, "nepal_today", lambda: next(days))
    first = order(client, shop.token, [line(shop.coffee)]).get_json()["order"]["number"]
    second = order(client, shop.token, [line(shop.coffee)]).get_json()["order"]["number"]
    assert (first, second) == (1, 1)
    assert [o.order_date for o in all_of(Order, Order.id)] == [date(2026, 12, 1), date(2026, 12, 2)]


# ------------------------------------------------------ CSRF and rate limit
def test_order_without_csrf_header_is_refused_and_with_it_accepted(app, client):
    shop = setup_cafe()
    verify(client, shop.token)
    app.config["WTF_CSRF_ENABLED"] = True

    refused = order(client, shop.token, [line(shop.coffee)])
    assert refused.status_code == 400 and refused.get_json()["ok"] is False
    assert count(Order) == 0

    page = client.get(f"/t/{shop.token}", environ_base={"REMOTE_ADDR": OTHER_IP})
    csrf = re.search(rb'name="csrf-token" content="([^"]+)"', page.data).group(1).decode()
    accepted = client.post(
        f"/t/{shop.token}/orders",
        json={"items": [line(shop.coffee)], "idempotency_key": uuid.uuid4().hex},
        headers={"X-CSRFToken": csrf}, environ_base={"REMOTE_ADDR": OTHER_IP})
    assert accepted.status_code == 201


def test_one_phone_is_limited_to_ten_orders_a_minute(client):
    shop = setup_cafe()
    verify(client, shop.token)
    codes = [order(client, shop.token, []).status_code for _ in range(11)]
    assert codes[:10] == [400] * 10
    assert codes[10] == 429