"""Counter and kitchen boards, plus the order status buttons."""
from flask import Blueprint, jsonify, render_template, request, url_for
from flask_login import current_user

from ..auth.decorators import role_required
from ..models import ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN
from ..services import board_service, order_status_service, realtime, stock_service
from ..services.order_status_service import StatusError

bp = Blueprint("counter", __name__, url_prefix="/counter")

COUNTER_COLUMNS = [
    {"title": "New orders", "statuses": ("received",)},
    {"title": "In the kitchen", "statuses": ("accepted", "preparing")},
    {"title": "Ready to serve", "statuses": ("ready",)},
]
KITCHEN_COLUMNS = [
    {"title": "To cook", "statuses": ("accepted",)},
    {"title": "Preparing", "statuses": ("preparing",)},
    {"title": "Ready", "statuses": ("ready",)},
]


def _currency():
    settings = current_user.restaurant.settings
    return settings.currency_code if settings else "NPR"


def _board_page(mode, heading, columns, api_endpoint, alert_status, active_page):
    return render_template(
        "counter/board.html",
        active_page=active_page,
        mode=mode,
        heading=heading,
        columns=columns,
        api_url=url_for(api_endpoint),
        status_url=url_for("counter.change_status", order_id=0),
        alert_status=alert_status,
        currency=_currency(),
        low_stock=stock_service.low_count(current_user.restaurant_id),
    )


@bp.get("/")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def home():
    return _board_page("counter", "Counter", COUNTER_COLUMNS,
                       "counter.api_board", "received", "counter")


@bp.get("/kitchen")
@role_required(ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN)
def kitchen():
    return _board_page("kitchen", "Kitchen board", KITCHEN_COLUMNS,
                       "counter.api_kitchen", "accepted", "kitchen")


@bp.get("/api/board")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def api_board():
    rid = current_user.restaurant_id
    orders = board_service.board_orders(rid, board_service.ACTIVE_STATUSES)
    return jsonify(
        ok=True,
        orders=[board_service.serialize_order(o, include_prices=True) for o in orders],
        counts=board_service.counts(rid),
        tables=board_service.table_states(rid),
    )


@bp.get("/api/kitchen")
@role_required(ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN)
def api_kitchen():
    rid = current_user.restaurant_id
    orders = board_service.board_orders(rid, board_service.KITCHEN_STATUSES)
    return jsonify(
        ok=True,
        orders=[board_service.serialize_order(o, include_prices=False) for o in orders],
    )


@bp.post("/orders/<int:order_id>/status")
@role_required(ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN)
def change_status(order_id):
    payload = request.get_json(silent=True)
    payload = payload if isinstance(payload, dict) else {}
    new_status = payload.get("status")
    reason = payload.get("reason")
    if not isinstance(reason, str):
        reason = None

    if not isinstance(new_status, str) or new_status not in order_status_service.KNOWN_STATUSES:
        return jsonify(ok=False, message="Unknown status.", code="bad_status"), 400

    rid = current_user.restaurant_id
    order = order_status_service.get_order(rid, order_id)
    if order is None:
        return jsonify(ok=False, message="Order not found.", code="not_found"), 404

    try:
        order_status_service.change_status(order, new_status, current_user, reason)
    except StatusError as error:
        return jsonify(ok=False, message=error.message, code=error.code), error.status

    realtime.notify(rid, "status", order_id, new_status)
    return jsonify(ok=True, status=new_status)