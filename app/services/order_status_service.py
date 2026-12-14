"""Changing an order's status (staff only). All rules are enforced here, on the server."""
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import (
    BILL_FINALIZED, BILL_PAID, ORDER_ACCEPTED, ORDER_CANCELLED, ORDER_PREPARING,
    ORDER_READY, ORDER_RECEIVED, ORDER_SERVED, ROLE_KITCHEN, Bill, Order,
    OrderStatusHistory,
)
from . import stock_usage_service
from .audit_service import log_action

KNOWN_STATUSES = {ORDER_RECEIVED, ORDER_ACCEPTED, ORDER_PREPARING,
                  ORDER_READY, ORDER_SERVED, ORDER_CANCELLED}

# status -> the statuses it may move to. Served and cancelled are final.
TRANSITIONS = {
    ORDER_RECEIVED: {ORDER_ACCEPTED, ORDER_CANCELLED},
    ORDER_ACCEPTED: {ORDER_PREPARING, ORDER_CANCELLED},
    ORDER_PREPARING: {ORDER_READY, ORDER_CANCELLED},
    ORDER_READY: {ORDER_SERVED, ORDER_CANCELLED},
}

# The kitchen role may only do these two moves.
KITCHEN_MOVES = {(ORDER_ACCEPTED, ORDER_PREPARING), (ORDER_PREPARING, ORDER_READY)}


class StatusError(Exception):
    """A change was refused. `message` is safe to show to staff."""

    def __init__(self, message, status=409, code="refused"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def get_order(restaurant_id, order_id):
    """The order ONLY if it belongs to this restaurant, else None."""
    return db.session.scalar(
        db.select(Order).where(Order.id == order_id, Order.restaurant_id == restaurant_id)
    )


def change_status(order, new_status, user, reason=None):
    """Move an order to a new status. Returns the old status.

    The database update says "only if the status is still what we think it is".
    If another staff member changed it a moment ago, nothing is written and a
    StatusError is raised, so two people can never both 'win'.
    """
    old = order.status
    if new_status not in TRANSITIONS.get(old, set()):
        raise StatusError(
            f"This order is {old} and cannot be changed to {new_status}.", 409, "bad_transition")
    if user.role.name == ROLE_KITCHEN and (old, new_status) not in KITCHEN_MOVES:
        raise StatusError("Your role cannot make this change.", 403, "forbidden")
    if new_status == ORDER_CANCELLED:
        bill_status = db.session.scalar(
            db.select(Bill.status).where(Bill.session_id == order.session_id))
        if bill_status in (BILL_FINALIZED, BILL_PAID):
            raise StatusError(
                "This table's bill is already finalised, so orders cannot be cancelled. "
                "Reopen the bill first.", 409, "bill_finalised")

    values = {"status": new_status}
    cleaned_reason = None
    if new_status == ORDER_ACCEPTED:
        values["accepted_by_user_id"] = user.id
    if new_status == ORDER_CANCELLED:
        cleaned_reason = " ".join((reason or "").split())[:255] or None
        values["cancel_reason"] = cleaned_reason

    result = db.session.execute(
        db.update(Order)
        .where(Order.id == order.id,
               Order.restaurant_id == order.restaurant_id,
               Order.status == old)
        .values(**values)
    )
    if result.rowcount != 1:
        db.session.rollback()
        raise StatusError(
            "Someone else just changed this order. The board has been refreshed.",
            409, "changed")

    if new_status == ORDER_SERVED:
        # Stock is reduced in the SAME transaction as the status change: both or neither.
        try:
            stock_usage_service.consume_for_order(order, user)
        except (IntegrityError, stock_usage_service.StockConflict):
            db.session.rollback()
            raise StatusError("Stock was just changed by someone else. Please try again.",
                              409, "changed")

    db.session.add(OrderStatusHistory(
        order_id=order.id, old_status=old, new_status=new_status,
        changed_by_user_id=user.id))
    log_action(f"order_{new_status}", order.restaurant_id, user_id=user.id,
               entity_type="order", entity_id=order.id,
               details={"order_number": order.order_number, "from": old,
                        "to": new_status, "reason": cleaned_reason})
    db.session.commit()
    return old