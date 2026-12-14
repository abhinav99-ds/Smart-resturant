"""Order history, payment history and table usage (read-only). Days are Nepal days."""
from datetime import date, datetime, time, timedelta
from math import ceil

from sqlalchemy import func

from ..extensions import db
from ..models import (
    BILL_FINALIZED, BILL_PAID, ORDER_CANCELLED, Bill, Order, OrderItem, Payment,
    RestaurantTable, TableSession, User,
)
from ..utils.timefmt import nepal_today
from . import table_service

NEPAL_OFFSET = timedelta(hours=5, minutes=45)
FINAL = (BILL_FINALIZED, BILL_PAID)
PER_PAGE = 50
MIN_YEAR = 2020
MAX_DAYS = 366


class HistoryError(Exception):
    """A filter was refused. The message is safe to show to staff."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def default_range():
    today = nepal_today()
    return today - timedelta(days=6), today


def parse_range(raw_from, raw_to):
    """Check the dates. Empty values mean 'use the default'. Returns (start, end)."""
    start, end = default_range()
    try:
        if raw_from:
            start = date.fromisoformat(raw_from.strip())
        if raw_to:
            end = date.fromisoformat(raw_to.strip())
    except (AttributeError, ValueError):
        raise HistoryError("Choose valid dates, for example 2026-12-01.")
    today = nepal_today()
    if start > end:
        raise HistoryError("The first date must not be after the last date.")
    if end > today or start.year < MIN_YEAR:
        raise HistoryError(f"Choose dates from {MIN_YEAR} up to today.")
    if (end - start).days >= MAX_DAYS:
        raise HistoryError("Choose a range of at most one year.")
    return start, end


def utc_bounds(start, end):
    """Nepal days -> the UTC range the database stores (end is inclusive)."""
    return (datetime.combine(start, time.min) - NEPAL_OFFSET,
            datetime.combine(end + timedelta(days=1), time.min) - NEPAL_OFFSET)


def _paging(total, page, per_page):
    pages = max(1, ceil(total / per_page))
    return min(max(page, 1), pages), pages


# ------------------------------------------------------------------- orders
def orders_page(restaurant_id, start, end, table_id=None, status=None, page=1, per_page=PER_PAGE):
    lo, hi = utc_bounds(start, end)
    conds = [Order.restaurant_id == restaurant_id, Order.placed_at >= lo, Order.placed_at < hi]
    if table_id:
        conds.append(TableSession.table_id == table_id)
    if status:
        conds.append(Order.status == status)

    total = db.session.scalar(
        db.select(func.count(Order.id)).select_from(Order)
        .join(TableSession, TableSession.id == Order.session_id).where(*conds)) or 0
    page, pages = _paging(total, page, per_page)

    rows = db.session.execute(
        db.select(Order.id, Order.order_number, Order.status, Order.placed_at,
                  Order.session_id, RestaurantTable.table_number,
                  func.count(OrderItem.id).label("item_count"),
                  func.coalesce(func.sum(OrderItem.line_total_paisa), 0).label("total_paisa"))
        .select_from(Order)
        .join(TableSession, TableSession.id == Order.session_id)
        .join(RestaurantTable, RestaurantTable.id == TableSession.table_id)
        .outerjoin(OrderItem, OrderItem.order_id == Order.id)
        .where(*conds)
        .group_by(Order.id, RestaurantTable.table_number)
        .order_by(Order.placed_at.desc(), Order.id.desc())
        .limit(per_page).offset((page - 1) * per_page)).all()

    count, money = db.session.execute(
        db.select(func.count(func.distinct(Order.id)),
                  func.coalesce(func.sum(OrderItem.line_total_paisa), 0))
        .select_from(Order)
        .join(TableSession, TableSession.id == Order.session_id)
        .outerjoin(OrderItem, OrderItem.order_id == Order.id)
        .where(*conds, Order.status != ORDER_CANCELLED)).one()
    return {"rows": rows, "total": total, "page": page, "pages": pages,
            "summary": {"count": int(count), "total_paisa": int(money)}}


# ----------------------------------------------------------------- payments
def payments_page(restaurant_id, start, end, method=None, staff_id=None, page=1, per_page=PER_PAGE):
    lo, hi = utc_bounds(start, end)
    conds = [Payment.restaurant_id == restaurant_id,
             Payment.confirmed_at >= lo, Payment.confirmed_at < hi]
    if method:
        conds.append(Payment.method == method)
    if staff_id:
        conds.append(Payment.confirmed_by_user_id == staff_id)

    total = db.session.scalar(db.select(func.count(Payment.id)).where(*conds)) or 0
    page, pages = _paging(total, page, per_page)

    rows = db.session.execute(
        db.select(Payment.id, Payment.method, Payment.amount_paisa, Payment.reference_note,
                  Payment.confirmed_at, Bill.bill_number,
                  TableSession.id.label("session_id"), RestaurantTable.table_number,
                  User.full_name.label("staff"))
        .select_from(Payment)
        .join(Bill, Bill.id == Payment.bill_id)
        .join(TableSession, TableSession.id == Bill.session_id)
        .join(RestaurantTable, RestaurantTable.id == TableSession.table_id)
        .join(User, User.id == Payment.confirmed_by_user_id)
        .where(*conds)
        .order_by(Payment.confirmed_at.desc(), Payment.id.desc())
        .limit(per_page).offset((page - 1) * per_page)).all()

    by_method = [
        {"method": m, "count": int(c), "total_paisa": int(s)}
        for m, c, s in db.session.execute(
            db.select(Payment.method, func.count(), func.sum(Payment.amount_paisa))
            .where(*conds).group_by(Payment.method).order_by(Payment.method)).all()]
    return {"rows": rows, "total": total, "page": page, "pages": pages,
            "by_method": by_method,
            "summary": {"count": total, "total_paisa": sum(m["total_paisa"] for m in by_method)}}


# ------------------------------------------------------------- table usage
def table_usage(restaurant_id, start, end):
    """One entry per table. Sessions count on the day they started; voided ones are left out."""
    lo, hi = utc_bounds(start, end)
    sc = [TableSession.restaurant_id == restaurant_id, TableSession.started_at >= lo,
          TableSession.started_at < hi, TableSession.session_status != "voided"]

    sessions = dict(db.session.execute(
        db.select(TableSession.table_id, func.count()).where(*sc)
        .group_by(TableSession.table_id)).all())
    orders = dict(db.session.execute(
        db.select(TableSession.table_id, func.count(func.distinct(Order.id)))
        .select_from(TableSession).join(Order, Order.session_id == TableSession.id)
        .where(*sc, Order.status != ORDER_CANCELLED)
        .group_by(TableSession.table_id)).all())
    sales = dict(db.session.execute(
        db.select(TableSession.table_id, func.coalesce(func.sum(Bill.grand_total_paisa), 0))
        .select_from(TableSession).join(Bill, Bill.session_id == TableSession.id)
        .where(*sc, Bill.status.in_(FINAL))
        .group_by(TableSession.table_id)).all())

    minutes = {}
    for table_id, started, closed in db.session.execute(
            db.select(TableSession.table_id, TableSession.started_at, TableSession.closed_at)
            .where(*sc, TableSession.session_status == "closed",
                   TableSession.closed_at.is_not(None))).all():
        minutes.setdefault(table_id, []).append((closed - started).total_seconds() / 60)

    result = []
    for table in table_service.list_tables(restaurant_id):
        spans = minutes.get(table.id)
        result.append({
            "id": table.id, "number": table.table_number, "active": table.is_active,
            "sessions": int(sessions.get(table.id, 0)),
            "orders": int(orders.get(table.id, 0)),
            "sales_paisa": int(sales.get(table.id, 0)),
            "avg_minutes": round(sum(spans) / len(spans)) if spans else None,
        })
    return result