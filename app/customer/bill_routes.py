"""Customer bill pages: the running/final bill, the bill request and the receipt."""
from flask import Blueprint, jsonify, make_response, render_template, request, url_for

from ..extensions import limiter
from ..models import (
    BILL_FINALIZED, BILL_PAID, SESSION_ACTIVE, SESSION_BILL_REQUESTED,
)
from ..services import (
    billing_service, grant_service, realtime, receipt_service,
    running_bill_service as rb, table_service,
)
from ..services.running_bill_service import BillRequestError

bp = Blueprint("customer_bill", __name__)


def _device_or_ip():
    return grant_service.peek_device_id() or request.remote_addr or "unknown"


def _error(message, code, status, **extra):
    return jsonify(ok=False, message=message, code=code, **extra), status


def _context(token):
    """(table, restaurant, session) or None.

    The session is found only for phones that ordered in it: the open session,
    or (for the receipt) this phone's session that closed in the last 6 hours.
    """
    found = table_service.find_by_qr_token(token)
    if found is None or found[1].settings is None:
        return None
    table, restaurant = found
    grant = grant_service.request_grant(restaurant.id)
    device = grant.device_id if grant else None
    return table, restaurant, rb.session_for_device_or_recent(table.id, device)


@bp.get("/t/<token>/bill")
@limiter.limit("30 per minute", key_func=_device_or_ip)
def running_bill(token):
    context = _context(token)
    if context is None:
        return _error("This QR code is no longer valid.", "not_found", 404)
    table, restaurant, session = context
    currency = restaurant.settings.currency_code
    if session is None:
        return jsonify(ok=True, empty=True, table=table.table_number, currency=currency,
                       message="You have not placed an order from this phone at this table yet.")
    payload = rb.bill_payload(session, restaurant.settings)
    receipt_url = (url_for("customer_bill.customer_receipt", token=token)
                   if payload["final_bill"] else None)
    return jsonify(ok=True, empty=False, table=table.table_number, currency=currency,
                   receipt_url=receipt_url, **payload)


@bp.post("/t/<token>/bill-request")
@limiter.limit("5 per minute", key_func=_device_or_ip)
def submit_bill_request(token):
    context = _context(token)
    if context is None:
        return _error("This QR code is no longer valid.", "not_found", 404)
    table, restaurant, session = context
    if session is None:
        return _error("Place an order from this phone before requesting the bill.",
                      "no_orders_from_device", 403)
    if session.session_status not in (SESSION_ACTIVE, SESSION_BILL_REQUESTED):
        return _error("Your bill has already been finalised. Please see the counter.",
                      "not_open", 409)

    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    try:
        bill_request, created = rb.request_bill(session, body.get("name"), body.get("phone"))
    except BillRequestError as error:
        return _error(error.message, error.code, error.status, errors=error.errors)

    if created:
        realtime.notify(restaurant.id, "bill_request")
    message = ("Bill requested. A member of staff will bring your bill."
               if created else "Your bill was already requested.")
    return jsonify(ok=True, created=created, code="ok", message=message,
                   request_code=bill_request.request_code), (201 if created else 200)


@bp.get("/t/<token>/receipt")
@limiter.limit("30 per minute", key_func=_device_or_ip)
def customer_receipt(token):
    context = _context(token)
    if context is None:
        return render_template(
            "customer/message.html", restaurant=None,
            title="This QR code is no longer valid",
            message="Please ask a member of staff for help."), 404
    table, restaurant, session = context
    bill = billing_service.get_bill(session.id) if session is not None else None
    if bill is None or bill.status not in (BILL_FINALIZED, BILL_PAID):
        return render_template(
            "customer/message.html", restaurant=restaurant, title="Receipt not ready",
            message="Your receipt is available once the cafe has finalised your bill."), 404

    data = receipt_service.build_receipt(session, bill, restaurant, hide_phone=True)
    response = make_response(render_template(
        "receipts/receipt.html", r=data,
        back_url=url_for("customer.table_landing", token=token),
        back_label="Back to menu"))
    response.headers["Cache-Control"] = "no-store"     # it holds the customer's name
    return response