"""Table management logic: names, status, QR tokens, history."""
import re
import secrets

from sqlalchemy import and_, func

from ..extensions import db
from ..models import (
    OPEN_SESSION_STATUSES, ORDER_CANCELLED, AccessLog, Order, OrderItem,
    Restaurant, RestaurantTable, TableSession, utcnow,
)

# Letters, digits, spaces, hyphens. Starts with a letter or digit. Max 20 characters.
TABLE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 \-]{0,19}$")


class TableError(Exception):
    """A rule was broken. The message is safe to show to staff."""


def clean_table_number(raw):
    number = " ".join((raw or "").split())
    if not number:
        raise TableError("Enter a table number.")
    if not TABLE_PATTERN.match(number):
        raise TableError(
            "Use letters, numbers, spaces or hyphens only (up to 20 characters), "
            "for example 05, A1 or Garden 3."
        )
    return number


def _natural_key(table):
    """Sort 2 before 10, and A2 before A10."""
    parts = re.split(r"(\d+)", table.table_number.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def list_tables(restaurant_id):
    tables = db.session.scalars(
        db.select(RestaurantTable).where(RestaurantTable.restaurant_id == restaurant_id)
    ).all()
    return sorted(tables, key=_natural_key)


def get_table(restaurant_id, table_id):
    """Returns the table ONLY if it belongs to this restaurant, else None."""
    return db.session.scalar(
        db.select(RestaurantTable).where(
            RestaurantTable.id == table_id,
            RestaurantTable.restaurant_id == restaurant_id,
        )
    )


def find_by_qr_token(token):
    """Used when a customer opens a QR link. Returns (table, restaurant) or None."""
    if not token or len(token) > 64:
        return None
    table = db.session.scalar(
        db.select(RestaurantTable).where(RestaurantTable.qr_token == token)
    )
    if table is None:
        return None
    restaurant = db.session.get(Restaurant, table.restaurant_id)
    if restaurant is None or not restaurant.is_active:
        return None
    return table, restaurant


def open_sessions_by_table(restaurant_id):
    """{table_id: session_status} for tables that are in use right now."""
    rows = db.session.execute(
        db.select(TableSession.table_id, TableSession.session_status).where(
            TableSession.restaurant_id == restaurant_id,
            TableSession.session_status.in_(OPEN_SESSION_STATUSES),
        )
    ).all()
    return {table_id: status for table_id, status in rows}


def open_session_status(table):
    return db.session.scalar(
        db.select(TableSession.session_status).where(
            TableSession.table_id == table.id,
            TableSession.session_status.in_(OPEN_SESSION_STATUSES),
        )
    )


def _number_taken(restaurant_id, number, exclude_id=None):
    query = db.select(RestaurantTable.id).where(
        RestaurantTable.restaurant_id == restaurant_id,
        func.lower(RestaurantTable.table_number) == number.lower(),
    )
    if exclude_id is not None:
        query = query.where(RestaurantTable.id != exclude_id)
    return db.session.scalar(query) is not None


def create_table(restaurant_id, raw_number):
    number = clean_table_number(raw_number)
    if _number_taken(restaurant_id, number):
        raise TableError(f'Table "{number}" already exists.')
    table = RestaurantTable(restaurant_id=restaurant_id, table_number=number)
    db.session.add(table)
    db.session.flush()  # assigns the id and the random QR token
    return table


def rename_table(table, raw_number):
    """Renames the table and returns the OLD number. The QR code does not change."""
    number = clean_table_number(raw_number)
    if _number_taken(table.restaurant_id, number, exclude_id=table.id):
        raise TableError(f'Table "{number}" already exists.')
    old = table.table_number
    table.table_number = number
    return old


def toggle_table(table):
    """Activate or deactivate. A table in use cannot be deactivated."""
    if table.is_active:
        if open_session_status(table):
            raise TableError(
                f"Table {table.table_number} is in use. "
                "Close its session before deactivating it."
            )
        table.is_active = False
    else:
        table.is_active = True
    return table.is_active


def regenerate_qr(table):
    """Give the table a brand-new token. The old printed QR stops working."""
    table.qr_token = secrets.token_urlsafe(16)
    table.qr_regenerated_at = utcnow()


def delete_table(table):
    """Delete only if the table has no history at all."""
    sessions = db.session.scalar(
        db.select(func.count()).select_from(TableSession).where(TableSession.table_id == table.id)
    )
    logs = db.session.scalar(
        db.select(func.count()).select_from(AccessLog).where(AccessLog.table_id == table.id)
    )
    if sessions or logs:
        raise TableError(
            f"Table {table.table_number} has history that is kept for your records, "
            "so it cannot be deleted. Deactivate it instead."
        )
    db.session.delete(table)


def list_sessions(table, limit=50):
    """Recent sessions of a table: [(session, order_count, total_paisa)].

    Cancelled orders are not counted in the order count or the total.
    """
    rows = db.session.execute(
        db.select(
            TableSession,
            func.count(func.distinct(Order.id)),
            func.coalesce(func.sum(OrderItem.line_total_paisa), 0),
        )
        .outerjoin(
            Order,
            and_(Order.session_id == TableSession.id, Order.status != ORDER_CANCELLED),
        )
        .outerjoin(OrderItem, OrderItem.order_id == Order.id)
        .where(
            TableSession.table_id == table.id,
            TableSession.restaurant_id == table.restaurant_id,
        )
        .group_by(TableSession.id)
        .order_by(TableSession.started_at.desc(), TableSession.id.desc())
        .limit(limit)
    ).all()
    return [(session, int(count), int(total)) for session, count, total in rows]