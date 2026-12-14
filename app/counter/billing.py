"""Staff billing pages: the table bill, discounts, finalising, payments, closing, voiding."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..auth.decorators import role_required
from ..extensions import db
from ..models import BILL_FINALIZED, BILL_PAID, ROLE_ADMIN, ROLE_CASHIER, User
from ..services import (
    bill_calc, billing_service, realtime, receipt_service, running_bill_service,
)
from ..services.billing_service import (
    ACTIVE_ORDER_STATUSES, CASHIER_MAX_DISCOUNT_BP, BillingError,
)
from ..services.item_service import paisa_to_input

bp = Blueprint("billing", __name__, url_prefix="/counter")

METHODS = (("cash", "Cash"), ("esewa", "eSewa"), ("khalti", "Khalti"),
           ("bank_transfer", "Bank transfer"), ("card", "Card"), ("other", "Other"))


def _session_or_404(session_id):
    table_session = billing_service.get_session(current_user.restaurant_id, session_id)
    if table_session is None:
        abort(404)
    return table_session


def _staff():
    return current_user._get_current_object()


def _run(session_id, action, success_message):
    """Run a billing action, show the result, and return to the table's bill page."""
    try:
        action()
    except BillingError as error:
        flash(error.message, "danger")
    else:
        flash(success_message, "success")
        realtime.notify(current_user.restaurant_id, "billing")
    return redirect(url_for("billing.session_detail", session_id=session_id))


@bp.get("/sessions/<int:session_id>")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def session_detail(session_id):
    table_session = _session_or_404(session_id)
    settings = current_user.restaurant.settings
    orders = running_bill_service.session_orders(table_session.id)
    counted = [o for o in orders if o.status != "cancelled"]
    subtotal = sum(i.line_total_paisa for o in counted for i in o.items)
    estimate = bill_calc.calculate(subtotal, settings.tax_bp, settings.service_charge_bp)

    bill = billing_service.get_bill(table_session.id)
    payments = billing_service.payments_for(bill.id) if bill else []
    paid = sum(p.amount_paisa for p in payments)
    due = (bill.grand_total_paisa - paid) if bill else 0

    user_ids = {p.confirmed_by_user_id for p in payments}
    if bill:
        user_ids |= {bill.discount_by_user_id, bill.finalized_by_user_id}
    user_ids.discard(None)
    names = {}
    if user_ids:
        names = {u.id: u.full_name for u in db.session.scalars(
            db.select(User).where(User.id.in_(user_ids)))}

    new_orders = sum(1 for o in counted if o.status == "received")
    active_orders = sum(1 for o in counted if o.status in ACTIVE_ORDER_STATUSES)
    return render_template(
        "counter/session_detail.html",
        active_page="counter",
        ts=table_session,
        table=table_session.table,
        orders=orders,
        counted_count=len(counted),
        estimate=estimate,
        bill=bill,
        payments=payments,
        paid=paid,
        due=due,
        due_input=paisa_to_input(due) if due > 0 else "",
        names=names,
        bill_request=running_bill_service.find_request(table_session.id),
        new_orders=new_orders,
        active_orders=active_orders,
        blocked=new_orders > 0 or not counted,
        currency=settings.currency_code,
        methods=METHODS,
        viewer_role=current_user.role.name,
        cashier_cap=CASHIER_MAX_DISCOUNT_BP // 100,
    )


@bp.post("/sessions/<int:session_id>/finalize")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def finalize(session_id):
    table_session = _session_or_404(session_id)
    form = request.form
    return _run(session_id, lambda: billing_service.finalize(
        table_session.restaurant_id, table_session.id, _staff(),
        current_user.restaurant.settings,
        form.get("discount_kind"), form.get("discount_value"), form.get("discount_reason")),
        "Bill finalised. Now record the payment.")


@bp.post("/sessions/<int:session_id>/payments")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def payments(session_id):
    table_session = _session_or_404(session_id)
    form = request.form
    currency = current_user.restaurant.settings.currency_code
    result = {}

    def action():
        result["paid"] = billing_service.record_payment(
            table_session.restaurant_id, table_session.id, _staff(),
            form.get("method"), form.get("amount"), form.get("reference"), currency)

    response = _run(session_id, action, "Payment recorded.")
    if result.get("paid"):
        flash("The bill is fully paid. You can close the table now.", "success")
    return response


@bp.post("/sessions/<int:session_id>/reopen")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def reopen(session_id):
    table_session = _session_or_404(session_id)
    return _run(session_id, lambda: billing_service.reopen_bill(
        table_session.restaurant_id, table_session.id, _staff()),
        "Bill reopened. Make your changes and finalise it again.")


@bp.post("/sessions/<int:session_id>/close")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def close(session_id):
    table_session = _session_or_404(session_id)
    return _run(session_id, lambda: billing_service.close_session(
        table_session.restaurant_id, table_session.id, _staff()),
        "Table closed. It is available for the next customer.")


@bp.post("/sessions/<int:session_id>/void")
@role_required(ROLE_ADMIN)
def void(session_id):
    table_session = _session_or_404(session_id)
    return _run(session_id, lambda: billing_service.void_session(
        table_session.restaurant_id, table_session.id, _staff(), request.form.get("reason")),
        "Table voided.")
@bp.get("/sessions/<int:session_id>/receipt")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def receipt(session_id):
    table_session = _session_or_404(session_id)
    bill = billing_service.get_bill(table_session.id)
    if bill is None or bill.status not in (BILL_FINALIZED, BILL_PAID):
        flash("The receipt is available after the bill is finalised.", "info")
        return redirect(url_for("billing.session_detail", session_id=session_id))
    data = receipt_service.build_receipt(table_session, bill, current_user.restaurant)
    return render_template(
        "receipts/receipt.html", r=data,
        back_url=url_for("billing.session_detail", session_id=session_id),
        back_label="Back to the bill")