"""Tests for order history, payment history and table usage."""
import itertools
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import (
    Bill, Category, MenuItem, Order, OrderItem, Payment, Restaurant, RestaurantTable,
    TableSession, User, utcnow,
)
from app.services import history_service as hs
from app.services.history_service import NEPAL_OFFSET, HistoryError
from app.utils.timefmt import nepal_today

_n = itertools.count(1)


# ------------------------------------------------------------------ helpers
def world():
    cafe = db.session.scalar(db.select(Restaurant))
    category = Category(restaurant_id=cafe.id, name="Menu")
    db.session.add(category)
    db.session.flush()
    item = MenuItem(restaurant_id=cafe.id, category_id=category.id, name="Any", price_paisa=100)
    db.session.add(item)
    db.session.commit()
    ids = {u.username: u.id for u in db.session.scalars(db.select(User))}
    return SimpleNamespace(rid=cafe.id, item=item.id, cashier=ids["cashier"], admin=ids["admin"])


def nepal(day, hour=12, minute=0):
    return datetime.combine(day, time(hour, minute)) - NEPAL_OFFSET


def make_table(rid, number, active=True):
    table = RestaurantTable(restaurant_id=rid, table_number=number, is_active=active)
    db.session.add(table)
    db.session.commit()
    return table.id


def make_session(rid, table_id, started=None, minutes=None, status="closed"):
    started = started or utcnow()
    closed = started + timedelta(minutes=minutes) if minutes is not None else None
    ts = TableSession(restaurant_id=rid, table_id=table_id, access_verified=True,
                      session_status=status, started_at=started, closed_at=closed)
    db.session.add(ts)
    db.session.commit()
    return ts.id


def make_order(w, session_id, *, qty=1, price=20000, status="served", placed=None, rid=None):
    placed = placed or utcnow()
    number = 1000 + next(_n)
    order = Order(restaurant_id=rid or w.rid, session_id=session_id,
                  order_date=(placed + NEPAL_OFFSET).date(), order_number=number,
                  status=status, placed_at=placed)
    order.items.append(OrderItem(menu_item_id=w.item, item_name_snapshot="Coffee",
                                 unit_price_paisa=price, quantity=qty,
                                 line_total_paisa=price * qty))
    db.session.add(order)
    db.session.commit()
    return number


def make_bill(w, session_id, total, status="paid", rid=None):
    n = next(_n)
    bill = Bill(restaurant_id=rid or w.rid, session_id=session_id, bill_number=f"B-{n}",
                subtotal_paisa=total, tax_paisa=0, grand_total_paisa=total, status=status,
                finalized_at=utcnow())
    db.session.add(bill)
    db.session.commit()
    return bill.id


def pay(w, bill_id, amount, method="cash", when=None, user_id=None, rid=None):
    db.session.add(Payment(restaurant_id=rid or w.rid, bill_id=bill_id, method=method,
                           amount_paisa=amount, confirmed_by_user_id=user_id or w.cashier,
                           confirmed_at=when or utcnow(), reference_note=f"ref{next(_n)}"))
    db.session.commit()


def other_cafe():
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.commit()
    return other.id


def default_range():
    return hs.default_range()


# ------------------------------------------------------------- dates (no web)
def test_default_range_is_the_last_seven_days():
    start, end = hs.parse_range("", "")
    assert end == nepal_today() and (end - start).days == 6


def test_valid_dates_are_accepted():
    today = nepal_today()
    assert hs.parse_range(today.isoformat(), today.isoformat()) == (today, today)


@pytest.mark.parametrize("raw_from,raw_to", [
    ("nope", ""), ("", "2026-13-40"), ("2026-12-05", "2026-12-01"),
    ("2019-12-31", ""), ("", "2999-01-01"), ("2020-01-01", "2026-12-01"),
])
def test_bad_dates_are_refused(raw_from, raw_to):
    with pytest.raises(HistoryError):
        hs.parse_range(raw_from, raw_to)


# ------------------------------------------------------------------- access
@pytest.mark.parametrize("path", ["orders", "payments", "tables"])
def test_who_may_open_the_history_pages(client, login, path):
    url = f"/counter/history/{path}"
    assert client.get(url).status_code == 302
    login("kitchen")
    assert client.get(url).status_code == 403
    client.post("/staff/logout")
    for role in ("cashier", "admin"):
        login(role)
        assert client.get(url).status_code == 200
        client.post("/staff/logout")


def test_sidebar_has_the_history_link(client, login):
    login("cashier")
    assert 'href="/counter/history/orders"' in client.get("/counter/").data.decode()


# ------------------------------------------------------------------- orders
def test_orders_are_listed_and_cancelled_ones_are_not_summed(client, login):
    w = world()
    table = make_table(w.rid, "05")
    sid = make_session(w.rid, table)
    kept = make_order(w, sid, qty=2)
    cancelled = make_order(w, sid, status="cancelled", qty=5)
    login("cashier")
    html = client.get("/counter/history/orders").data.decode()
    assert f"#{kept}" in html and f"#{cancelled}" in html
    assert "2 orders found" in html and "NPR 400" in html
    data = hs.orders_page(w.rid, *default_range())
    assert data["total"] == 2 and data["summary"] == {"count": 1, "total_paisa": 40000}
    row = next(r for r in data["rows"] if r.order_number == kept)
    assert (row.table_number, row.item_count, row.total_paisa, row.session_id) == ("05", 1, 40000, sid)


def test_filters_by_table_and_status(client, login):
    w = world()
    t5, t6 = make_table(w.rid, "05"), make_table(w.rid, "06")
    s5, s6 = make_session(w.rid, t5), make_session(w.rid, t6)
    make_order(w, s5)
    make_order(w, s6)
    make_order(w, s6, status="cancelled")
    start, end = default_range()
    assert hs.orders_page(w.rid, start, end, table_id=t6)["total"] == 2
    assert hs.orders_page(w.rid, start, end, status="cancelled")["total"] == 1
    assert hs.orders_page(w.rid, start, end, table_id=t6, status="served")["total"] == 1
    login("cashier")
    page = client.get(f"/counter/history/orders?table={t5}&status=served").data.decode()
    assert "1 order found" in page


def test_dates_follow_nepal_midnight(app):
    w = world()
    today = nepal_today()
    sid = make_session(w.rid, make_table(w.rid, "05"))
    late = make_order(w, sid, placed=nepal(today - timedelta(days=1), 23, 50))
    early = make_order(w, sid, placed=nepal(today, 0, 10))
    only_today = {r.order_number for r in hs.orders_page(w.rid, today, today)["rows"]}
    only_yesterday = {r.order_number for r in
                      hs.orders_page(w.rid, today - timedelta(days=1), today - timedelta(days=1))["rows"]}
    assert only_today == {early} and only_yesterday == {late}


def test_orders_outside_the_range_are_not_listed(app):
    w = world()
    sid = make_session(w.rid, make_table(w.rid, "05"))
    make_order(w, sid, placed=nepal(nepal_today() - timedelta(days=30)))
    assert hs.orders_page(w.rid, *default_range())["total"] == 0


def test_other_restaurants_orders_are_never_listed(client, login):
    w = world()
    other = other_cafe()
    sid = make_session(other, make_table(other, "99"))
    make_order(w, sid, rid=other)
    login("admin")
    assert hs.orders_page(w.rid, *default_range())["total"] == 0
    assert b"0 orders found" in client.get("/counter/history/orders").data


def test_pagination_clamps_and_slices(app):
    w = world()
    sid = make_session(w.rid, make_table(w.rid, "05"))
    for _ in range(5):
        make_order(w, sid)
    start, end = default_range()
    first = hs.orders_page(w.rid, start, end, page=1, per_page=2)
    last = hs.orders_page(w.rid, start, end, page=3, per_page=2)
    beyond = hs.orders_page(w.rid, start, end, page=99, per_page=2)
    assert (first["pages"], len(first["rows"]), len(last["rows"])) == (3, 2, 1)
    assert beyond["page"] == 3
    nonsense = hs.orders_page(w.rid, start, end, page=-4, per_page=2)
    assert nonsense["page"] == 1


def test_bad_filters_never_break_the_page(client, login):
    w = world()
    sid = make_session(w.rid, make_table(w.rid, "05"))
    make_order(w, sid)
    login("cashier")
    for query in ("status=banana", "table=99999", "table=abc", "page=abc", "page=-3"):
        assert client.get(f"/counter/history/orders?{query}").status_code == 200
    page = client.get("/counter/history/orders?from=nope")
    assert page.status_code == 200 and b"valid dates" in page.data
    assert b"1 order found" in page.data


def test_a_foreign_table_filter_is_ignored(client, login):
    w = world()
    other = other_cafe()
    foreign_table = make_table(other, "99")
    sid = make_session(w.rid, make_table(w.rid, "05"))
    make_order(w, sid)
    login("cashier")
    assert b"1 order found" in client.get(f"/counter/history/orders?table={foreign_table}").data


# ----------------------------------------------------------------- payments
def test_payments_totals_and_method_breakdown(client, login):
    w = world()
    sid = make_session(w.rid, make_table(w.rid, "05"))
    bill = make_bill(w, sid, 141250)
    pay(w, bill, 50000, "cash")
    pay(w, bill, 91250, "esewa")
    data = hs.payments_page(w.rid, *default_range())
    assert data["total"] == 2 and data["summary"] == {"count": 2, "total_paisa": 141250}
    assert [(m["method"], m["count"], m["total_paisa"]) for m in data["by_method"]] == [
        ("cash", 1, 50000), ("esewa", 1, 91250)]
    row = data["rows"][0]
    assert (row.table_number, row.staff, row.session_id) == ("05", "Test Cashier", sid)
    login("cashier")
    html = client.get("/counter/history/payments").data.decode()
    assert "NPR 1,412.50" in html and "eSewa" in html and "Test Cashier" in html


def test_payment_filters(app):
    w = world()
    sid = make_session(w.rid, make_table(w.rid, "05"))
    bill = make_bill(w, sid, 100000)
    pay(w, bill, 10000, "cash", user_id=w.cashier)
    pay(w, bill, 20000, "khalti", user_id=w.admin)
    start, end = default_range()
    assert hs.payments_page(w.rid, start, end, method="khalti")["summary"]["total_paisa"] == 20000
    assert hs.payments_page(w.rid, start, end, staff_id=w.cashier)["summary"]["total_paisa"] == 10000
    assert hs.payments_page(w.rid, start, end, method="cash", staff_id=w.admin)["total"] == 0


def test_payments_follow_dates_and_restaurant(app):
    w = world()
    other = other_cafe()
    sid = make_session(w.rid, make_table(w.rid, "05"))
    bill = make_bill(w, sid, 100000)
    pay(w, bill, 10000, when=nepal(nepal_today() - timedelta(days=20)))
    pay(w, bill, 20000)
    osid = make_session(other, make_table(other, "99"))
    pay(w, make_bill(w, osid, 99900, rid=other), 99900, rid=other)
    assert hs.payments_page(w.rid, *default_range())["summary"]["total_paisa"] == 20000


def test_payment_page_ignores_bad_filters(client, login):
    world()
    login("admin")
    for query in ("method=bitcoin", "staff=99999", "staff=abc", "from=bad"):
        assert client.get(f"/counter/history/payments?{query}").status_code == 200


# ------------------------------------------------------------- table usage
def test_table_usage_numbers(client, login):
    w = world()
    t5 = make_table(w.rid, "05")
    make_table(w.rid, "06")
    make_table(w.rid, "07", active=False)
    start = nepal(nepal_today(), 10)
    s1 = make_session(w.rid, t5, started=start, minutes=60)
    s2 = make_session(w.rid, t5, started=start + timedelta(hours=2), minutes=30)
    make_session(w.rid, t5, started=start, status="voided")
    make_order(w, s1)
    make_order(w, s1)
    make_order(w, s1, status="cancelled")
    make_order(w, s2)
    make_bill(w, s1, 50000)
    make_bill(w, s2, 20000, status="finalized")
    rows = {r["number"]: r for r in hs.table_usage(w.rid, *default_range())}
    assert rows["05"] == {"id": t5, "number": "05", "active": True, "sessions": 2, "orders": 3,
                          "sales_paisa": 70000, "avg_minutes": 45}
    assert (rows["06"]["sessions"], rows["06"]["avg_minutes"]) == (0, None)
    assert rows["07"]["active"] is False
    login("cashier")
    html = client.get("/counter/history/tables").data.decode()
    assert "Table 05" in html and "NPR 700" in html and "45 min" in html and "Inactive" in html


def test_table_usage_respects_dates_and_restaurant(app):
    w = world()
    other = other_cafe()
    t5 = make_table(w.rid, "05")
    make_session(w.rid, t5, started=nepal(nepal_today() - timedelta(days=30)), minutes=10)
    make_session(other, make_table(other, "99"), minutes=10)
    assert [r["sessions"] for r in hs.table_usage(w.rid, *default_range())] == [0]