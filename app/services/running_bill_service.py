"""The running bill of a table session, the final bill view, and bill requests."""
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload, selectinload

from ..extensions import db
from ..models import (
    BILL_FINALIZED, BILL_PAID, ORDER_CANCELLED, SESSION_ACTIVE,
    SESSION_BILL_REQUESTED, SESSION_CLOSED, Bill, BillRequest, Order, Payment,
    TableSession, utcnow,
)
from ..utils.phone import clean_person_name, normalize_nepal_mobile
from ..utils.timefmt import nepal_today, to_nepal_time
from . import bill_calc, session_service

STATUS_LABELS = {
    "received": "Order received", "accepted": "Accepted", "preparing": "Preparing",
    "ready": "Ready", "served": "Served", "cancelled": "Cancelled",
}
METHOD_LABELS = {
    "cash": "Cash", "esewa": "eSewa", "khalti": "Khalti",
    "bank_transfer": "Bank transfer", "card": "Card", "other": "Other",
}
RECEIPT_WINDOW = timedelta(hours=6)    # how long a phone can still open its closed bill


class BillRequestError(Exception):
    """Refused. `message` is safe to show to the customer."""

    def __init__(self, message, code, status=400, errors=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.errors = errors or {}


def find_request(session_id):
    return db.session.scalar(
        db.select(BillRequest).where(BillRequest.session_id == session_id))


def session_for_device(table_id, device_id):
    """The table's open session, but ONLY if this phone has ordered in it."""
    session = session_service.find_open_session(table_id)
    if session is None or not device_id:
        return None
    ordered = db.session.scalar(
        db.select(Order.id).where(
            Order.session_id == session.id, Order.device_id == device_id).limit(1))
    return session if ordered else None


def session_for_device_or_recent(table_id, device_id):
    """The open session this phone ordered in, else this phone's most recently
    closed session (within RECEIPT_WINDOW) so it can still see its bill and receipt."""
    if not device_id:
        return None
    open_session = session_for_device(table_id, device_id)
    if open_session is not None:
        return open_session
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - RECEIPT_WINDOW
    return db.session.scalar(
        db.select(TableSession)
        .join(Order, Order.session_id == TableSession.id)
        .where(TableSession.table_id == table_id,
               TableSession.session_status == SESSION_CLOSED,
               TableSession.closed_at >= cutoff,
               Order.device_id == device_id)
        .order_by(TableSession.closed_at.desc(), TableSession.id.desc())
        .limit(1))


def session_orders(session_id):
    return db.session.scalars(
        db.select(Order).options(selectinload(Order.items))
        .where(Order.session_id == session_id)
        .order_by(Order.placed_at, Order.id)).all()


def _counted(orders):
    return [o for o in orders if o.status != ORDER_CANCELLED]


def _subtotal(orders):
    return sum(i.line_total_paisa for o in _counted(orders) for i in o.items)


def totals_for(orders, settings):
    return bill_calc.calculate(_subtotal(orders), settings.tax_bp, settings.service_charge_bp)


def _order_view(order):
    items = sorted(order.items, key=lambda i: i.id)
    return {
        "number": order.order_number,
        "status": order.status,
        "status_label": STATUS_LABELS.get(order.status, order.status),
        "cancelled": order.status == ORDER_CANCELLED,
        "placed_label": to_nepal_time(order.placed_at, "%I:%M %p"),
        "total_paisa": sum(i.line_total_paisa for i in items),
        "items": [{
            "name": i.item_name_snapshot, "qty": i.quantity,
            "unit_price_paisa": i.unit_price_paisa,
            "line_total_paisa": i.line_total_paisa,
            "note": i.special_instructions or "",
        } for i in items],
    }


def final_bill_view(session_id):
    """The frozen bill for the customer's phone, or None before staff finalise.

    Never includes staff names, discount reasons or phone numbers.
    """
    bill = db.session.scalar(db.select(Bill).where(Bill.session_id == session_id))
    if bill is None or bill.status not in (BILL_FINALIZED, BILL_PAID):
        return None
    payments = db.session.scalars(
        db.select(Payment).where(Payment.bill_id == bill.id)
        .order_by(Payment.confirmed_at, Payment.id)).all()
    paid = sum(p.amount_paisa for p in payments)
    return {
        "number": bill.bill_number,
        "status": bill.status,
        "totals": {
            "subtotal_paisa": bill.subtotal_paisa,
            "discount_paisa": bill.discount_paisa,
            "service_charge_paisa": bill.service_charge_paisa,
            "tax_paisa": bill.tax_paisa,
            "grand_total_paisa": bill.grand_total_paisa,
            "tax_bp": bill.tax_bp_applied,
            "service_charge_bp": bill.service_charge_bp_applied,
        },
        "paid_paisa": paid,
        "due_paisa": max(0, bill.grand_total_paisa - paid),
        "payments": [{"method": METHOD_LABELS.get(p.method, p.method),
                      "amount_paisa": p.amount_paisa} for p in payments],
    }


def bill_payload(session, settings):
    """What the customer's phone shows. Never includes names or phone numbers."""
    orders = session_orders(session.id)
    request = find_request(session.id)
    final = final_bill_view(session.id)
    totals = final.pop("totals") if final else totals_for(orders, settings)
    can_request = (
        request is None and bool(_counted(orders))
        and session.session_status in (SESSION_ACTIVE, SESSION_BILL_REQUESTED))
    return {
        "orders": [_order_view(o) for o in orders],
        "totals": totals,
        "final_bill": final,
        "session_status": session.session_status,
        "bill_request": {"code": request.request_code} if request else None,
        "can_request": can_request,
    }


def _new_code():
    return f"BR-{nepal_today():%y%m%d}-{secrets.token_hex(2).upper()}"


def request_bill(session, raw_name, raw_phone):
    """Create the session's bill request. Returns (request, created).

    Asking twice returns the first request. If two taps race, the database's
    unique rule on session_id refuses the second insert and we return the winner.
    """
    session_id = session.id
    existing = find_request(session_id)
    if existing is not None:
        return existing, False

    errors = {}
    name = phone = None
    try:
        name = clean_person_name(raw_name)
    except ValueError as error:
        errors["name"] = str(error)
    try:
        phone = normalize_nepal_mobile(raw_phone)
    except ValueError as error:
        errors["phone"] = str(error)
    if errors:
        raise BillRequestError("Please correct the highlighted fields.",
                               "invalid_details", 400, errors)

    if not _counted(session_orders(session_id)):
        raise BillRequestError("There is nothing to bill yet. Place an order first.",
                               "no_orders", 409)

    for _attempt in range(5):
        try:
            session.customer_name = name
            session.customer_phone = phone
            if session.session_status == SESSION_ACTIVE:
                session.session_status = SESSION_BILL_REQUESTED
            session.bill_requested_at = utcnow()
            request = BillRequest(
                restaurant_id=session.restaurant_id, session_id=session_id,
                request_code=_new_code(), customer_name=name, customer_phone=phone)
            db.session.add(request)
            db.session.commit()
            return request, True
        except IntegrityError:
            db.session.rollback()          # undoes the session changes too
            winner = find_request(session_id)
            if winner is not None:
                return winner, False
            # otherwise the code collided: loop and make a new one
    raise BillRequestError("The cafe is busy. Please try again in a moment.", "busy", 503)


def pending_requests(restaurant_id, settings, limit=50):
    """For the counter: pending requests with the estimated total."""
    rows = db.session.scalars(
        db.select(BillRequest)
        .options(joinedload(BillRequest.session).joinedload(TableSession.table))
        .where(BillRequest.restaurant_id == restaurant_id, BillRequest.status == "pending")
        .order_by(BillRequest.requested_at, BillRequest.id).limit(limit)).all()
    result = []
    for row in rows:
        orders = session_orders(row.session_id)
        result.append({
            "id": row.id,
            "session_id": row.session_id,
            "code": row.request_code,
            "table": row.session.table.table_number,
            "name": row.customer_name,
            "phone": row.customer_phone,
            "requested_label": to_nepal_time(row.requested_at, "%I:%M %p"),
            "order_count": len(_counted(orders)),
            "estimated_total_paisa": totals_for(orders, settings)["grand_total_paisa"],
        })
    return result