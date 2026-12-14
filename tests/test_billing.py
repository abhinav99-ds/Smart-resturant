"""Tests for staff billing: discounts, finalising, payments, reopening, closing, voiding."""
import re
import uuid
from datetime import date
from types import SimpleNamespace

import pytest
from sqlalchemy import func
from sqlalchemy.orm.attributes import set_committed_value

from app.extensions import db
from app.models import (
    AuditLog, Bill, BillRequest, Category, MenuItem, Order, OrderItem,
    OrderStatusHistory, Payment, Restaurant, RestaurantSettings, RestaurantTable,
    TableSession,
)
from app.services import session_service
from app.services.billing_service import BillingError, parse_amount, parse_discount

CAFE_IP, OTHER_IP = "203.0.113.10", "198.51.100.7"


# ------------------------------------------------------------------ helpers
def setup():
    cafe = db.session.scalar(db.select(Restaurant))
    category = Category(restaurant_id=cafe.id, name="Menu")
    db.session.add(category)
    db.session.flush()
    item = MenuItem(restaurant_id=cafe.id, category_id=category.id,
                    name="Cold Coffee", price_paisa=20000)
    db.session.add(item)
    db.session.commit()
    return SimpleNamespace(rid=cafe.id, item=item.id)


def make_session(shop, table_number="05", status="bill_requested", restaurant_id=None):
    rid = restaurant_id or shop.rid
    table = RestaurantTable(restaurant_id=rid, table_number=table_number)
    db.session.add(table)
    db.session.flush()
    ts = TableSession(restaurant_id=rid, table_id=table.id, access_verified=True,
                      verification_method="wifi", session_status=status,
                      customer_name="Hari Gurung", customer_phone="+9779841234567")
    db.session.add(ts)
    db.session.flush()
    if status == "bill_requested":
        db.session.add(BillRequest(
            restaurant_id=rid, session_id=ts.id, request_code=f"BR-T-{table_number}",
            customer_name="Hari Gurung", customer_phone="+9779841234567"))
    db.session.commit()
    return ts.id


def add_order(shop, session_id, lines, status="served"):
    ts = db.session.get(TableSession, session_id)
    number = db.session.scalar(db.select(func.count()).select_from(Order)) + 1
    order = Order(restaurant_id=ts.restaurant_id, session_id=session_id,
                  order_date=date.today(), order_number=number, status=status)
    for name, price, qty in lines:
        order.items.append(OrderItem(
            menu_item_id=shop.item, item_name_snapshot=name, unit_price_paisa=price,
            quantity=qty, line_total_paisa=price * qty))
    db.session.add(order)
    db.session.commit()
    return order.id


def standard(shop, table_number="05", status="bill_requested", order_status="served"):
    """Coffee x2 + momo x2 + pizza x1 = NPR 1,250 (tax 162.50, total 1,412.50)."""
    sid = make_session(shop, table_number, status)
    add_order(shop, sid, [("Cold Coffee", 20000, 2)], order_status)
    add_order(shop, sid, [("Chicken Momo", 15000, 2)], order_status)
    add_order(shop, sid, [("Pizza", 55000, 1)], order_status)
    return sid


def finalize(client, sid, kind="none", value="", reason=""):
    return client.post(f"/counter/sessions/{sid}/finalize",
                       data={"discount_kind": kind, "discount_value": value,
                             "discount_reason": reason})


def pay(client, sid, method="cash", amount="", reference=""):
    return client.post(f"/counter/sessions/{sid}/payments",
                       data={"method": method, "amount": amount, "reference": reference})


def bill_of(sid):
    db.session.expire_all()
    return db.session.scalar(db.select(Bill).where(Bill.session_id == sid))


def session_status(sid):
    db.session.expire_all()
    return db.session.get(TableSession, sid).session_status


def count(model):
    return db.session.scalar(db.select(func.count()).select_from(model))


def paid_ready(client, sid):
    """Finalise and pay in full (cash), ready to close."""
    finalize(client, sid)
    pay(client, sid, "cash", "1412.50")


# ----------------------------------------------------- parsing (no web)
@pytest.mark.parametrize("kind,value,expected", [
    ("none", "", 0), ("percent", "10", 12500), ("percent", "12.5", 15625),
    ("fixed", "100", 10000), ("fixed", "1,000.50", 100050), ("fixed", "1250", 125000),
])
def test_admin_discounts_are_worked_out(kind, value, expected):
    assert parse_discount(kind, value, "Regular", 125000, "admin")[0] == expected


@pytest.mark.parametrize("kind,value", [
    ("percent", "101"), ("percent", "0"), ("percent", "abc"), ("percent", ""),
    ("percent", "-5"), ("fixed", "0"), ("fixed", "-5"), ("fixed", "1251"),
    ("fixed", "12.345"), ("fixed", "1e3"), ("bogus", "10"),
])
def test_bad_discounts_are_refused(kind, value):
    with pytest.raises(BillingError):
        parse_discount(kind, value, "Reason", 125000, "admin")


@pytest.mark.parametrize("reason", ["", "   ", None])
def test_a_discount_needs_a_reason(reason):
    with pytest.raises(BillingError) as caught:
        parse_discount("percent", "10", reason, 125000, "admin")
    assert "reason" in caught.value.message


def test_no_discount_needs_no_reason():
    assert parse_discount("none", "", "", 125000, "cashier") == (0, None)


def test_cashier_limit_is_twenty_percent():
    assert parse_discount("percent", "20", "Regular", 125000, "cashier")[0] == 25000
    assert parse_discount("fixed", "250", "Regular", 125000, "cashier")[0] == 25000
    for kind, value in (("percent", "21"), ("fixed", "250.01")):
        with pytest.raises(BillingError) as caught:
            parse_discount(kind, value, "Regular", 125000, "cashier")
        assert caught.value.status == 403


def test_discount_reason_is_cleaned():
    assert parse_discount("percent", "5", "  loyal   guest ", 125000, "admin")[1] == "loyal guest"


@pytest.mark.parametrize("raw,expected", [("250", 25000), ("250.50", 25050), ("1,000", 100000), (" 5 ", 500)])
def test_amounts_are_parsed(raw, expected):
    assert parse_amount(raw) == expected


@pytest.mark.parametrize("raw", ["", "abc", "0", "0.00", "-5", "12.345", "1e3", None, 5])
def test_bad_amounts_are_refused(raw):
    with pytest.raises(BillingError):
        parse_amount(raw)


# --------------------------------------------------------------- the page
def test_detail_page_shows_orders_customer_and_estimate(client, login):
    sid = standard(setup())
    login("cashier")
    html = client.get(f"/counter/sessions/{sid}").data.decode()
    assert "Table 05" in html and "Cold Coffee" in html and "Chicken Momo" in html
    assert "Hari Gurung" in html and "+9779841234567" in html
    assert "NPR 1,250" in html and "NPR 1,412.50" in html
    assert "Finalise bill" in html


@pytest.mark.parametrize("action", ["finalize", "reopen", "payments", "close", "void"])
def test_kitchen_cannot_use_billing(client, login, action):
    sid = standard(setup())
    login("kitchen")
    assert client.get(f"/counter/sessions/{sid}").status_code == 403
    assert client.post(f"/counter/sessions/{sid}/{action}", data={}).status_code == 403
    assert bill_of(sid) is None and count(Payment) == 0


@pytest.mark.parametrize("action", ["finalize", "reopen", "payments", "close", "void"])
def test_visitors_are_sent_to_login(client, action):
    sid = standard(setup())
    assert client.get(f"/counter/sessions/{sid}").status_code == 302
    response = client.post(f"/counter/sessions/{sid}/{action}", data={})
    assert response.status_code == 302 and "/staff/login" in response.headers["Location"]


def test_cannot_open_or_change_another_restaurants_table(client, login):
    shop = setup()
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.commit()
    foreign = standard(shop, "99")
    db.session.get(TableSession, foreign).restaurant_id = other.id
    db.session.commit()
    login("admin")
    assert client.get(f"/counter/sessions/{foreign}").status_code == 404
    assert finalize(client, foreign).status_code == 404
    assert client.post(f"/counter/sessions/{foreign}/void", data={"reason": "x"}).status_code == 404
    assert session_status(foreign) == "bill_requested"


# --------------------------------------------------------------- finalising
def test_finalise_freezes_the_bill_and_moves_everything_on(client, login):
    sid = standard(setup())
    login("cashier")
    assert finalize(client, sid).status_code == 302
    bill = bill_of(sid)
    assert bill.status == "finalized"
    assert (bill.subtotal_paisa, bill.discount_paisa, bill.tax_paisa,
            bill.grand_total_paisa) == (125000, 0, 16250, 141250)
    assert re.fullmatch(r"B-\d{6}-001", bill.bill_number)
    assert bill.tax_bp_applied == 1300 and bill.service_charge_bp_applied == 0
    assert bill.finalized_by_user_id is not None and bill.finalized_at is not None
    assert session_status(sid) == "payment_pending"
    assert db.session.scalar(db.select(BillRequest.status)) == "handled"
    assert db.session.scalar(db.select(AuditLog).where(AuditLog.action == "bill_finalize"))


def test_bill_numbers_count_up_through_the_day(client, login):
    shop = setup()
    first, second = standard(shop, "05"), standard(shop, "06")
    login("cashier")
    finalize(client, first)
    finalize(client, second)
    assert bill_of(first).bill_number.endswith("-001")
    assert bill_of(second).bill_number.endswith("-002")


def test_percent_discount_is_applied_before_tax(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid, "percent", "10", "Regular customer")
    bill = bill_of(sid)
    assert (bill.discount_paisa, bill.tax_paisa, bill.grand_total_paisa) == (12500, 14625, 127125)
    assert bill.discount_reason == "Regular customer" and bill.discount_by_user_id is not None
    assert db.session.scalar(db.select(AuditLog).where(AuditLog.action == "bill_finalize")
                             ).details["discount_reason"] == "Regular customer"


def test_fixed_discount(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid, "fixed", "100", "Complaint")
    assert bill_of(sid).discount_paisa == 10000


def test_service_charge_setting_is_used(client, login):
    db.session.scalar(db.select(RestaurantSettings)).service_charge_bp = 1000
    db.session.commit()
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    bill = bill_of(sid)
    assert (bill.service_charge_paisa, bill.tax_paisa, bill.grand_total_paisa) == (12500, 17875, 155375)
    assert bill.service_charge_bp_applied == 1000


def test_discount_without_reason_changes_nothing(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid, "percent", "10", "")
    assert bill_of(sid) is None and session_status(sid) == "bill_requested"


def test_cashier_cannot_exceed_the_limit_but_admin_can(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid, "percent", "50", "Manager said so")
    assert bill_of(sid) is None and session_status(sid) == "bill_requested"
    client.post("/staff/logout")
    login("admin")
    finalize(client, sid, "percent", "50", "Owner's guest")
    assert bill_of(sid).discount_paisa == 62500


def test_discount_larger_than_subtotal_is_refused(client, login):
    sid = standard(setup())
    login("admin")
    finalize(client, sid, "fixed", "1251", "Oops")
    assert bill_of(sid) is None


def test_cancelled_orders_are_not_billed(client, login):
    shop = setup()
    sid = standard(shop)
    add_order(shop, sid, [("Pizza", 55000, 3)], status="cancelled")
    login("cashier")
    finalize(client, sid)
    assert bill_of(sid).subtotal_paisa == 125000


def test_everything_cancelled_means_nothing_to_bill(client, login):
    shop = setup()
    sid = make_session(shop)
    add_order(shop, sid, [("Pizza", 55000, 1)], status="cancelled")
    login("cashier")
    finalize(client, sid)
    assert bill_of(sid) is None and session_status(sid) == "bill_requested"


def test_a_new_order_must_be_dealt_with_first(client, login):
    shop = setup()
    sid = standard(shop)
    add_order(shop, sid, [("Cold Coffee", 20000, 1)], status="received")
    login("cashier")
    finalize(client, sid)
    assert bill_of(sid) is None and session_status(sid) == "bill_requested"
    assert b"disabled" in client.get(f"/counter/sessions/{sid}").data


def test_finalising_twice_gives_one_bill(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    finalize(client, sid, "percent", "10", "Late discount attempt")
    assert count(Bill) == 1 and bill_of(sid).discount_paisa == 0


def test_a_closed_table_cannot_be_finalised(client, login):
    sid = standard(setup(), status="closed")
    login("cashier")
    finalize(client, sid)
    assert bill_of(sid) is None


def test_a_table_without_a_bill_request_can_still_be_billed(client, login):
    sid = standard(setup(), status="active")
    login("cashier")
    finalize(client, sid)
    assert bill_of(sid).status == "finalized"


def test_a_full_discount_makes_a_paid_bill_that_can_be_closed(client, login):
    sid = standard(setup())
    login("admin")
    finalize(client, sid, "percent", "100", "Complimentary")
    bill = bill_of(sid)
    assert bill.grand_total_paisa == 0 and bill.status == "paid" and bill.paid_at is not None
    assert count(Payment) == 0
    client.post(f"/counter/sessions/{sid}/close")
    assert session_status(sid) == "closed"


# ----------------------------------------------------------------- payments
def test_split_payment_pays_the_bill_in_full(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    pay(client, sid, "cash", "500")
    assert bill_of(sid).status == "finalized"
    pay(client, sid, "esewa", "912.50", "Txn 998877")
    bill = bill_of(sid)
    assert bill.status == "paid" and bill.paid_at is not None
    rows = db.session.scalars(db.select(Payment).order_by(Payment.id)).all()
    assert [(p.method, p.amount_paisa, p.reference_note) for p in rows] == [
        ("cash", 50000, None), ("esewa", 91250, "Txn 998877")]
    cashier_id = rows[0].confirmed_by_user_id
    assert cashier_id is not None and rows[1].confirmed_by_user_id == cashier_id
    assert db.session.scalar(db.select(func.count()).select_from(AuditLog)
                             .where(AuditLog.action == "payment_recorded")) == 2


def test_overpayment_is_refused(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    pay(client, sid, "cash", "1412.51")
    assert count(Payment) == 0 and bill_of(sid).status == "finalized"
    pay(client, sid, "cash", "1412.50")
    assert bill_of(sid).status == "paid"


@pytest.mark.parametrize("amount", ["", "abc", "0", "-5", "12.345", "1e3"])
def test_bad_amounts_record_nothing(client, login, amount):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    pay(client, sid, "cash", amount)
    assert count(Payment) == 0


def test_unknown_method_is_refused(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    pay(client, sid, "bitcoin", "100")
    assert count(Payment) == 0


@pytest.mark.parametrize("method", ["cash", "esewa", "khalti", "bank_transfer", "card", "other"])
def test_every_payment_method_works(client, login, method):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    pay(client, sid, method, "100")
    assert db.session.scalar(db.select(Payment.method)) == method


def test_payment_before_finalising_is_refused(client, login):
    sid = standard(setup())
    login("cashier")
    pay(client, sid, "cash", "100")
    assert count(Payment) == 0


def test_a_paid_bill_takes_no_more_payments(client, login):
    sid = standard(setup())
    login("cashier")
    paid_ready(client, sid)
    pay(client, sid, "cash", "1")
    assert count(Payment) == 1


# -------------------------------------------------------------------- close
def test_unpaid_table_cannot_be_closed(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    client.post(f"/counter/sessions/{sid}/close")
    assert session_status(sid) == "payment_pending"
    pay(client, sid, "cash", "500")
    client.post(f"/counter/sessions/{sid}/close")
    assert session_status(sid) == "payment_pending"


def test_a_table_not_yet_finalised_cannot_be_closed(client, login):
    sid = standard(setup())
    login("cashier")
    client.post(f"/counter/sessions/{sid}/close")
    assert session_status(sid) == "bill_requested"


def test_paid_table_closes_and_the_next_customer_can_start(client, login):
    sid = standard(setup())
    login("cashier")
    paid_ready(client, sid)
    client.post(f"/counter/sessions/{sid}/close")
    db.session.expire_all()
    closed = db.session.get(TableSession, sid)
    assert closed.session_status == "closed" and closed.closed_at is not None
    assert session_service.find_open_session(closed.table_id) is None
    db.session.add(TableSession(restaurant_id=closed.restaurant_id, table_id=closed.table_id,
                                access_verified=True))
    db.session.commit()     # the database allows a new session now
    assert db.session.scalar(db.select(AuditLog).where(AuditLog.action == "session_close"))


def test_active_orders_must_be_served_before_closing(client, login):
    shop = setup()
    sid = standard(shop)
    add_order(shop, sid, [("Cold Coffee", 20000, 1)], status="ready")
    login("cashier")
    finalize(client, sid)
    pay(client, sid, "cash", "1638.50")        # 1,250 + 200 = 1,450 + 13% tax
    assert bill_of(sid).status == "paid"
    client.post(f"/counter/sessions/{sid}/close")
    assert session_status(sid) == "payment_pending"
    db.session.execute(db.update(Order).where(Order.status == "ready").values(status="served"))
    db.session.commit()
    client.post(f"/counter/sessions/{sid}/close")
    assert session_status(sid) == "closed"


# ------------------------------------------------------------------- reopen
def test_reopen_before_payment_then_finalise_again(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    number = bill_of(sid).bill_number
    client.post(f"/counter/sessions/{sid}/reopen")
    assert bill_of(sid).status == "draft" and session_status(sid) == "bill_requested"
    assert db.session.scalar(db.select(BillRequest.status)) == "pending"
    finalize(client, sid, "percent", "10", "Corrected")
    bill = bill_of(sid)
    assert count(Bill) == 1 and bill.bill_number == number
    assert bill.status == "finalized" and bill.discount_paisa == 12500


def test_reopen_is_refused_after_a_payment(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    pay(client, sid, "cash", "100")
    client.post(f"/counter/sessions/{sid}/reopen")
    assert bill_of(sid).status == "finalized" and session_status(sid) == "payment_pending"


def test_reopen_needs_a_finalised_bill(client, login):
    sid = standard(setup())
    login("cashier")
    client.post(f"/counter/sessions/{sid}/reopen")
    assert session_status(sid) == "bill_requested"


def test_a_reopened_bill_takes_no_payments(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    client.post(f"/counter/sessions/{sid}/reopen")
    pay(client, sid, "cash", "100")
    assert count(Payment) == 0


# ----------------------------------------------- orders versus finalised bills
def test_orders_cannot_be_cancelled_after_finalising_but_can_after_reopening(client, login):
    shop = setup()
    sid = standard(shop, order_status="ready")
    order_id = db.session.scalars(db.select(Order.id).order_by(Order.id)).first()
    login("cashier")
    finalize(client, sid)
    refused = client.post(f"/counter/orders/{order_id}/status", json={"status": "cancelled"})
    assert refused.status_code == 409 and refused.get_json()["code"] == "bill_finalised"
    client.post(f"/counter/sessions/{sid}/reopen")
    allowed = client.post(f"/counter/orders/{order_id}/status", json={"status": "cancelled"})
    assert allowed.status_code == 200


def test_an_order_arriving_as_the_bill_is_finalised_is_refused(app, monkeypatch):
    shop = setup()
    settings = db.session.scalar(db.select(RestaurantSettings))
    settings.registered_ips = [CAFE_IP]
    table = RestaurantTable(restaurant_id=shop.rid, table_number="05")
    db.session.add(table)
    db.session.flush()
    db.session.add(TableSession(restaurant_id=shop.rid, table_id=table.id, access_verified=True,
                                session_status="payment_pending"))
    db.session.commit()
    token = table.qr_token

    customer = app.test_client()
    assert customer.post(f"/t/{token}/access",
                         environ_base={"REMOTE_ADDR": CAFE_IP}).get_json()["ok"]

    real = session_service.get_or_create_session

    def stale(*args, **kwargs):
        found, created = real(*args, **kwargs)
        set_committed_value(found, "session_status", "active")   # this request "saw" it before the change
        return found, created

    monkeypatch.setattr(session_service, "get_or_create_session", stale)
    response = customer.post(
        f"/t/{token}/orders",
        json={"items": [{"id": shop.item, "qty": 1}], "idempotency_key": uuid.uuid4().hex},
        environ_base={"REMOTE_ADDR": OTHER_IP})
    assert response.status_code == 409 and response.get_json()["code"] == "bill_finalising"
    assert count(Order) == 0


# --------------------------------------------------------------------- void
def test_only_admin_can_void(client, login):
    sid = standard(setup())
    login("cashier")
    assert client.post(f"/counter/sessions/{sid}/void", data={"reason": "x"}).status_code == 403
    assert session_status(sid) == "bill_requested"


def test_void_needs_a_reason(client, login):
    sid = standard(setup())
    login("admin")
    client.post(f"/counter/sessions/{sid}/void", data={"reason": "  "})
    assert session_status(sid) == "bill_requested"


def test_void_frees_the_table_and_cancels_active_orders(client, login):
    shop = setup()
    sid = standard(shop, order_status="preparing")
    login("admin")
    finalize(client, sid)
    client.post(f"/counter/sessions/{sid}/void", data={"reason": "Customer left without paying"})
    assert session_status(sid) == "voided"
    assert bill_of(sid).status == "void"
    db.session.expire_all()
    assert {o.status for o in db.session.scalars(db.select(Order))} == {"cancelled"}
    assert "Table voided" in db.session.scalars(db.select(Order.cancel_reason)).first()
    assert count(OrderStatusHistory) == 3
    assert db.session.get(TableSession, sid).closed_at is not None
    entry = db.session.scalar(db.select(AuditLog).where(AuditLog.action == "session_void"))
    assert entry.details["reason"] == "Customer left without paying"
    assert entry.details["cancelled_orders"] == 3


def test_a_paid_table_cannot_be_voided(client, login):
    sid = standard(setup())
    login("admin")
    paid_ready(client, sid)
    client.post(f"/counter/sessions/{sid}/void", data={"reason": "Changed my mind"})
    assert session_status(sid) == "payment_pending" and bill_of(sid).status == "paid"


def test_a_closed_table_cannot_be_voided(client, login):
    sid = standard(setup(), status="closed")
    login("admin")
    client.post(f"/counter/sessions/{sid}/void", data={"reason": "x"})
    assert session_status(sid) == "closed"


def test_void_button_is_for_admins_only(client, login):
    sid = standard(setup())
    login("cashier")
    assert b"Void this table" not in client.get(f"/counter/sessions/{sid}").data
    client.post("/staff/logout")
    login("admin")
    assert b"Void this table" in client.get(f"/counter/sessions/{sid}").data


# ------------------------------------------------------------- the boards
def test_board_links_tables_to_their_bill_pages(client, login):
    sid = standard(setup())
    login("cashier")
    tables = client.get("/counter/api/board").get_json()["tables"]
    entry = next(t for t in tables if t["number"] == "05")
    assert entry["session_id"] == sid and entry["state"] == "bill_requested"


def test_a_finalised_table_shows_payment_pending(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid)
    tables = {t["number"]: t["state"] for t in client.get("/counter/api/board").get_json()["tables"]}
    assert tables["05"] == "payment_pending"
    assert client.get("/counter/api/bill-requests").get_json()["requests"] == []


def test_bill_requests_carry_the_session_id(client, login):
    sid = standard(setup())
    login("cashier")
    assert client.get("/counter/api/bill-requests").get_json()["requests"][0]["session_id"] == sid


def test_frozen_bill_page_shows_payments_and_the_close_button(client, login):
    sid = standard(setup())
    login("cashier")
    finalize(client, sid, "percent", "10", "Regular customer")
    pay(client, sid, "esewa", "1271.25", "Txn 42")
    html = client.get(f"/counter/sessions/{sid}").data.decode()
    assert "Regular customer" in html and "Txn 42" in html and "Fully paid" in html
    assert "Close table" in html and "Record a payment" not in html
    assert "Reopen bill" not in html


def test_new_scripts_do_not_use_innerhtml(client):
    for path in ("/static/js/board.js", "/static/js/bills_board.js"):
        assert "innerHTML" not in client.get(path).data.decode()
    assert "/counter/sessions/" in client.get("/static/js/board.js").data.decode()