"""What the counter and kitchen boards show."""
from sqlalchemy import func
from sqlalchemy.orm import joinedload, selectinload

from ..extensions import db
from ..models import (
    OPEN_SESSION_STATUSES, ORDER_ACCEPTED, ORDER_CANCELLED, ORDER_PREPARING,
    ORDER_READY, ORDER_RECEIVED, Order, TableSession,
)
from ..utils.timefmt import nepal_today, to_nepal_time
from . import stock_service, table_service

ACTIVE_STATUSES = (ORDER_RECEIVED, ORDER_ACCEPTED, ORDER_PREPARING, ORDER_READY)
KITCHEN_STATUSES = (ORDER_ACCEPTED, ORDER_PREPARING, ORDER_READY)

STATE_LABELS = {
    "available": "Available",
    "occupied": "Occupied",
    "new_order": "New order",
    "preparing": "Preparing",
    "ready": "Ready to serve",
    "bill_requested": "Bill requested",
    "payment_pending": "Payment pending",
}


def board_orders(restaurant_id, statuses, limit=200):
    """Orders in the given statuses, oldest first (the longest wait is on top)."""
    return db.session.scalars(
        db.select(Order)
        .options(selectinload(Order.items),
                 joinedload(Order.session).joinedload(TableSession.table))
        .where(Order.restaurant_id == restaurant_id, Order.status.in_(statuses))
        .order_by(Order.placed_at, Order.id)
        .limit(limit)
    ).all()


def serialize_order(order, include_prices):
    items = sorted(order.items, key=lambda i: i.id)
    data = {
        "id": order.id,
        "number": order.order_number,
        "status": order.status,
        "table": order.session.table.table_number,
        "placed_label": to_nepal_time(order.placed_at, "%I:%M %p"),
        "placed_at": order.placed_at.isoformat() + "Z",
        "items": [{"qty": i.quantity, "name": i.item_name_snapshot,
                   "note": i.special_instructions or ""} for i in items],
    }
    if include_prices:
        data["total_paisa"] = sum(i.line_total_paisa for i in items)
    return data


def counts(restaurant_id):
    rows = db.session.execute(
        db.select(Order.status, func.count())
        .where(Order.restaurant_id == restaurant_id, Order.status.in_(ACTIVE_STATUSES))
        .group_by(Order.status)
    ).all()
    by_status = dict(rows)
    orders_today = db.session.scalar(
        db.select(func.count()).select_from(Order).where(
            Order.restaurant_id == restaurant_id,
            Order.order_date == nepal_today(),
            Order.status != ORDER_CANCELLED,
        )
    )
    tables_in_use = db.session.scalar(
        db.select(func.count()).select_from(TableSession).where(
            TableSession.restaurant_id == restaurant_id,
            TableSession.session_status.in_(OPEN_SESSION_STATUSES),
        )
    )
    return {
        "new": by_status.get(ORDER_RECEIVED, 0),
        "kitchen": by_status.get(ORDER_ACCEPTED, 0) + by_status.get(ORDER_PREPARING, 0),
        "ready": by_status.get(ORDER_READY, 0),
        "orders_today": orders_today,
        "tables_in_use": tables_in_use,
        "low_stock": stock_service.low_count(restaurant_id),
    }


def derive_table_state(session_status, order_statuses):
    """A table's state is worked out from its session and orders, never stored."""
    if session_status == "bill_requested":
        return "bill_requested"
    if session_status == "payment_pending":
        return "payment_pending"
    if ORDER_RECEIVED in order_statuses:
        return "new_order"
    if order_statuses & {ORDER_ACCEPTED, ORDER_PREPARING}:
        return "preparing"
    if ORDER_READY in order_statuses:
        return "ready"
    return "occupied"


def table_states(restaurant_id):
    """[{id, number, state, label, session_id}] for every active table."""
    rows = db.session.execute(
        db.select(TableSession.id, TableSession.table_id,
                  TableSession.session_status, Order.status)
        .select_from(TableSession)
        .outerjoin(Order, Order.session_id == TableSession.id)
        .where(TableSession.restaurant_id == restaurant_id,
               TableSession.session_status.in_(OPEN_SESSION_STATUSES))
    ).all()

    sessions = {}
    for session_id, table_id, session_status, order_status in rows:
        entry = sessions.setdefault(table_id, [session_status, set(), session_id])
        if order_status:
            entry[1].add(order_status)

    result = []
    for table in table_service.list_tables(restaurant_id):
        if not table.is_active:
            continue
        if table.id in sessions:
            session_status, order_statuses, session_id = sessions[table.id]
            state = derive_table_state(session_status, order_statuses)
        else:
            state, session_id = "available", None
        result.append({"id": table.id, "number": table.table_number,
                       "state": state, "label": STATE_LABELS[state],
                       "session_id": session_id})
    return result