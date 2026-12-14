"""Tests for the running bill, bill requests and the counter's request list."""
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import func

from app.extensions import db, socketio
from app.models import (
    BillRequest, Category, MenuItem, Order, Restaurant, RestaurantSettings,
    RestaurantTable, TableSession,
)
from app.services import bill_calc, running_bill_service
from app.utils.phone import clean_person_name, normalize_nepal_mobile

CAFE_IP, OTHER_IP = "203.0.113.10", "198.51.100.7"
PHONE, E164 = "9841234567", "+9779841234567"


# ------------------------------------------------------------------ helpers
def setup_cafe():
    settings = db.session.scalar(db.select(RestaurantSettings))
    settings.registered_ips = [CAFE_IP]
    cafe = db.session.scalar(db.select(Restaurant))
    t5 = RestaurantTable(restaurant_id=cafe.id, table_number="05")
    t6 = RestaurantTable(restaurant_id=cafe.id, table_number="06")
    category = Category(restaurant_id=cafe.id, name="Menu")
    db.session.add_all([t5, t6, category])
    db.session.flush()
    coffee = MenuItem(restaurant_id=cafe.id, category_id=category.id, name="Cold Coffee", price_paisa=20000)
    momo = MenuItem(restaurant_id=cafe.id, category_id=category.id, name="Chicken Momo", price_paisa=15000)
    pizza = MenuItem(restaurant_id=cafe.id, category_id=category.id, name="Pizza", price_paisa=55000)
    db.session.add_all([coffee, momo, pizza])
    db.session.commit()
    return SimpleNamespace(rid=cafe.id, token=t5.qr_token, token6=t6.qr_token,
                           coffee=coffee.id, momo=momo.id, pizza=pizza.id)


def phone(app, shop):
    client = app.test_client()
    assert client.post(f"/t/{shop.token}/access",
                       environ_base={"REMOTE_ADDR": CAFE_IP}).get_json()["ok"]
    return client


def order(client, token, item_id, qty=1):
    response = client.post(
        f"/t/{token}/orders",
        json={"items": [{"id": item_id, "qty": qty}], "idempotency_key": uuid.uuid4().hex},
        environ_base={"REMOTE_ADDR": OTHER_IP})
    assert response.status_code == 201
    return response


def get_bill(client, token):
    return client.get(f"/t/{token}/bill", environ_base={"REMOTE_ADDR": OTHER_IP})


def ask(client, token, name="Hari Gurung", phone_number=PHONE):
    return client.post(f"/t/{token}/bill-request", json={"name": name, "phone": phone_number},
                       environ_base={"REMOTE_ADDR": OTHER_IP})


def count(model):
    return db.session.scalar(db.select(func.count()).select_from(model))


def all_orders():
    db.session.expire_all()
    return db.session.scalars(db.select(Order).order_by(Order.id)).all()


def standard_table(app):
    """One phone orders coffee x2, momo x2 and pizza x1 (NPR 1,250) at table 05."""
    shop = setup_cafe()
    client = phone(app, shop)
    order(client, shop.token, shop.coffee, 2)
    order(client, shop.token, shop.momo, 2)
    order(client, shop.token, shop.pizza, 1)
    return shop, client


# ------------------------------------------------- phone and name (no web)
@pytest.mark.parametrize("raw", [
    "9841234567", "+9779841234567", "+977 9841234567", "9779841234567",
    "009779841234567", "  98 41-234 567 ", "(984) 123-4567", "9611234567", "9701234567",
])
def test_valid_nepal_mobiles_are_normalised(raw):
    assert normalize_nepal_mobile(raw) == "+977" + "".join(
        c for c in raw if c.isdigit())[-10:]


@pytest.mark.parametrize("raw", [
    "", "123", "984123456", "98412345678", "9441234567", "0141234567", "abcdefghij",
    "+9779", "+97798412345670", "+1 9841234567", None, 9841234567, "٩٨٤١٢٣٤٥٦٧",
])
def test_invalid_mobiles_are_refused(raw):
    with pytest.raises(ValueError):
        normalize_nepal_mobile(raw)


@pytest.mark.parametrize("raw,expected", [
    ("Hari Gurung", "Hari Gurung"), ("  Sita   Kumari  Sharma ", "Sita Kumari Sharma"),
    ("O'Brien-Smith Jr.", "O'Brien-Smith Jr."), ("\u0939\u0930\u093f \u0917\u0941\u0930\u0941\u0919", "\u0939\u0930\u093f \u0917\u0941\u0930\u0941\u0919"),
])
def test_valid_names_are_cleaned(raw, expected):
    assert clean_person_name(raw) == expected


@pytest.mark.parametrize("raw", ["", "  ", "A", "x" * 101, "Hari123", "<b>Hari</b>", "Hari\x00", None, 5])
def test_invalid_names_are_refused(raw):
    with pytest.raises(ValueError):
        clean_person_name(raw)


# ------------------------------------------------------------ the arithmetic
def test_example_bill_from_the_spec():
    t = bill_calc.calculate(125000, 1300, 0)
    assert (t["tax_paisa"], t["grand_total_paisa"]) == (16250, 141250)


def test_service_charge_comes_before_tax():
    t = bill_calc.calculate(125000, 1300, 1000)
    assert t["service_charge_paisa"] == 12500
    assert t["tax_paisa"] == 17875 and t["grand_total_paisa"] == 155375


def test_discount_is_clamped_and_applied_first():
    t = bill_calc.calculate(10000, 1300, 0, discount=2000)
    assert t["tax_paisa"] == 1040 and t["grand_total_paisa"] == 9040
    assert bill_calc.calculate(10000, 1300, 0, discount=99999)["grand_total_paisa"] == 0


def test_rounding_is_half_up():
    assert bill_calc.calculate(150, 1300, 0)["tax_paisa"] == 20      # 19.5 -> 20
    assert bill_calc.calculate(101, 1300, 0)["tax_paisa"] == 13      # 13.13 -> 13


@pytest.mark.parametrize("subtotal,tax,service,discount", [
    (0, 1300, 0, 0), (999, 1300, 1000, 100), (123457, 1350, 1000, 5000), (1, 1300, 1000, 0),
])
def test_totals_always_add_up(subtotal, tax, service, discount):
    t = bill_calc.calculate(subtotal, tax, service, discount)
    assert t["grand_total_paisa"] == (t["subtotal_paisa"] - t["discount_paisa"]
                                      + t["service_charge_paisa"] + t["tax_paisa"])


# ------------------------------------------------------------ the running bill
def test_bill_before_ordering_is_empty(app):
    shop = setup_cafe()
    client = phone(app, shop)
    data = get_bill(client, shop.token).get_json()
    assert data["ok"] is True and data["empty"] is True


def test_visitor_without_any_cookie_sees_nothing(app, client):
    shop, _ = standard_table(app)
    data = get_bill(client, shop.token).get_json()
    assert data["empty"] is True and "orders" not in data


def test_running_bill_matches_the_spec_example(app):
    shop, client = standard_table(app)
    data = get_bill(client, shop.token).get_json()
    assert data["empty"] is False and data["table"] == "05" and data["currency"] == "NPR"
    assert [o["number"] for o in data["orders"]] == [1, 2, 3]
    assert data["orders"][0]["items"][0] == {
        "name": "Cold Coffee", "qty": 2, "unit_price_paisa": 20000,
        "line_total_paisa": 40000, "note": ""}
    totals = data["totals"]
    assert totals["subtotal_paisa"] == 125000 and totals["tax_paisa"] == 16250
    assert totals["grand_total_paisa"] == 141250 and totals["tax_bp"] == 1300
    assert data["can_request"] is True and data["bill_request"] is None


def test_statuses_follow_the_orders_and_cancelled_orders_are_not_counted(app):
    shop, client = standard_table(app)
    first, second, _third = all_orders()
    first.status = "preparing"
    second.status = "cancelled"
    db.session.commit()
    data = get_bill(client, shop.token).get_json()
    assert data["orders"][0]["status_label"] == "Preparing"
    assert data["orders"][1]["status_label"] == "Cancelled" and data["orders"][1]["cancelled"]
    assert data["totals"]["subtotal_paisa"] == 40000 + 55000


def test_prices_on_the_bill_are_the_saved_ones(app):
    shop, client = standard_table(app)
    db.session.get(MenuItem, shop.coffee).price_paisa = 999900
    db.session.commit()
    assert get_bill(client, shop.token).get_json()["totals"]["subtotal_paisa"] == 125000


def test_everyone_who_ordered_shares_one_bill(app):
    shop, first = standard_table(app)
    second = phone(app, shop)
    assert get_bill(second, shop.token).get_json()["empty"] is True      # has not ordered yet
    order(second, shop.token, shop.momo, 1)
    data = get_bill(second, shop.token).get_json()
    assert len(data["orders"]) == 4 and data["totals"]["subtotal_paisa"] == 140000


def test_other_tables_are_separate_bills(app):
    shop, first = standard_table(app)
    second = phone(app, shop)
    order(second, shop.token6, shop.coffee, 1)
    on_six = get_bill(second, shop.token6).get_json()
    assert on_six["table"] == "06" and len(on_six["orders"]) == 1
    assert get_bill(first, shop.token6).get_json()["empty"] is True


def test_unknown_token_gives_json_404(client):
    response = client.get("/t/not-a-real-token/bill")
    assert response.status_code == 404 and response.get_json()["ok"] is False


# ------------------------------------------------------------ bill requests
def test_bill_request_saves_everything_and_moves_the_session_on(app):
    shop, client = standard_table(app)
    response = ask(client, shop.token, "  Hari   Gurung ", "+977 98-41234567")
    data = response.get_json()
    assert response.status_code == 201 and data["ok"] and data["created"]
    assert data["request_code"].startswith("BR-")

    db.session.expire_all()
    session = db.session.scalar(db.select(TableSession))
    assert session.session_status == "bill_requested"
    assert session.customer_name == "Hari Gurung" and session.customer_phone == E164
    assert session.bill_requested_at is not None
    row = db.session.scalar(db.select(BillRequest))
    assert row.status == "pending" and row.customer_phone == E164
    assert row.request_code == data["request_code"] and row.session_id == session.id


@pytest.mark.parametrize("name,number,field", [
    ("Hari Gurung", "12345", "phone"), ("Hari Gurung", "", "phone"),
    ("", PHONE, "name"), ("Hari123", PHONE, "name"), ("H", PHONE, "name"),
])
def test_invalid_details_are_refused_and_change_nothing(app, name, number, field):
    shop, client = standard_table(app)
    response = ask(client, shop.token, name, number)
    data = response.get_json()
    assert response.status_code == 400 and data["code"] == "invalid_details"
    assert field in data["errors"]
    assert count(BillRequest) == 0
    db.session.expire_all()
    assert db.session.scalar(db.select(TableSession)).session_status == "active"


def test_both_errors_are_reported_together(app):
    shop, client = standard_table(app)
    data = ask(client, shop.token, "", "abc").get_json()
    assert set(data["errors"]) == {"name", "phone"}


def test_asking_twice_gives_one_request(app):
    shop, client = standard_table(app)
    first = ask(client, shop.token).get_json()
    second = ask(client, shop.token, "Someone Else", "9801111111")
    assert second.status_code == 200 and second.get_json()["created"] is False
    assert second.get_json()["request_code"] == first["request_code"]
    assert count(BillRequest) == 1
    db.session.expire_all()
    assert db.session.scalar(db.select(TableSession)).customer_name == "Hari Gurung"


def test_a_lost_race_returns_the_winning_request_and_changes_nothing(app, monkeypatch):
    shop, client = standard_table(app)
    first = ask(client, shop.token).get_json()

    real = running_bill_service.find_request
    calls = []

    def blind_once(session_id):
        calls.append(1)
        return None if len(calls) == 1 else real(session_id)

    monkeypatch.setattr(running_bill_service, "find_request", blind_once)
    response = ask(client, shop.token, "Rival Tapper", "9801111111")
    assert response.status_code == 200 and response.get_json()["created"] is False
    assert response.get_json()["request_code"] == first["request_code"]
    assert len(calls) >= 2
    assert count(BillRequest) == 1
    db.session.expire_all()
    assert db.session.scalar(db.select(TableSession)).customer_name == "Hari Gurung"


def test_a_phone_that_never_ordered_cannot_request(app):
    shop, _ = standard_table(app)
    stranger = phone(app, shop)
    response = ask(stranger, shop.token)
    assert response.status_code == 403 and response.get_json()["code"] == "no_orders_from_device"
    assert count(BillRequest) == 0


def test_a_table_without_a_session_cannot_be_billed(app):
    shop = setup_cafe()
    assert ask(phone(app, shop), shop.token).status_code == 403


def test_nothing_to_bill_when_every_order_was_cancelled(app):
    shop = setup_cafe()
    client = phone(app, shop)
    order(client, shop.token, shop.coffee)
    all_orders()[0].status = "cancelled"
    db.session.commit()
    response = ask(client, shop.token)
    assert response.status_code == 409 and response.get_json()["code"] == "no_orders"
    assert count(BillRequest) == 0


def test_bill_shows_the_request_and_stops_offering_the_form(app):
    shop, client = standard_table(app)
    code = ask(client, shop.token).get_json()["request_code"]
    data = get_bill(client, shop.token).get_json()
    assert data["bill_request"] == {"code": code}
    assert data["can_request"] is False and data["session_status"] == "bill_requested"


def test_customers_never_see_names_or_phone_numbers(app):
    shop, first = standard_table(app)
    second = phone(app, shop)
    order(second, shop.token, shop.coffee)
    ask(first, shop.token)
    text = get_bill(second, shop.token).data.decode()
    assert "Hari" not in text and PHONE not in text and E164 not in text


def test_ordering_continues_after_the_bill_is_requested(app):
    shop, client = standard_table(app)
    ask(client, shop.token)
    order(client, shop.token, shop.coffee, 1)
    data = get_bill(client, shop.token).get_json()
    assert data["totals"]["subtotal_paisa"] == 145000 and len(data["orders"]) == 4


def test_bill_requests_are_rate_limited(app):
    shop, client = standard_table(app)
    codes = [ask(client, shop.token).status_code for _ in range(6)]
    assert codes == [201, 200, 200, 200, 200, 429]
    assert db.session.scalar(db.select(func.count()).select_from(BillRequest)) == 1


# ------------------------------------------------------------ the counter side
def test_request_nudges_the_counter_without_personal_data(app, client, login):
    shop, customer = standard_table(app)
    login("cashier")
    sio = socketio.test_client(app, flask_test_client=client)
    sio.get_received()
    ask(customer, shop.token)
    events = [e for e in sio.get_received() if e["name"] == "orders_changed"]
    assert len(events) == 1
    assert events[0]["args"][0] == {"kind": "bill_request", "order_id": None, "status": None}


def test_a_repeat_request_does_not_nudge_again(app, client, login):
    shop, customer = standard_table(app)
    login("cashier")
    ask(customer, shop.token)
    sio = socketio.test_client(app, flask_test_client=client)
    sio.get_received()
    ask(customer, shop.token)
    assert [e for e in sio.get_received() if e["name"] == "orders_changed"] == []


def test_counter_lists_pending_requests_for_staff(app, client, login):
    shop, customer = standard_table(app)
    code = ask(customer, shop.token).get_json()["request_code"]
    login("cashier")
    data = client.get("/counter/api/bill-requests").get_json()
    assert data["ok"] and data["currency"] == "NPR" and len(data["requests"]) == 1
    entry = data["requests"][0]
    assert entry["code"] == code and entry["table"] == "05"
    assert entry["name"] == "Hari Gurung" and entry["phone"] == E164
    assert entry["order_count"] == 3 and entry["estimated_total_paisa"] == 141250


def test_the_table_turns_to_bill_requested_on_the_board(app, client, login):
    shop, customer = standard_table(app)
    ask(customer, shop.token)
    login("cashier")
    tables = {t["number"]: t["state"] for t in client.get("/counter/api/board").get_json()["tables"]}
    assert tables["05"] == "bill_requested"


def test_other_restaurants_requests_are_never_listed(app, client, login):
    shop, customer = standard_table(app)
    ask(customer, shop.token)
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.flush()
    table = RestaurantTable(restaurant_id=other.id, table_number="99")
    db.session.add(table)
    db.session.flush()
    session = TableSession(restaurant_id=other.id, table_id=table.id, access_verified=True)
    db.session.add(session)
    db.session.flush()
    db.session.add(BillRequest(restaurant_id=other.id, session_id=session.id,
                               request_code="BR-OTHER", customer_name="Spy",
                               customer_phone="+9779800000000"))
    db.session.commit()
    login("admin")
    tables = [r["table"] for r in client.get("/counter/api/bill-requests").get_json()["requests"]]
    assert tables == ["05"]


def test_kitchen_and_visitors_cannot_see_bill_requests(client, login):
    assert client.get("/counter/api/bill-requests").status_code == 302
    login("kitchen")
    response = client.get("/counter/api/bill-requests")
    assert response.status_code == 403 and response.get_json()["ok"] is False


def test_pages_have_the_new_parts(app, client, login):
    shop, _ = standard_table(app)
    html = client.get(f"/t/{shop.token}", environ_base={"REMOTE_ADDR": OTHER_IP}).data.decode()
    assert 'id="bill-open"' in html and "js/mybill.js" in html
    assert f'data-url="/t/{shop.token}/bill"' in html
    assert f'data-request-url="/t/{shop.token}/bill-request"' in html
    login("cashier")
    assert 'id="bill-requests"' in client.get("/counter/").data.decode()
    assert 'id="bill-requests"' not in client.get("/counter/kitchen").data.decode()


def test_scripts_are_served_and_never_use_innerhtml(client):
    mybill = client.get("/static/js/mybill.js").data.decode()
    board = client.get("/static/js/bills_board.js").data.decode()
    assert "X-CSRFToken" in mybill and "bill-form" in mybill
    assert "bill-requests" in board
    assert "innerHTML" not in mybill and "innerHTML" not in board