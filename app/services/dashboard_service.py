"""Numbers and chart data for the admin dashboard. Days are Nepal days (UTC+5:45)."""
from datetime import datetime, time, timedelta

from sqlalchemy import func

from ..extensions import db
from ..models import (
    BILL_FINALIZED, BILL_PAID, OPEN_SESSION_STATUSES, ORDER_CANCELLED, Bill,
    BillRequest, Order, OrderItem, Payment, RestaurantTable, TableSession,
)
from ..utils.timefmt import nepal_today
from . import stock_service

NEPAL_OFFSET = timedelta(hours=5, minutes=45)
FINAL = (BILL_FINALIZED, BILL_PAID)


def _bounds(first_day, day_after_last):
    """Nepal days -> the UTC range the database stores."""
    return (datetime.combine(first_day, time.min) - NEPAL_OFFSET,
            datetime.combine(day_after_last, time.min) - NEPAL_OFFSET)


def _number(query):
    return db.session.scalar(query) or 0


def today_stats(restaurant_id):
    today = nepal_today()
    start, end = _bounds(today, today + timedelta(days=1))

    revenue = _number(db.select(func.sum(Payment.amount_paisa)).where(
        Payment.restaurant_id == restaurant_id,
        Payment.confirmed_at >= start, Payment.confirmed_at < end))
    sales = _number(db.select(func.sum(Bill.grand_total_paisa)).where(
        Bill.restaurant_id == restaurant_id, Bill.status.in_(FINAL),
        Bill.finalized_at >= start, Bill.finalized_at < end))
    paid_today = _number(db.select(func.count()).select_from(Bill).where(
        Bill.restaurant_id == restaurant_id, Bill.status == BILL_PAID,
        Bill.paid_at >= start, Bill.paid_at < end))
    orders_today = _number(db.select(func.count()).select_from(Order).where(
        Order.restaurant_id == restaurant_id, Order.order_date == today,
        Order.status != ORDER_CANCELLED))

    unpaid = db.session.execute(
        db.select(Bill.id, Bill.grand_total_paisa).where(
            Bill.restaurant_id == restaurant_id, Bill.status == BILL_FINALIZED)).all()
    paid_by_bill = {}
    if unpaid:
        paid_by_bill = dict(db.session.execute(
            db.select(Payment.bill_id, func.sum(Payment.amount_paisa))
            .where(Payment.bill_id.in_([b for b, _ in unpaid]))
            .group_by(Payment.bill_id)).all())
    amount_due = sum(max(0, total - paid_by_bill.get(bill_id, 0)) for bill_id, total in unpaid)

    active_tables = _number(db.select(func.count()).select_from(RestaurantTable).where(
        RestaurantTable.restaurant_id == restaurant_id, RestaurantTable.is_active.is_(True)))
    in_use = _number(db.select(func.count()).select_from(TableSession).where(
        TableSession.restaurant_id == restaurant_id,
        TableSession.session_status.in_(OPEN_SESSION_STATUSES)))
    waiting = _number(db.select(func.count()).select_from(BillRequest).where(
        BillRequest.restaurant_id == restaurant_id, BillRequest.status == "pending"))

    return {
        "revenue_paisa": revenue, "sales_paisa": sales, "paid_bills_today": paid_today,
        "orders_today": orders_today, "unpaid_bills": len(unpaid),
        "amount_due_paisa": amount_due, "bill_requests": waiting,
        "active_tables": active_tables, "tables_in_use": in_use,
        "available_tables": max(0, active_tables - in_use),
        "low_stock": stock_service.low_count(restaurant_id),
    }


def _bills_between(restaurant_id, start, end):
    return db.session.execute(
        db.select(Bill.finalized_at, Bill.grand_total_paisa).where(
            Bill.restaurant_id == restaurant_id, Bill.status.in_(FINAL),
            Bill.finalized_at >= start, Bill.finalized_at < end)).all()


def daily_sales(restaurant_id, days=30):
    """Sales billed per Nepal day, oldest first. Values are in whole currency units."""
    today = nepal_today()
    first = today - timedelta(days=days - 1)
    totals = {}
    for moment, grand in _bills_between(restaurant_id, *_bounds(first, today + timedelta(days=1))):
        day = (moment + NEPAL_OFFSET).date()
        totals[day] = totals.get(day, 0) + grand
    series = [first + timedelta(days=i) for i in range(days)]
    return {"labels": [d.strftime("%d %b") for d in series],
            "values": [totals.get(d, 0) / 100 for d in series]}


def monthly_sales(restaurant_id, months=12):
    """Sales billed per Nepal month, oldest first."""
    today = nepal_today()
    keys, year, month = [], today.year, today.month
    for _ in range(months):
        keys.append((year, month))
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    keys.reverse()
    first = today.replace(year=keys[0][0], month=keys[0][1], day=1)
    totals = {}
    for moment, grand in _bills_between(restaurant_id, *_bounds(first, today + timedelta(days=1))):
        local = moment + NEPAL_OFFSET
        key = (local.year, local.month)
        totals[key] = totals.get(key, 0) + grand
    return {"labels": [datetime(y, m, 1).strftime("%b %Y") for y, m in keys],
            "values": [totals.get(k, 0) / 100 for k in keys]}


def popular_items(restaurant_id, days=30, limit=8):
    """[(name, quantity, revenue_paisa)] for orders placed in the last `days` days."""
    today = nepal_today()
    start, _ = _bounds(today - timedelta(days=days - 1), today + timedelta(days=1))
    quantity = func.sum(OrderItem.quantity)
    rows = db.session.execute(
        db.select(OrderItem.item_name_snapshot, quantity, func.sum(OrderItem.line_total_paisa))
        .select_from(OrderItem).join(Order, OrderItem.order_id == Order.id)
        .where(Order.restaurant_id == restaurant_id, Order.status != ORDER_CANCELLED,
               Order.placed_at >= start)
        .group_by(OrderItem.item_name_snapshot)
        .order_by(quantity.desc(), OrderItem.item_name_snapshot).limit(limit)).all()
    return [(name, int(qty), int(revenue)) for name, qty, revenue in rows]