"""Staff billing: discounts, finalising, payments, reopening, closing and voiding.

Every change begins with a conditional database update ("only if the status is still X").
That takes the write lock and makes sure two staff members cannot both succeed.
"""
import re
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import (
    BILL_DRAFT, BILL_FINALIZED, BILL_PAID, BILL_VOID, OPEN_SESSION_STATUSES,
    ORDER_CANCELLED, ORDER_RECEIVED, PAYMENT_METHODS, ROLE_ADMIN, SESSION_ACTIVE,
    SESSION_BILL_REQUESTED, SESSION_CLOSED, SESSION_PAYMENT_PENDING, SESSION_VOIDED,
    Bill, BillRequest, Order, OrderStatusHistory, Payment, TableSession, utcnow,
)
from ..utils.money import format_money, rupees_to_paisa
from ..utils.timefmt import nepal_today
from . import bill_calc, running_bill_service
from .audit_service import log_action

CASHIER_MAX_DISCOUNT_BP = 2000          # cashiers may discount up to 20%; admins any amount
ACTIVE_ORDER_STATUSES = ("received", "accepted", "preparing", "ready")
AMOUNT = re.compile(r"\d{1,7}(\.\d{1,2})?")
PERCENT = re.compile(r"\d{1,3}(\.\d{1,2})?")


class BillingError(Exception):
    """A billing action was refused. `message` is safe to show to staff."""

    def __init__(self, message, status=409):
        super().__init__(message)
        self.message = message
        self.status = status


def _fail(message, status=409):
    """Undo everything done so far in this action, then refuse."""
    db.session.rollback()
    raise BillingError(message, status)


def _text(raw):
    return raw.replace(",", "").strip() if isinstance(raw, str) else ""


def _clean_line(raw, limit=255):
    return " ".join(raw.split())[:limit] if isinstance(raw, str) else ""


# ------------------------------------------------------------------ reading
def get_session(restaurant_id, session_id):
    """The session ONLY if it belongs to this restaurant, else None."""
    return db.session.scalar(
        db.select(TableSession).where(
            TableSession.id == session_id, TableSession.restaurant_id == restaurant_id))


def get_bill(session_id):
    return db.session.scalar(db.select(Bill).where(Bill.session_id == session_id))


def payments_for(bill_id):
    return db.session.scalars(
        db.select(Payment).where(Payment.bill_id == bill_id)
        .order_by(Payment.confirmed_at, Payment.id)).all()


def paid_total(bill_id):
    return db.session.scalar(
        db.select(func.coalesce(func.sum(Payment.amount_paisa), 0))
        .where(Payment.bill_id == bill_id))


# ------------------------------------------------------------------ parsing
def parse_amount(raw, what="an amount"):
    """'250' or '250.50' (rupees) -> paisa. Must be greater than zero."""
    text = _text(raw)
    if not AMOUNT.fullmatch(text):
        raise BillingError(f"Enter {what} like 250 or 250.50.", 400)
    paisa = rupees_to_paisa(text)
    if paisa <= 0:
        raise BillingError(f"{what.capitalize()} must be greater than zero.", 400)
    return paisa


def parse_discount(kind, raw_value, raw_reason, subtotal, role_name):
    """Returns (discount_paisa, reason). (0, None) means no discount."""
    kind = (kind or "none").strip() if isinstance(kind, str) else "none"
    if kind == "none":
        return 0, None

    if kind == "percent":
        text = _text(raw_value)
        if not PERCENT.fullmatch(text):
            raise BillingError("Enter the discount percentage like 10 or 12.5.", 400)
        basis_points = int((Decimal(text) * 100).to_integral_value())
        if not 0 < basis_points <= 10000:
            raise BillingError("The percentage must be between 0 and 100.", 400)
        discount = (subtotal * basis_points + 5000) // 10000      # round half up
    elif kind == "fixed":
        discount = parse_amount(raw_value, "a discount amount")
        if discount > subtotal:
            raise BillingError("The discount cannot be more than the subtotal.", 400)
    else:
        raise BillingError("Choose a discount type.", 400)

    if discount <= 0:
        raise BillingError("That discount works out to zero. Choose a larger value.", 400)
    if role_name != ROLE_ADMIN and discount * 10000 > subtotal * CASHIER_MAX_DISCOUNT_BP:
        raise BillingError(
            f"Cashiers can give a discount of at most {CASHIER_MAX_DISCOUNT_BP // 100}%. "
            "Ask an administrator for a bigger one.", 403)

    reason = _clean_line(raw_reason)
    if not reason:
        raise BillingError("Enter a reason for the discount.", 400)
    return discount, reason


def _next_bill_number(restaurant_id, offset):
    """B-261209-001, B-261209-002 ... restarting every day (Nepal time)."""
    prefix = f"B-{nepal_today():%y%m%d}-"
    used = db.session.scalar(
        db.select(func.count()).select_from(Bill).where(
            Bill.restaurant_id == restaurant_id,
            Bill.bill_number.startswith(prefix, autoescape=True)))
    return f"{prefix}{used + 1 + offset:03d}"


# ----------------------------------------------------------------- finalise
def _finalize_once(restaurant_id, session_id, user, settings, kind, raw_value, raw_reason, attempt):
    table_session = get_session(restaurant_id, session_id)
    if table_session is None:
        raise BillingError("Table session not found.", 404)
    if table_session.session_status not in (SESSION_ACTIVE, SESSION_BILL_REQUESTED):
        raise BillingError("This table's bill cannot be finalised right now.")
    existing = get_bill(session_id)
    if existing is not None and existing.status != BILL_DRAFT:
        raise BillingError("This bill is already finalised.")

    # Guard: only one person can move the session on. This also takes the write lock.
    moved = db.session.execute(
        db.update(TableSession)
        .where(TableSession.id == session_id,
               TableSession.session_status.in_((SESSION_ACTIVE, SESSION_BILL_REQUESTED)))
        .values(session_status=SESSION_PAYMENT_PENDING))
    if moved.rowcount != 1:
        _fail("Someone else just changed this table. Refresh the page.")
    db.session.expire_all()

    orders = running_bill_service.session_orders(session_id)
    counted = [o for o in orders if o.status != ORDER_CANCELLED]
    if not counted:
        _fail("There is nothing to bill: every order was cancelled.")
    if any(o.status == ORDER_RECEIVED for o in counted):
        _fail("Accept or reject the new orders first, then finalise the bill.")

    subtotal = sum(i.line_total_paisa for o in counted for i in o.items)
    try:
        discount, reason = parse_discount(kind, raw_value, raw_reason, subtotal, user.role.name)
    except BillingError as error:
        _fail(error.message, error.status)

    totals = bill_calc.calculate(subtotal, settings.tax_bp, settings.service_charge_bp, discount)
    now = utcnow()
    zero = totals["grand_total_paisa"] == 0
    values = dict(
        subtotal_paisa=totals["subtotal_paisa"],
        discount_paisa=totals["discount_paisa"],
        tax_paisa=totals["tax_paisa"],
        service_charge_paisa=totals["service_charge_paisa"],
        grand_total_paisa=totals["grand_total_paisa"],
        tax_bp_applied=settings.tax_bp,
        service_charge_bp_applied=settings.service_charge_bp,
        status=BILL_PAID if zero else BILL_FINALIZED,
        discount_reason=reason,
        discount_by_user_id=user.id if discount else None,
        finalized_by_user_id=user.id,
        finalized_at=now,
        paid_at=now if zero else None,
    )

    bill = get_bill(session_id)
    if bill is None:
        bill = Bill(restaurant_id=restaurant_id, session_id=session_id,
                    bill_number=_next_bill_number(restaurant_id, attempt), **values)
        db.session.add(bill)
    else:
        for key, value in values.items():
            setattr(bill, key, value)
    db.session.flush()                      # a duplicate bill number or bill raises IntegrityError here

    db.session.execute(
        db.update(BillRequest).where(BillRequest.session_id == session_id)
        .values(status="handled"))
    log_action("bill_finalize", restaurant_id, user_id=user.id,
               entity_type="bill", entity_id=bill.id,
               details={"bill_number": bill.bill_number,
                        "subtotal_paisa": totals["subtotal_paisa"],
                        "discount_paisa": totals["discount_paisa"],
                        "discount_reason": reason,
                        "grand_total_paisa": totals["grand_total_paisa"]})
    db.session.commit()
    return bill


def finalize(restaurant_id, session_id, user, settings, kind, raw_value, raw_reason):
    for attempt in range(5):
        try:
            return _finalize_once(restaurant_id, session_id, user, settings,
                                  kind, raw_value, raw_reason, attempt)
        except IntegrityError:
            db.session.rollback()           # e.g. two bills got the same number: try again
    raise BillingError("The cafe is busy. Please try again in a moment.", 503)


# ----------------------------------------------------------------- payments
def record_payment(restaurant_id, session_id, user, method, raw_amount, raw_note, currency="NPR"):
    """Record money received (confirmed by staff). Returns True when the bill is now fully paid."""
    if method not in PAYMENT_METHODS:
        raise BillingError("Choose a payment method.", 400)
    amount = parse_amount(raw_amount, "an amount")
    note = _clean_line(raw_note) or None

    if get_session(restaurant_id, session_id) is None:
        raise BillingError("Table session not found.", 404)
    bill = get_bill(session_id)
    if bill is None or bill.status not in (BILL_FINALIZED, BILL_PAID):
        raise BillingError("Finalise the bill before recording a payment.")
    if bill.status == BILL_PAID:
        raise BillingError("This bill is already fully paid.")
    bill_id = bill.id

    locked = db.session.execute(
        db.update(Bill).where(Bill.id == bill_id, Bill.status == BILL_FINALIZED)
        .values(updated_at=utcnow()))
    if locked.rowcount != 1:
        _fail("This bill just changed. Refresh the page.")
    db.session.expire_all()
    bill = db.session.get(Bill, bill_id)

    paid = paid_total(bill_id)
    due = bill.grand_total_paisa - paid
    if due <= 0:
        _fail("This bill is already fully paid.")
    if amount > due:
        _fail(f"That is more than the balance due ({format_money(due, currency)}).", 400)

    payment = Payment(restaurant_id=restaurant_id, bill_id=bill_id, method=method,
                      amount_paisa=amount, reference_note=note, confirmed_by_user_id=user.id)
    db.session.add(payment)
    db.session.flush()
    fully_paid = paid + amount == bill.grand_total_paisa
    if fully_paid:
        db.session.execute(
            db.update(Bill).where(Bill.id == bill_id)
            .values(status=BILL_PAID, paid_at=utcnow()))
    log_action("payment_recorded", restaurant_id, user_id=user.id,
               entity_type="payment", entity_id=payment.id,
               details={"bill_number": bill.bill_number, "method": method,
                        "amount_paisa": amount, "reference": note,
                        "fully_paid": fully_paid})
    db.session.commit()
    return fully_paid


# ------------------------------------------------------------------- reopen
def reopen_bill(restaurant_id, session_id, user):
    """Turn a finalised bill back into a draft. Only possible before any payment."""
    table_session = get_session(restaurant_id, session_id)
    if table_session is None:
        raise BillingError("Table session not found.", 404)
    bill = get_bill(session_id)
    if (table_session.session_status != SESSION_PAYMENT_PENDING or bill is None
            or bill.status not in (BILL_FINALIZED, BILL_PAID)):
        raise BillingError("Only a finalised bill can be reopened.")
    bill_id, number = bill.id, bill.bill_number

    changed = db.session.execute(
        db.update(Bill)
        .where(Bill.id == bill_id, Bill.status.in_((BILL_FINALIZED, BILL_PAID)))
        .values(status=BILL_DRAFT, paid_at=None))
    if changed.rowcount != 1:
        _fail("This bill just changed. Refresh the page.")
    if paid_total(bill_id) > 0:
        _fail("Payments were already recorded, so this bill cannot be reopened.")

    has_request = running_bill_service.find_request(session_id) is not None
    back_to = SESSION_BILL_REQUESTED if has_request else SESSION_ACTIVE
    moved = db.session.execute(
        db.update(TableSession)
        .where(TableSession.id == session_id,
               TableSession.session_status == SESSION_PAYMENT_PENDING)
        .values(session_status=back_to))
    if moved.rowcount != 1:
        _fail("Someone else just changed this table. Refresh the page.")
    db.session.execute(
        db.update(BillRequest).where(BillRequest.session_id == session_id)
        .values(status="pending"))
    log_action("bill_reopen", restaurant_id, user_id=user.id,
               entity_type="bill", entity_id=bill_id, details={"bill_number": number})
    db.session.commit()


# -------------------------------------------------------------------- close
def close_session(restaurant_id, session_id, user):
    """Close a fully paid table so the next customer can use it."""
    table_session = get_session(restaurant_id, session_id)
    if table_session is None:
        raise BillingError("Table session not found.", 404)
    if table_session.session_status != SESSION_PAYMENT_PENDING:
        raise BillingError("Only a finalised and paid table can be closed.")
    bill = get_bill(session_id)
    if bill is None or bill.status != BILL_PAID:
        raise BillingError("The bill is not fully paid yet.")
    active = db.session.scalar(
        db.select(func.count()).select_from(Order).where(
            Order.session_id == session_id, Order.status.in_(ACTIVE_ORDER_STATUSES)))
    if active:
        raise BillingError(f"{active} order(s) are still active. Mark them served first.")

    number, total = bill.bill_number, bill.grand_total_paisa
    moved = db.session.execute(
        db.update(TableSession)
        .where(TableSession.id == session_id,
               TableSession.session_status == SESSION_PAYMENT_PENDING)
        .values(session_status=SESSION_CLOSED, closed_at=utcnow()))
    if moved.rowcount != 1:
        _fail("Someone else just changed this table. Refresh the page.")
    log_action("session_close", restaurant_id, user_id=user.id,
               entity_type="session", entity_id=session_id,
               details={"bill_number": number, "grand_total_paisa": total})
    db.session.commit()


# --------------------------------------------------------------------- void
def void_session(restaurant_id, session_id, user, raw_reason):
    """Admin exception: end an unpaid table. Active orders are cancelled."""
    reason = _clean_line(raw_reason)
    if not reason:
        raise BillingError("Enter a reason for voiding this table.", 400)
    table_session = get_session(restaurant_id, session_id)
    if table_session is None:
        raise BillingError("Table session not found.", 404)
    if table_session.session_status not in OPEN_SESSION_STATUSES:
        raise BillingError("This table session is already closed.")
    bill = get_bill(session_id)
    if bill is not None and bill.status == BILL_PAID:
        raise BillingError("This bill is fully paid. Close the table instead of voiding it.")

    moved = db.session.execute(
        db.update(TableSession)
        .where(TableSession.id == session_id,
               TableSession.session_status.in_(OPEN_SESSION_STATUSES))
        .values(session_status=SESSION_VOIDED, closed_at=utcnow()))
    if moved.rowcount != 1:
        _fail("Someone else just changed this table. Refresh the page.")
    db.session.expire_all()

    bill = get_bill(session_id)
    if bill is not None and bill.status == BILL_PAID:
        _fail("This bill was just paid. Close the table instead of voiding it.")
    paid = paid_total(bill.id) if bill is not None else 0

    open_orders = db.session.execute(
        db.select(Order.id, Order.status).where(
            Order.session_id == session_id, Order.status.in_(ACTIVE_ORDER_STATUSES))).all()
    for order_id, old_status in open_orders:
        db.session.execute(
            db.update(Order).where(Order.id == order_id)
            .values(status=ORDER_CANCELLED, cancel_reason=f"Table voided: {reason}"[:255]))
        db.session.add(OrderStatusHistory(
            order_id=order_id, old_status=old_status, new_status=ORDER_CANCELLED,
            changed_by_user_id=user.id))
    if bill is not None and bill.status in (BILL_DRAFT, BILL_FINALIZED):
        bill.status = BILL_VOID
    db.session.execute(
        db.update(BillRequest).where(BillRequest.session_id == session_id)
        .values(status="handled"))
    log_action("session_void", restaurant_id, user_id=user.id,
               entity_type="session", entity_id=session_id,
               details={"reason": reason, "paid_paisa": paid,
                        "cancelled_orders": len(open_orders),
                        "bill_number": bill.bill_number if bill is not None else None})
    db.session.commit()