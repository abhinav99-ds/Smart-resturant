"""Stock pages for kitchen, counter and admin."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..auth.decorators import role_required
from ..extensions import db
from ..models import MOVE_CORRECTION, ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN
from ..services import stock_service
from ..services.stock_service import StockError
from ..utils.units import (
    CREATE_UNIT_OPTIONS, DEFAULT_UNIT, UNIT_OPTIONS, format_quantity, to_input,
)

bp = Blueprint("stock", __name__, url_prefix="/stock")
STAFF = (ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN)

KIND_LABELS = {"received": "Added", "used": "Used", "wasted": "Wasted",
               "correction": "Correction", "recipe": "Used in orders"}


def _item_or_404(item_id):
    item = stock_service.get_item(current_user.restaurant_id, item_id)
    if item is None:
        abort(404)
    return item


def _actor():
    return current_user._get_current_object()


def _is_admin():
    return current_user.role.name == ROLE_ADMIN


@bp.route("/", methods=["GET", "POST"])
@role_required(*STAFF)
def index():
    rid = current_user.restaurant_id
    if request.method == "POST":
        try:
            item = stock_service.create_item(
                rid, _actor(), request.form.get("name"), request.form.get("unit"),
                request.form.get("quantity"), request.form.get("low_level"))
            flash(f'"{item.name}" was added to your stock.', "success")
            return redirect(url_for("stock.index"))
        except StockError as error:
            db.session.rollback()
            flash(error.message, "danger")

    search = (request.args.get("q") or "").strip()[:80]
    only_low = request.args.get("low") == "1"
    show_inactive = _is_admin() and request.args.get("inactive") == "1"
    return render_template(
        "stock/list.html", active_page="stock",
        items=stock_service.list_items(rid, search, only_low, show_inactive),
        low_count=stock_service.low_count(rid),
        search=search, only_low=only_low, show_inactive=show_inactive,
        create_units=CREATE_UNIT_OPTIONS, unit_options=UNIT_OPTIONS,
        form=request.form if request.method == "POST" else {}, is_admin=_is_admin())


@bp.get("/<int:item_id>")
@role_required(*STAFF)
def detail(item_id):
    item = _item_or_404(item_id)
    return render_template(
        "stock/detail.html", active_page="stock", item=item,
        history=stock_service.movements_for(current_user.restaurant_id, item.id),
        unit_options=UNIT_OPTIONS, labels=KIND_LABELS, is_admin=_is_admin())


@bp.post("/<int:item_id>/move")
@role_required(*STAFF)
def move(item_id):
    item = _item_or_404(item_id)
    kind = request.form.get("kind")
    if kind == MOVE_CORRECTION and not _is_admin():
        abort(403)
    target = (url_for("stock.index") if request.form.get("back") == "list"
              else url_for("stock.detail", item_id=item.id))
    name, item_kind = item.name, item.kind
    try:
        _delta, balance = stock_service.record_movement(
            current_user.restaurant_id, item.id, _actor(), kind,
            request.form.get("quantity"), request.form.get("unit"), request.form.get("note"))
    except StockError as error:
        db.session.rollback()
        if error.status == 403:
            abort(403)
        flash(error.message, "danger")
    else:
        flash(f"{name} is now {format_quantity(item_kind, balance)}.", "success")
    return redirect(target)


@bp.route("/<int:item_id>/edit", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def edit(item_id):
    item = _item_or_404(item_id)
    if request.method == "POST":
        try:
            stock_service.update_item(item, _actor(), request.form.get("name"),
                                      request.form.get("low_level"), request.form.get("unit"))
            flash("Stock item updated.", "success")
            return redirect(url_for("stock.detail", item_id=item.id))
        except StockError as error:
            db.session.rollback()
            flash(error.message, "danger")
    return render_template(
        "stock/edit.html", active_page="stock", item=item, unit_options=UNIT_OPTIONS,
        low_input=to_input(item.kind, item.low_level), default_unit=DEFAULT_UNIT[item.kind],
        form=request.form if request.method == "POST" else {})


@bp.post("/<int:item_id>/toggle")
@role_required(ROLE_ADMIN)
def toggle(item_id):
    item = _item_or_404(item_id)
    want = not item.is_active
    name = item.name
    stock_service.set_active(item, _actor(), want)
    flash(f"{name} is now {'active' if want else 'disabled'}.", "success")
    return redirect(url_for("stock.index"))