"""The counter's list of pending bill requests (admin and cashier only)."""
from flask import Blueprint, jsonify
from flask_login import current_user

from ..auth.decorators import role_required
from ..models import ROLE_ADMIN, ROLE_CASHIER
from ..services import running_bill_service

bp = Blueprint("counter_bills", __name__, url_prefix="/counter/api")


@bp.get("/bill-requests")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def pending():
    settings = current_user.restaurant.settings
    return jsonify(
        ok=True,
        currency=settings.currency_code if settings else "NPR",
        requests=running_bill_service.pending_requests(current_user.restaurant_id, settings),
    )