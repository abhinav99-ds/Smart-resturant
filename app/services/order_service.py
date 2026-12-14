"""Placing orders: validation, server-side pricing, sessions, numbering and retries."""
import re
import time
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, OperationalError

from ..extensions import db
from ..models import (
    ORDER_RECEIVED, SESSION_PAYMENT_PENDING, Category, MenuItem, Order,
    OrderItem, OrderStatusHistory, TableSession, utcnow,
)
from ..utils.timefmt import nepal_today
from . import session_service

MAX_LINES = 30        # different items in one order
MAX_QTY = 20          # of one item
NOTE_MAX = 255
MAX_ATTEMPTS = 5
KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{8,100}")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class OrderError(Exception):
    """The order was refused. `message` is safe to show to the customer."""

    def __init__(self, message, code="invalid_order", status=400, **extra):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.extra = extra


@dataclass(frozen=True)
class OrderLine:
    item_id: int
    qty: int
    note: Optional[str]


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def parse_lines(raw):
    """Check the cart the browser sent. Only ids, quantities and notes are read."""
    if not isinstance(raw, list) or not raw:
        raise OrderError("Your cart is empty.", "empty_cart")
    if len(raw) > MAX_LINES:
        raise OrderError(f"An order can have at most {MAX_LINES} different items.",
                         "too_many_items")

    lines, seen = [], set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise OrderError("Some cart items could not be read. Please refresh the page.",
                             "bad_item")

        item_id = entry.get("id")
        if isinstance(item_id, str) and item_id.isascii() and item_id.isdigit() and len(item_id) <= 9:
            item_id = int(item_id)          # the browser sends ids as text
        if not _is_int(item_id) or item_id <= 0:
            raise OrderError("Some cart items could not be read. Please refresh the page.",
                             "bad_item")

        qty = entry.get("qty")
        if not _is_int(qty) or not 1 <= qty <= MAX_QTY:
            raise OrderError(f"Quantity must be between 1 and {MAX_QTY}.", "bad_quantity")

        if item_id in seen:
            raise OrderError("Each item can appear only once. Please refresh the page.",
                             "duplicate_item")
        seen.add(item_id)

        note = entry.get("note")
        if note is None:
            note = ""
        if not isinstance(note, str):
            raise OrderError("Special instructions must be text.", "bad_note")
        note = " ".join(_CONTROL_CHARS.sub(" ", note).split())
        if len(note) > NOTE_MAX:
            raise OrderError(f"Special instructions can be at most {NOTE_MAX} characters.",
                             "note_too_long")

        lines.append(OrderLine(item_id, qty, note or None))
    return lines


def clean_key(raw):
    """The random key the browser makes once per order attempt."""
    if not isinstance(raw, str) or not KEY_PATTERN.fullmatch(raw):
        raise OrderError("Could not verify this order. Please refresh the page and try again.",
                         "bad_key")
    return raw


def orderable_items(restaurant_id, item_ids):
    """{id: MenuItem} for items a customer may really order right now."""
    rows = db.session.scalars(
        db.select(MenuItem)
        .join(Category, MenuItem.category_id == Category.id)
        .where(
            MenuItem.id.in_(item_ids),
            MenuItem.restaurant_id == restaurant_id,
            Category.restaurant_id == restaurant_id,
            Category.is_active.is_(True),
            MenuItem.is_deleted.is_(False),
            MenuItem.is_available.is_(True),
        )
    ).all()
    return {item.id: item for item in rows}


def next_order_number(restaurant_id, day):
    """#1, #2, #3 ... restarting every day. A collision is caught by the database."""
    last = db.session.scalar(
        db.select(func.max(Order.order_number)).where(
            Order.restaurant_id == restaurant_id, Order.order_date == day
        )
    )
    return (last or 0) + 1


def order_payload(order):
    """What we send back to the phone."""
    items = sorted(order.items, key=lambda i: i.id)
    return {
        "number": order.order_number,
        "status": order.status,
        "total_paisa": sum(i.line_total_paisa for i in items),
        "placed_at": order.placed_at.isoformat() + "Z",
        "items": [
            {
                "name": i.item_name_snapshot,
                "qty": i.quantity,
                "unit_price_paisa": i.unit_price_paisa,
                "line_total_paisa": i.line_total_paisa,
                "note": i.special_instructions or "",
            }
            for i in items
        ],
    }


def place_order(restaurant_id, table_id, method, device_id, raw_items, raw_key):
    """Create one order. Returns (payload, replayed).

    `replayed` is True when this exact order was already saved (a double tap or
    a retry after a lost reply), so nothing new was created.
    """
    lines = parse_lines(raw_items)
    stored_key = f"{restaurant_id}:{clean_key(raw_key)}"

    for attempt in range(MAX_ATTEMPTS):
        try:
            existing = db.session.scalar(
                db.select(Order).where(Order.idempotency_key == stored_key)
            )
            if existing is not None:
                if existing.restaurant_id != restaurant_id or existing.device_id != device_id:
                    raise OrderError("This order reference was already used. "
                                     "Please refresh the page.", "key_conflict", 409)
                return order_payload(existing), True

            menu = orderable_items(restaurant_id, [line.item_id for line in lines])
            missing = [line.item_id for line in lines if line.item_id not in menu]
            if missing:
                raise OrderError(
                    "Some items are no longer available. Please review your cart.",
                    "items_unavailable", 409, unavailable_ids=missing)

            session, _created = session_service.get_or_create_session(
                restaurant_id, table_id, method)
            if session.session_status == SESSION_PAYMENT_PENDING:
                raise OrderError(
                    "Your bill is being finalised, so new orders cannot be added. "
                    "Please ask a member of staff.", "bill_finalising", 409)

            today = nepal_today()
            order = Order(
                restaurant_id=restaurant_id,
                session_id=session.id,
                order_date=today,
                order_number=next_order_number(restaurant_id, today),
                status=ORDER_RECEIVED,
                verification_method=method,
                device_id=device_id,
                idempotency_key=stored_key,
            )
            for line in lines:
                item = menu[line.item_id]            # price comes from the database
                order.items.append(OrderItem(
                    menu_item_id=item.id,
                    item_name_snapshot=item.name,
                    unit_price_paisa=item.price_paisa,
                    quantity=line.qty,
                    line_total_paisa=item.price_paisa * line.qty,
                    special_instructions=line.note,
                ))
            session.last_order_at = utcnow()
            db.session.add(order)
            db.session.flush()
            # We now hold the database write lock. If staff finalised the bill a moment
            # ago, this order must not be added to it.
            latest = db.session.scalar(
                db.select(TableSession.session_status).where(TableSession.id == session.id))
            if latest == SESSION_PAYMENT_PENDING:
                raise OrderError(
                    "Your bill is being finalised, so new orders cannot be added. "
                    "Please ask a member of staff.", "bill_finalising", 409)
            db.session.add(OrderStatusHistory(
                order_id=order.id, old_status=None, new_status=ORDER_RECEIVED))
            db.session.commit()
            return order_payload(order), False

        except OrderError:
            db.session.rollback()
            raise
        except IntegrityError:
            # Another phone won a race (same session or same order number). Start over.
            db.session.rollback()
        except OperationalError as error:
            db.session.rollback()
            if "locked" not in str(error).lower():
                raise
            time.sleep(0.05 * (attempt + 1))        # database briefly busy: wait, retry

    raise OrderError("The cafe is busy right now. Please try again in a moment.", "busy", 503)