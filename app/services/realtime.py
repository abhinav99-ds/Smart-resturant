"""Live nudges to staff screens.

A nudge only says "something changed". It carries ids and a short label, never order
contents or customer details. The page then reloads the board over the normal,
login-protected connection. Admins and cashiers join the staff room; kitchen staff
join the kitchen room, so nobody receives the same nudge twice.
"""
from flask import current_app

from ..extensions import socketio


def room_staff(restaurant_id):
    return f"staff:{restaurant_id}"


def room_kitchen(restaurant_id):
    return f"kitchen:{restaurant_id}"


def notify(restaurant_id, kind, order_id=None, status=None):
    """Tell connected staff screens to refresh. A failure here must never break an order."""
    payload = {"kind": kind, "order_id": order_id, "status": status}
    try:
        socketio.emit("orders_changed", payload, to=room_staff(restaurant_id))
        socketio.emit("orders_changed", payload, to=room_kitchen(restaurant_id))
    except Exception:
        current_app.logger.exception("Could not send the live update")