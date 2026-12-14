"""Tests for receipts (staff and customer) and the customer's final bill view."""
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import (
    Bill, Category, MenuItem, Order, Restaurant, RestaurantSettings,
    RestaurantTable, TableSession, utcnow,
)
from app.utils.phone import mask_phone

CAFE_IP, OTHER_IP = "203.0.113.10", "198.51.100.7"
PHONE, E164 = "9841234567", "+9779841234567"
MASKED = "+977 98*****567"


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


def phone(app, shop, token=None):
    client = app.test_client()
    response = client.post(f"/t/{token or shop.token}/access",
                           environ_base={"REMOTE_ADDR": CAFE_IP})
    assert response.get_json()["ok"]
    return client


def order(client, token, item_id, qty=1):
    response = client.post(
        f"/t/{token}/orders",
        json={"items": [{"id": item_id, "qty": qty}], "idempotency_key": uuid.uuid4().hex},
        environ_base={"REMOTE_ADDR": OTHER_IP})
    assert response.status_code == 201


def bill_json(customer, token):
    return customer.get(f"/t/{token}/bill", environ_base={"REMOTE_ADDR": OTHER_IP}).get_json()


def receipt_page(customer, token):
    return customer.get(f"/t/{token}/receipt", environ_base={"REMOTE_ADDR": OTHER_IP})


def request_bill(customer, token):
    return customer.post(f"/t/{token}/bill-request",
                         json={"name": "Hari Gurung", "phone": PHONE},
                         environ_base={"REMOTE_ADDR": OTHER_IP})


def serve_all():
    db.session.execute(db.update(Order).values(status="served"))
    db.session.commit()


def last_session_id():
    return db.session.scalar(db.select(TableSession.id).order_by(TableSession.id.desc()))


def ready_table(app, shop, token=None):
    """Coffee x2 + momo x2 + pizza x1 = NPR 1,250 (total NPR 1,412.50), bill requested, all served."""
    token = token or shop.token
    customer = phone(app, shop, token)
    order(customer, token, shop.coffee, 2)
    order(customer, token, shop.momo, 2)
    order(customer, token, shop.pizza, 1)
    assert request_bill(customer, token).status_code == 201
    serve_all()
    return customer


def finalize(client, sid, kind="none", value="", reason=""):
    return client.post(f"/counter/sessions/{sid}/finalize",
                       data={"discount_kind": kind, "discount_value": value,
                             "discount_reason": reason})


def pay(client, sid, method="cash", amount="1412.50", reference=""):
    return client.post(f"/counter/sessions/{sid}/payments",
                       data={"method": method, "amount": amount, "reference": reference})


def close(client, sid):
    return client.post(f"/counter/sessions/{sid}/close")


def bill_of(sid):
    db.session.expire_all()
    return db.session.scalar(db.select(Bill).where(Bill.session_id == sid))


def staff_receipt(client, sid):
    return client.get(f"/counter/sessions/{sid}/receipt")


# --------------------------------------------------------- masking (no web)
@pytest.mark.parametrize("value,expected", [
    (E164, MASKED), (None, "-"), ("", "-"), (PHONE, "-"), ("+97798412345", "-"),
])
def test_phone_masking(value, expected):
    assert mask_phone(value) == expected


# ------------------------------------------------------------ staff receipt
def test_staff_receipt_has_everything_after_full_payment(app, client, login):
    shop = setup_cafe()
    ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    finalize(client, sid)
    pay(client, sid, "cash", "1412.50")
    number = bill_of(sid).bill_number
    page = staff_receipt(client, sid)
    html = page.data.decode()
    assert page.status_code == 200
    for text in ("Test Cafe", number, f"#{sid}", "Hari Gurung", E164, "Cold Coffee",
                 "Chicken Momo", "Pizza", "NPR 1,250", "Tax (13%)", "NPR 162.50",
                 "NPR 1,412.50", "Cash", "PAID"):
        assert text in html, text
    assert "UNPAID" not in html and "PARTLY" not in html
    assert "window.print()" in html and "no-print" in html


def test_receipt_merges_the_same_item_from_different_orders(app, client, login):
    shop = setup_cafe()
    customer = phone(app, shop)
    order(customer, shop.token, shop.coffee, 2)
    order(customer, shop.token, shop.coffee, 1)
    serve_all()
    sid = last_session_id()
    login("cashier")
    finalize(client, sid)
    html = staff_receipt(client, sid).data.decode()
    assert "3 &times; NPR 200" in html and html.count("Cold Coffee") == 1


def test_receipt_shows_the_discount_but_not_the_reason(app, client, login):
    shop = setup_cafe()
    ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    finalize(client, sid, "percent", "10", "Regular customer")
    html = staff_receipt(client, sid).data.decode()
    assert "-NPR 125" in html and "NPR 1,271.25" in html
    assert "Regular customer" not in html


def test_split_payments_are_listed_with_references(app, client, login):
    shop = setup_cafe()
    ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    finalize(client, sid)
    pay(client, sid, "cash", "500")
    pay(client, sid, "esewa", "912.50", "Txn 42")
    html = staff_receipt(client, sid).data.decode()
    assert "Cash + eSewa" in html and "Ref: Txn 42" in html and "PAID" in html


def test_unpaid_and_partly_paid_receipts_say_so(app, client, login):
    shop = setup_cafe()
    ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    finalize(client, sid)
    unpaid = staff_receipt(client, sid).data.decode()
    assert "UNPAID" in unpaid and "Balance due" in unpaid
    pay(client, sid, "cash", "500")
    partly = staff_receipt(client, sid).data.decode()
    assert "PARTLY PAID" in partly and "NPR 912.50" in partly


def test_a_free_bill_says_no_payment_needed(app, client, login):
    shop = setup_cafe()
    ready_table(app, shop)
    sid = last_session_id()
    login("admin")
    finalize(client, sid, "percent", "100", "Complimentary")
    html = staff_receipt(client, sid).data.decode()
    assert "No payment needed" in html and "PAID" in html and "UNPAID" not in html


def test_the_logo_is_shown_when_the_cafe_has_one(app, client, login):
    shop = setup_cafe()
    ready_table(app, shop)
    sid = last_session_id()
    db.session.scalar(db.select(Restaurant)).logo_path = "logo/cafe.png"
    db.session.commit()
    login("cashier")
    finalize(client, sid)
    assert "uploads/logo/cafe.png" in staff_receipt(client, sid).data.decode()


def test_no_receipt_before_finalising_or_after_voiding(app, client, login):
    shop = setup_cafe()
    ready_table(app, shop)
    sid = last_session_id()
    login("admin")
    early = staff_receipt(client, sid)
    assert early.status_code == 302 and f"/counter/sessions/{sid}" in early.headers["Location"]
    finalize(client, sid)
    client.post(f"/counter/sessions/{sid}/void", data={"reason": "Customer left"})
    assert staff_receipt(client, sid).status_code == 302


def test_the_bill_page_offers_printing_only_for_a_finalised_bill(app, client, login):
    shop = setup_cafe()
    ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    link = f"/counter/sessions/{sid}/receipt"
    assert link not in client.get(f"/counter/sessions/{sid}").data.decode()
    finalize(client, sid)
    html = client.get(f"/counter/sessions/{sid}").data.decode()
    assert link in html and "Print receipt" in html


def test_kitchen_and_visitors_cannot_open_receipts(app, client, login):
    shop = setup_cafe()
    ready_table(app, shop)
    sid = last_session_id()
    assert staff_receipt(client, sid).status_code == 302
    login("kitchen")
    assert staff_receipt(client, sid).status_code == 403


def test_cannot_open_another_restaurants_receipt(client, login):
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.flush()
    table = RestaurantTable(restaurant_id=other.id, table_number="99")
    db.session.add(table)
    db.session.flush()
    session = TableSession(restaurant_id=other.id, table_id=table.id, access_verified=True)
    db.session.add(session)
    db.session.commit()
    login("admin")
    assert staff_receipt(client, session.id).status_code == 404


def test_receipt_stylesheet_has_the_thermal_print_rules(client):
    css = client.get("/static/css/receipt.css").data.decode()
    assert "80mm" in css and "@media print" in css and ".no-print" in css


# --------------------------------------------------- the customer's final bill
def test_before_finalising_the_customer_sees_an_estimate(app):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    data = bill_json(customer, shop.token)
    assert data["final_bill"] is None and data["receipt_url"] is None
    assert data["totals"]["grand_total_paisa"] == 141250


def test_after_finalising_the_customer_sees_the_frozen_bill(app, client, login):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    finalize(client, sid)
    data = bill_json(customer, shop.token)
    final = data["final_bill"]
    assert final["number"] == bill_of(sid).bill_number
    assert final["status"] == "finalized" and final["paid_paisa"] == 0
    assert final["due_paisa"] == 141250 and final["payments"] == []
    assert data["totals"]["grand_total_paisa"] == 141250
    assert data["receipt_url"] == f"/t/{shop.token}/receipt"
    assert data["can_request"] is False


def test_the_customer_sees_the_discount_but_no_reason_or_staff_name(app, client, login):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    finalize(client, sid, "percent", "10", "Regular customer")
    raw = customer.get(f"/t/{shop.token}/bill", environ_base={"REMOTE_ADDR": OTHER_IP})
    data = raw.get_json()
    assert data["totals"]["discount_paisa"] == 12500
    assert data["totals"]["grand_total_paisa"] == 127125
    text = raw.data.decode()
    assert "Regular customer" not in text and "Test Cashier" not in text


def test_payments_show_up_on_the_customer_phone(app, client, login):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    finalize(client, sid)
    pay(client, sid, "cash", "500")
    part = bill_json(customer, shop.token)["final_bill"]
    assert part["status"] == "finalized" and part["paid_paisa"] == 50000
    assert part["due_paisa"] == 91250
    assert part["payments"] == [{"method": "Cash", "amount_paisa": 50000}]
    pay(client, sid, "esewa", "912.50")
    done = bill_json(customer, shop.token)["final_bill"]
    assert done["status"] == "paid" and done["due_paisa"] == 0
    assert [p["method"] for p in done["payments"]] == ["Cash", "eSewa"]


def test_a_bill_request_is_refused_once_the_bill_is_finalised(app, client, login):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    login("cashier")
    finalize(client, last_session_id())
    response = request_bill(customer, shop.token)
    assert response.status_code == 409 and response.get_json()["code"] == "not_open"


# ------------------------------------------------------- the customer receipt
def test_customer_receipt_masks_the_phone_and_is_not_cached(app, client, login):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    finalize(client, sid)
    pay(client, sid)
    page = receipt_page(customer, shop.token)
    html = page.data.decode()
    assert page.status_code == 200
    assert bill_of(sid).bill_number in html and "Hari Gurung" in html
    assert MASKED in html and PHONE not in html
    assert "PAID" in html and "NPR 1,412.50" in html
    assert page.headers["Cache-Control"] == "no-store"
    assert f"/t/{shop.token}" in html           # the back link


def test_staff_see_the_full_phone_but_the_customer_does_not(app, client, login):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    finalize(client, sid)
    assert E164 in staff_receipt(client, sid).data.decode()
    assert E164 not in receipt_page(customer, shop.token).data.decode()


def test_receipt_is_not_ready_before_finalising(app):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    page = receipt_page(customer, shop.token)
    assert page.status_code == 404 and b"Receipt not ready" in page.data


def test_strangers_cannot_open_a_receipt(app, client, login):
    shop = setup_cafe()
    ready_table(app, shop)
    login("cashier")
    finalize(client, last_session_id())
    never_ordered = phone(app, shop)
    no_cookie = app.test_client()
    other_table = phone(app, shop, shop.token6)
    for visitor in (never_ordered, no_cookie, other_table):
        assert receipt_page(visitor, shop.token).status_code == 404
    assert receipt_page(no_cookie, "not-a-real-token").status_code == 404


def test_the_receipt_of_another_table_is_not_visible(app, client, login):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    login("cashier")
    finalize(client, last_session_id())
    assert receipt_page(customer, shop.token6).status_code == 404


# -------------------------------------------------------- after the table closes
def close_paid_table(client, sid):
    finalize(client, sid)
    pay(client, sid)
    close(client, sid)
    db.session.expire_all()
    assert db.session.get(TableSession, sid).session_status == "closed"


def test_the_customer_can_still_see_the_bill_after_the_table_closes(app, client, login):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    close_paid_table(client, sid)
    data = bill_json(customer, shop.token)
    assert data["empty"] is False and data["session_status"] == "closed"
    assert data["final_bill"]["status"] == "paid" and data["can_request"] is False
    assert receipt_page(customer, shop.token).status_code == 200


def test_the_closed_bill_disappears_after_six_hours(app, client, login):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    close_paid_table(client, sid)
    db.session.get(TableSession, sid).closed_at = utcnow() - timedelta(hours=7)
    db.session.commit()
    assert bill_json(customer, shop.token)["empty"] is True
    assert receipt_page(customer, shop.token).status_code == 404


def test_a_new_customer_never_sees_the_previous_customers_bill(app, client, login):
    shop = setup_cafe()
    first = ready_table(app, shop)
    sid = last_session_id()
    login("cashier")
    close_paid_table(client, sid)

    newcomer = phone(app, shop)
    order(newcomer, shop.token, shop.coffee, 1)
    fresh = bill_json(newcomer, shop.token)
    assert fresh["empty"] is False and len(fresh["orders"]) == 1
    assert fresh["final_bill"] is None
    assert receipt_page(newcomer, shop.token).status_code == 404

    mine = bill_json(first, shop.token)
    assert len(mine["orders"]) == 3 and mine["final_bill"]["status"] == "paid"
    assert receipt_page(first, shop.token).status_code == 200


def test_closing_leaves_a_voided_table_with_no_receipt(app, client, login):
    shop = setup_cafe()
    customer = ready_table(app, shop)
    sid = last_session_id()
    login("admin")
    finalize(client, sid)
    client.post(f"/counter/sessions/{sid}/void", data={"reason": "Left without paying"})
    assert bill_json(customer, shop.token)["empty"] is True
    assert receipt_page(customer, shop.token).status_code == 404


# ------------------------------------------------------------------- scripts
def test_the_bill_script_shows_the_final_bill_and_is_safe(client):
    script = client.get("/static/js/mybill.js").data.decode()
    for text in ("final_bill", "receipt_url", "View receipt", "Balance due", "PAID"):
        assert text in script, text
    assert "innerHTML" not in script