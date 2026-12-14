"""Order history, payment history and table usage pages (admin and cashier)."""
from flask import Blueprint, flash, render_template, request, url_for
from flask_login import current_user

from ..auth.decorators import role_required
from ..models import PAYMENT_METHODS, ROLE_ADMIN, ROLE_CASHIER
from ..services import history_service, staff_service, table_service
from ..services.history_service import HistoryError
from ..services.order_status_service import KNOWN_STATUSES
from ..services.running_bill_service import METHOD_LABELS
from ..utils.timefmt import nepal_today

bp = Blueprint("history", __name__, url_prefix="/counter/history")

STATUS_ORDER = ("received", "accepted", "preparing", "ready", "served", "cancelled")


def _currency():
    settings = current_user.restaurant.settings
    return settings.currency_code if settings else "NPR"


def _range_and_page():
    try:
        start, end = history_service.parse_range(request.args.get("from"), request.args.get("to"))
    except HistoryError as error:
        flash(error.message, "danger")
        start, end = history_service.default_range()
    return start, end, request.args.get("page", 1, type=int) or 1


def _pager(endpoint, **args):
    return lambda n: url_for(endpoint, page=n, **args)


@bp.get("/orders")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def orders():
    rid = current_user.restaurant_id
    start, end, page = _range_and_page()
    table_id = request.args.get("table", type=int)
    if table_id and table_service.get_table(rid, table_id) is None:
        table_id = None
    status = request.args.get("status")
    status = status if status in KNOWN_STATUSES else None
    data = history_service.orders_page(rid, start, end, table_id, status, page)
    args = {"from": start.isoformat(), "to": end.isoformat(), "table": table_id, "status": status}
    return render_template(
        "counter/history_orders.html", active_page="history", tab="orders", data=data,
        tables=table_service.list_tables(rid), statuses=STATUS_ORDER,
        start=start, end=end, today=nepal_today().isoformat(), table_id=table_id,
        status=status, currency=_currency(), page_url=_pager("history.orders", **args))


@bp.get("/payments")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def payments():
    rid = current_user.restaurant_id
    start, end, page = _range_and_page()
    method = request.args.get("method")
    method = method if method in PAYMENT_METHODS else None
    staff_id = request.args.get("staff", type=int)
    if staff_id and staff_service.get_user(rid, staff_id) is None:
        staff_id = None
    data = history_service.payments_page(rid, start, end, method, staff_id, page)
    args = {"from": start.isoformat(), "to": end.isoformat(), "method": method, "staff": staff_id}
    return render_template(
        "counter/history_payments.html", active_page="history", tab="payments", data=data,
        staff=staff_service.list_staff(rid), methods=[(m, METHOD_LABELS[m]) for m in PAYMENT_METHODS],
        labels=METHOD_LABELS, start=start, end=end, today=nepal_today().isoformat(),
        method=method, staff_id=staff_id, currency=_currency(),
        page_url=_pager("history.payments", **args))


@bp.get("/tables")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def tables():
    rid = current_user.restaurant_id
    start, end, _page = _range_and_page()
    rows = history_service.table_usage(rid, start, end)
    return render_template(
        "counter/history_tables.html", active_page="history", tab="tables", rows=rows,
        totals={"sessions": sum(r["sessions"] for r in rows),
                "orders": sum(r["orders"] for r in rows),
                "sales_paisa": sum(r["sales_paisa"] for r in rows)},
        start=start, end=end, today=nepal_today().isoformat(), currency=_currency())