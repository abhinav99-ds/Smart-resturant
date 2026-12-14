"""Tests for the admin dashboard numbers, charts and access rules."""
import itertools
import json
import re
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

from app.extensions import db
from app.models import (
    Bill, BillRequest, Category, MenuItem, Order, OrderItem, Payment, Restaurant,
    RestaurantTable, TableSession, User, utcnow,
)
from app.services import dashboard_service as ds
from app.services.dashboard_service import NEPAL_OFFSET
from app.utils.timefmt import nepal_today

_n = itertools.count(1)


def world():
    cafe = db.session.scalar(db.select(Restaurant))
    category = Category(restaurant_id=cafe.id, name="Menu")
    db.session.add(category)
    db.session.flush()
    item = MenuItem(restaurant_id=cafe.id, category_id=category.id, name="Any", price_paisa=100)
    db.session.add(item)
    db.session.commit()
    cashier = db.session.scalar(db.select(User).filter_by(username="cashier"))
    return SimpleNamespace(rid=cafe.id, item=item.id, cashier=cashier.id)


def nepal(day, hour=12):
    return datetime.combine(day, time(hour)) - NEPAL_OFFSET


def make_bill(w, lines=(("Cold Coffee", 20000, 2),), *, status="paid", when=None,
              pay=None, rid=None, order_status="served", pay_when=None):
    """One closed session with orders and a bill. `pay` defaults to the full amount if paid."""
    rid = rid or w.rid
    n = next(_n)
    when = when or utcnow()
    table = RestaurantTable(restaurant_id=rid, table_number=f"T{n}")
    db.session.add(table)
    db.session.flush()
    ts = TableSession(restaurant_id=rid, table_id=table.id, access_verified=True,
                      session_status="closed", customer_name="Hari Gurung")
    db.session.add(ts)
    db.session.flush()
    subtotal = 0
    for name, price, qty in lines:
        order = Order(restaurant_id=rid, session_id=ts.id,
                      order_date=(when + NEPAL_OFFSET).date(), order_number=n * 100 + len(lines),
                      status=order_status, placed_at=when)
        order.items.append(OrderItem(menu_item_id=w.item, item_name_snapshot=name,
                                     unit_price_paisa=price, quantity=qty,
                                     line_total_paisa=price * qty))
        db.session.add(order)
        db.session.flush()
        order.order_number = next(_n) + 1000
        subtotal += price * qty
    bill = Bill(restaurant_id=rid, session_id=ts.id, bill_number=f"B-{n}",
                subtotal_paisa=subtotal, tax_paisa=0, grand_total_paisa=subtotal,
                status=status, finalized_at=None if status == "draft" else when,
                paid_at=when if status == "paid" else None)
    db.session.add(bill)
    db.session.flush()
    amount = subtotal if (pay is None and status == "paid") else (pay or 0)
    if amount:
        db.session.add(Payment(restaurant_id=rid, bill_id=bill.id, method="cash",
                               amount_paisa=amount, confirmed_by_user_id=w.cashier,
                               confirmed_at=pay_when or when))
    db.session.commit()
    return bill.id


def other_cafe():
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.commit()
    return other.id


# ------------------------------------------------------------------- access
def test_only_admin_sees_the_dashboard(client, login):
    assert client.get("/admin/").status_code == 302
    login("cashier")
    assert client.get("/admin/").status_code == 403
    client.post("/staff/logout")
    login("kitchen")
    assert client.get("/admin/").status_code == 403
    client.post("/staff/logout")
    login("admin")
    assert client.get("/admin/").status_code == 200


def test_empty_dashboard_shows_zeros(app, client, login):
    w = world()
    stats = ds.today_stats(w.rid)
    assert stats["revenue_paisa"] == stats["orders_today"] == stats["unpaid_bills"] == 0
    login("admin")
    page = client.get("/admin/")
    assert b"No orders yet" in page.data and b"NPR 0" in page.data


# --------------------------------------------------------------------- stats
def test_revenue_sales_and_bill_counts(app):
    w = world()
    make_bill(w)                                                   # NPR 400 paid
    make_bill(w, (("Pizza", 55000, 1),), status="finalized", pay=20000)
    s = ds.today_stats(w.rid)
    assert s["revenue_paisa"] == 40000 + 20000
    assert s["sales_paisa"] == 40000 + 55000
    assert s["paid_bills_today"] == 1
    assert s["unpaid_bills"] == 1 and s["amount_due_paisa"] == 35000


def test_yesterdays_money_is_not_todays_revenue(app):
    w = world()
    yesterday = nepal(nepal_today() - timedelta(days=1))
    make_bill(w, when=yesterday)
    s = ds.today_stats(w.rid)
    assert s["revenue_paisa"] == 0 and s["sales_paisa"] == 0 and s["paid_bills_today"] == 0


def test_a_payment_today_on_an_older_bill_counts_as_todays_revenue(app):
    w = world()
    make_bill(w, status="finalized", pay=10000, when=nepal(nepal_today() - timedelta(days=2)),
              pay_when=utcnow())
    assert ds.today_stats(w.rid)["revenue_paisa"] == 10000


def test_draft_and_void_bills_are_ignored(app):
    w = world()
    make_bill(w, status="draft")
    make_bill(w, status="void")
    s = ds.today_stats(w.rid)
    assert s["sales_paisa"] == 0 and s["unpaid_bills"] == 0
    assert ds.daily_sales(w.rid)["values"][-1] == 0


def test_cancelled_orders_are_not_counted(app):
    w = world()
    make_bill(w)
    make_bill(w, order_status="cancelled")
    assert ds.today_stats(w.rid)["orders_today"] == 1


def test_table_counts(app):
    w = world()
    for number, active in (("1", True), ("2", True), ("3", True), ("4", False)):
        db.session.add(RestaurantTable(restaurant_id=w.rid, table_number=number, is_active=active))
    db.session.commit()
    busy = db.session.scalar(db.select(RestaurantTable).filter_by(table_number="1"))
    db.session.add(TableSession(restaurant_id=w.rid, table_id=busy.id, access_verified=True))
    db.session.commit()
    s = ds.today_stats(w.rid)
    assert (s["active_tables"], s["tables_in_use"], s["available_tables"]) == (3, 1, 2)


def test_waiting_bill_requests(app):
    w = world()
    bill_id = make_bill(w, status="finalized")
    session_id = db.session.get(Bill, bill_id).session_id
    db.session.add(BillRequest(restaurant_id=w.rid, session_id=session_id, request_code="BR-1",
                               customer_name="Hari", customer_phone="+9779841234567"))
    db.session.commit()
    assert ds.today_stats(w.rid)["bill_requests"] == 1
    db.session.execute(db.update(BillRequest).values(status="handled"))
    db.session.commit()
    assert ds.today_stats(w.rid)["bill_requests"] == 0


def test_other_restaurants_are_never_counted(app):
    w = world()
    make_bill(w, rid=other_cafe())
    s = ds.today_stats(w.rid)
    assert s["revenue_paisa"] == 0 and s["orders_today"] == 0
    assert ds.popular_items(w.rid) == [] and sum(ds.daily_sales(w.rid)["values"]) == 0


# ------------------------------------------------------------------- charts
def test_daily_series_has_30_days_and_todays_sales_last(app):
    w = world()
    make_bill(w, (("Cold Coffee", 20000, 2),))
    series = ds.daily_sales(w.rid)
    assert len(series["labels"]) == len(series["values"]) == 30
    assert series["values"][-1] == 400 and sum(series["values"][:-1]) == 0
    assert series["labels"][-1] == nepal_today().strftime("%d %b")


def test_old_sales_appear_in_monthly_but_not_daily(app):
    w = world()
    make_bill(w, when=nepal(nepal_today() - timedelta(days=45)))
    assert sum(ds.daily_sales(w.rid)["values"]) == 0
    monthly = ds.monthly_sales(w.rid)
    assert len(monthly["labels"]) == 12 and sum(monthly["values"]) == 400


def test_bills_land_on_the_right_nepal_day(app):
    w = world()
    today = nepal_today()
    make_bill(w, when=nepal(today - timedelta(days=1), hour=23))
    make_bill(w, when=nepal(today, hour=0))
    values = ds.daily_sales(w.rid)["values"]
    assert values[-2] == 400 and values[-1] == 400


def test_popular_items_are_ranked_and_cancelled_orders_ignored(app):
    w = world()
    make_bill(w, (("Momo", 15000, 5), ("Coffee", 20000, 2)))
    make_bill(w, (("Momo", 15000, 1), ("Pizza", 55000, 3)))
    make_bill(w, (("Pizza", 55000, 50),), order_status="cancelled")
    assert ds.popular_items(w.rid) == [
        ("Momo", 6, 90000), ("Pizza", 3, 165000), ("Coffee", 2, 40000)]


# --------------------------------------------------------------------- page
def test_page_has_charts_data_and_scripts(app, client, login):
    w = world()
    make_bill(w)
    login("admin")
    html = client.get("/admin/").data.decode()
    for text in ('id="chart-daily"', 'id="chart-monthly"', "vendor/chart.umd.js",
                 "js/dashboard.js", "Most popular items", "Unpaid bills"):
        assert text in html, text
    data = json.loads(re.search(
        r'<script id="dash-data" type="application/json">(.*?)</script>', html, re.S).group(1))
    assert data["currency"] == "NPR" and data["daily"]["values"][-1] == 400
    assert "innerHTML" not in client.get("/static/js/dashboard.js").data.decode()


def test_item_names_are_escaped_on_the_page(app, client, login):
    w = world()
    make_bill(w, (("<script>alert(1)</script>", 100, 1),))
    login("admin")
    html = client.get("/admin/").data.decode()
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html