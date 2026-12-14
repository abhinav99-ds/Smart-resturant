"""Recipes (what each menu item uses) and the stock usage report."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..auth.decorators import role_required
from ..extensions import db
from ..models import ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN
from ..services import (
    history_service, item_service, recipe_service, stock_service, stock_usage_service,
)
from ..services.history_service import HistoryError
from ..services.recipe_service import RecipeError
from ..utils.timefmt import nepal_today
from ..utils.units import CREATE_UNIT_OPTIONS, format_quantity

bp = Blueprint("recipes", __name__, url_prefix="/stock")
STAFF = (ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN)


def _is_admin():
    return current_user.role.name == ROLE_ADMIN


def _menu_item_or_404(menu_item_id):
    item = item_service.get_item(current_user.restaurant_id, menu_item_id)
    if item is None:
        abort(404)
    return item


@bp.get("/recipes")
@role_required(*STAFF)
def index():
    search = (request.args.get("q") or "").strip()[:80]
    rows = recipe_service.menu_items_with_counts(current_user.restaurant_id, search)
    return render_template("stock/recipes.html", active_page="stock", rows=rows, search=search)


@bp.get("/recipes/<int:menu_item_id>")
@role_required(*STAFF)
def detail(menu_item_id):
    item = _menu_item_or_404(menu_item_id)
    rid = current_user.restaurant_id
    lines = [(line, format_quantity(line.stock_item.kind, line.amount))
             for line in recipe_service.lines_for(rid, item.id)]
    return render_template(
        "stock/recipe_detail.html", active_page="stock", item=item, lines=lines,
        choices=stock_service.list_items(rid), unit_choices=CREATE_UNIT_OPTIONS,
        max_lines=recipe_service.MAX_LINES, is_admin=_is_admin())


@bp.post("/recipes/<int:menu_item_id>/lines")
@role_required(ROLE_ADMIN)
def add_line(menu_item_id):
    item = _menu_item_or_404(menu_item_id)
    try:
        recipe_service.set_line(
            current_user.restaurant_id, item, current_user._get_current_object(),
            request.form.get("stock_item_id", type=int),
            request.form.get("amount"), request.form.get("unit"))
    except RecipeError as error:
        db.session.rollback()
        flash(error.message, "danger")
    else:
        flash("Recipe saved.", "success")
    return redirect(url_for("recipes.detail", menu_item_id=menu_item_id))


@bp.post("/recipes/<int:menu_item_id>/lines/<int:line_id>/delete")
@role_required(ROLE_ADMIN)
def remove_line(menu_item_id, line_id):
    item = _menu_item_or_404(menu_item_id)
    try:
        recipe_service.remove_line(
            current_user.restaurant_id, item, current_user._get_current_object(), line_id)
    except RecipeError as error:
        db.session.rollback()
        flash(error.message, "danger")
    else:
        flash("Ingredient removed.", "success")
    return redirect(url_for("recipes.detail", menu_item_id=menu_item_id))


@bp.get("/usage")
@role_required(*STAFF)
def usage():
    try:
        start, end = history_service.parse_range(request.args.get("from"), request.args.get("to"))
    except HistoryError as error:
        flash(error.message, "danger")
        start, end = history_service.default_range()
    rows = stock_usage_service.usage_report(current_user.restaurant_id, start, end)
    return render_template("stock/usage.html", active_page="stock", rows=rows,
                           start=start, end=end, today=nepal_today().isoformat())