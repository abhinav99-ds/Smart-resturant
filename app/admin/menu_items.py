"""Admin pages for menu items."""
from flask import (
    Blueprint, abort, current_app, flash, redirect, render_template,
    request, url_for,
)
from flask_login import current_user

from ..auth.decorators import role_required
from ..extensions import db
from ..models import ROLE_ADMIN
from ..services import item_service, menu_service
from ..services.audit_service import log_action
from ..utils.uploads import UploadError, delete_image, save_menu_image
from .item_forms import MenuItemForm

bp = Blueprint("items", __name__, url_prefix="/admin/items")


def _upload_root():
    return current_app.config["UPLOAD_FOLDER"]


def _choices(categories):
    return [(c.id, c.name if c.is_active else f"{c.name} (hidden)") for c in categories]


def _has_file(form):
    return bool(form.image.data and getattr(form.image.data, "filename", ""))


def _item_or_404(item_id):
    item = item_service.get_item(current_user.restaurant_id, item_id)
    if item is None:
        abort(404)
    return item


@bp.get("/")
@role_required(ROLE_ADMIN)
def index():
    restaurant_id = current_user.restaurant_id
    category_id = request.args.get("category", type=int)
    search = (request.args.get("q") or "").strip()[:80]
    return render_template(
        "admin/items.html",
        active_page="items",
        items=item_service.list_items(restaurant_id, category_id, search),
        categories=menu_service.list_categories(restaurant_id),
        selected_category=category_id,
        search=search,
    )


@bp.route("/new", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def new():
    restaurant_id = current_user.restaurant_id
    categories = menu_service.list_categories(restaurant_id)
    if not categories:
        flash("Create a category first, then add items to it.", "info")
        return redirect(url_for("admin.categories"))

    form = MenuItemForm()
    form.category_id.choices = _choices(categories)

    if request.method == "GET":
        wanted = request.args.get("category", type=int)
        if wanted in [c.id for c in categories]:
            form.category_id.data = wanted

    if form.validate_on_submit():
        saved_image = None
        try:
            item = item_service.create_item(
                restaurant_id, form.category_id.data, form.name.data,
                form.description.data, form.price.data, form.is_available.data,
            )
            if _has_file(form):
                saved_image = save_menu_image(form.image.data, _upload_root())
                item.image_path = saved_image
            log_action("item_create", restaurant_id, user_id=current_user.id,
                       entity_type="menu_item", entity_id=item.id,
                       details={"name": item.name, "price_paisa": item.price_paisa})
            db.session.commit()
        except (menu_service.MenuError, UploadError) as error:
            db.session.rollback()
            delete_image(saved_image, _upload_root())
            flash(str(error), "danger")
        except Exception:
            db.session.rollback()
            delete_image(saved_image, _upload_root())
            raise
        else:
            flash(f'"{item.name}" added to the menu.', "success")
            return redirect(url_for("items.index", category=item.category_id))

    return render_template("admin/item_form.html", active_page="items",
                           form=form, item=None, title="Add menu item")


@bp.route("/<int:item_id>/edit", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def edit(item_id):
    item = _item_or_404(item_id)
    restaurant_id = current_user.restaurant_id

    form = MenuItemForm(obj=item)
    form.category_id.choices = _choices(menu_service.list_categories(restaurant_id))
    if request.method == "GET":
        form.price.data = item_service.paisa_to_input(item.price_paisa)

    if form.validate_on_submit():
        old_image = item.image_path
        new_image = None
        try:
            changes = item_service.update_item(
                item, form.category_id.data, form.name.data,
                form.description.data, form.price.data, form.is_available.data,
            )
            image_to_delete = None
            if _has_file(form):
                new_image = save_menu_image(form.image.data, _upload_root())
                item.image_path = new_image
                image_to_delete = old_image
                changes["image"] = "replaced"
            elif form.remove_image.data and old_image:
                item.image_path = None
                image_to_delete = old_image
                changes["image"] = "removed"

            log_action("item_update", restaurant_id, user_id=current_user.id,
                       entity_type="menu_item", entity_id=item.id, details=changes)
            db.session.commit()
        except (menu_service.MenuError, UploadError) as error:
            db.session.rollback()
            delete_image(new_image, _upload_root())
            flash(str(error), "danger")
        except Exception:
            db.session.rollback()
            delete_image(new_image, _upload_root())
            raise
        else:
            delete_image(image_to_delete, _upload_root())  # only after a successful save
            flash("Menu item updated.", "success")
            return redirect(url_for("items.index", category=item.category_id))

    return render_template("admin/item_form.html", active_page="items",
                           form=form, item=item, title="Edit menu item")


@bp.post("/<int:item_id>/toggle")
@role_required(ROLE_ADMIN)
def toggle(item_id):
    item = _item_or_404(item_id)
    now_available = item_service.toggle_availability(item)
    log_action("item_available" if now_available else "item_unavailable",
               item.restaurant_id, user_id=current_user.id,
               entity_type="menu_item", entity_id=item.id, details={"name": item.name})
    db.session.commit()
    flash(f'"{item.name}" is now {"available" if now_available else "unavailable"}.', "success")
    return redirect(url_for("items.index", category=item.category_id))


@bp.post("/<int:item_id>/delete")
@role_required(ROLE_ADMIN)
def delete(item_id):
    item = _item_or_404(item_id)
    name, category_id, old_image = item.name, item.category_id, item.image_path
    item_service.soft_delete_item(item)
    log_action("item_delete", item.restaurant_id, user_id=current_user.id,
               entity_type="menu_item", entity_id=item.id, details={"name": name})
    db.session.commit()
    delete_image(old_image, _upload_root())
    flash(f'"{name}" deleted. Past bills that include it are not affected.', "success")
    return redirect(url_for("items.index", category=category_id))