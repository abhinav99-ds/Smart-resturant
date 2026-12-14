"""Admin pages."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from ..auth.decorators import role_required
from ..extensions import db
from ..models import ROLE_ADMIN
from ..services import menu_service,dashboard_service
from ..services.audit_service import log_action
from .forms import CategoryForm

bp = Blueprint("admin", __name__, url_prefix="/admin")


def _category_or_404(category_id):
    """Fetch a category of THIS restaurant, or show a 404 page."""
    category = menu_service.get_category(current_user.restaurant_id, category_id)
    if category is None:
        abort(404)
    return category


@bp.get("/")
@role_required(ROLE_ADMIN)
def home():
    rid = current_user.restaurant_id
    settings = current_user.restaurant.settings
    currency = settings.currency_code if settings else "NPR"
    return render_template(
        "admin/dashboard.html",
        active_page="dashboard",
        stats=dashboard_service.today_stats(rid),
        popular=dashboard_service.popular_items(rid),
        currency=currency,
        charts={
            "currency": currency,
            "daily": dashboard_service.daily_sales(rid),
            "monthly": dashboard_service.monthly_sales(rid),
        },
    )


# ---------------------------------------------------------------- categories
@bp.route("/categories", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def categories():
    restaurant_id = current_user.restaurant_id
    form = CategoryForm()

    if form.validate_on_submit():
        try:
            category = menu_service.create_category(restaurant_id, form.name.data)
            log_action("category_create", restaurant_id, user_id=current_user.id,
                       entity_type="category", entity_id=category.id,
                       details={"name": category.name})
            db.session.commit()
            flash(f'Category "{category.name}" added.', "success")
            return redirect(url_for("admin.categories"))
        except menu_service.MenuError as error:
            db.session.rollback()
            flash(str(error), "danger")
        except IntegrityError:  # two admins adding the same name at once
            db.session.rollback()
            flash("That category already exists.", "danger")

    return render_template(
        "admin/categories.html",
        active_page="categories",
        form=form,
        categories=menu_service.list_categories(restaurant_id),
        counts=menu_service.item_counts(restaurant_id),
    )


@bp.route("/categories/<int:category_id>/edit", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def category_edit(category_id):
    category = _category_or_404(category_id)
    form = CategoryForm(obj=category)

    if form.validate_on_submit():
        try:
            old_name = menu_service.rename_category(category, form.name.data)
            log_action("category_rename", category.restaurant_id, user_id=current_user.id,
                       entity_type="category", entity_id=category.id,
                       details={"old": old_name, "new": category.name})
            db.session.commit()
            flash("Category renamed.", "success")
            return redirect(url_for("admin.categories"))
        except menu_service.MenuError as error:
            db.session.rollback()
            flash(str(error), "danger")
        except IntegrityError:
            db.session.rollback()
            flash("That category already exists.", "danger")

    return render_template("admin/category_edit.html", active_page="categories",
                           form=form, category=category)


@bp.post("/categories/<int:category_id>/toggle")
@role_required(ROLE_ADMIN)
def category_toggle(category_id):
    category = _category_or_404(category_id)
    now_active = menu_service.toggle_category(category)
    log_action("category_hide" if not now_active else "category_show",
               category.restaurant_id, user_id=current_user.id,
               entity_type="category", entity_id=category.id,
               details={"name": category.name})
    db.session.commit()
    flash(f'"{category.name}" is now {"visible" if now_active else "hidden"}.', "success")
    return redirect(url_for("admin.categories"))


@bp.post("/categories/<int:category_id>/move")
@role_required(ROLE_ADMIN)
def category_move(category_id):
    category = _category_or_404(category_id)
    direction = request.form.get("direction")
    if direction not in ("up", "down"):
        abort(400)
    menu_service.move_category(category.restaurant_id, category.id, direction)
    log_action("category_move", category.restaurant_id, user_id=current_user.id,
               entity_type="category", entity_id=category.id,
               details={"direction": direction})
    db.session.commit()
    return redirect(url_for("admin.categories"))


@bp.post("/categories/<int:category_id>/delete")
@role_required(ROLE_ADMIN)
def category_delete(category_id):
    category = _category_or_404(category_id)
    name = category.name
    try:
        menu_service.delete_category(category)
        log_action("category_delete", category.restaurant_id, user_id=current_user.id,
                   entity_type="category", entity_id=category_id,
                   details={"name": name})
        db.session.commit()
        flash(f'Category "{name}" deleted.', "success")
    except menu_service.MenuError as error:
        db.session.rollback()
        flash(str(error), "danger")
    return redirect(url_for("admin.categories"))