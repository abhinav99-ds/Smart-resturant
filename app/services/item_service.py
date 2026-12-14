"""Menu item logic: validation, prices, ordering, soft delete."""
import re

from sqlalchemy import func
from sqlalchemy.orm import joinedload

from ..extensions import db
from ..models import Category, MenuItem
from ..utils.money import rupees_to_paisa
from . import menu_service
from .menu_service import MenuError, clean_name

# 1 to 7 digits, optional . and 1-2 decimals. Rejects "abc", "-5", "1e3", "12.345".
PRICE_PATTERN = re.compile(r"^\d{1,7}(\.\d{1,2})?$")


def parse_price(raw):
    """'250.50' -> 25050 paisa. Raises MenuError for anything else."""
    text = (raw or "").replace(",", "").strip()
    if not PRICE_PATTERN.match(text):
        raise MenuError("Enter a price like 250 or 250.50 (at most 2 decimals).")
    paisa = rupees_to_paisa(text)
    if paisa <= 0:
        raise MenuError("Price must be greater than zero.")
    return paisa


def paisa_to_input(paisa):
    """25000 -> '250', 25050 -> '250.50' (for filling the edit form)."""
    rupees, remainder = divmod(paisa, 100)
    return str(rupees) if remainder == 0 else f"{rupees}.{remainder:02d}"


def list_items(restaurant_id, category_id=None, search=None):
    query = (
        db.select(MenuItem)
        .join(Category, MenuItem.category_id == Category.id)
        .options(joinedload(MenuItem.category))
        .where(MenuItem.restaurant_id == restaurant_id, MenuItem.is_deleted.is_(False))
        .order_by(Category.sort_order, MenuItem.sort_order, MenuItem.id)
    )
    if category_id:
        query = query.where(MenuItem.category_id == category_id)
    if search:
        query = query.where(MenuItem.name.icontains(search, autoescape=True))
    return db.session.scalars(query).all()


def get_item(restaurant_id, item_id):
    """Returns the item ONLY if it belongs to this restaurant and is not deleted."""
    return db.session.scalar(
        db.select(MenuItem).where(
            MenuItem.id == item_id,
            MenuItem.restaurant_id == restaurant_id,
            MenuItem.is_deleted.is_(False),
        )
    )


def _next_sort_order(restaurant_id, category_id):
    last = db.session.scalar(
        db.select(func.max(MenuItem.sort_order)).where(
            MenuItem.restaurant_id == restaurant_id, MenuItem.category_id == category_id
        )
    )
    return (last or 0) + 1


def _duplicate_exists(restaurant_id, category_id, name, exclude_id=None):
    query = db.select(MenuItem.id).where(
        MenuItem.restaurant_id == restaurant_id,
        MenuItem.category_id == category_id,
        MenuItem.is_deleted.is_(False),
        func.lower(MenuItem.name) == name.lower(),
    )
    if exclude_id is not None:
        query = query.where(MenuItem.id != exclude_id)
    return db.session.scalar(query) is not None


def _validated(restaurant_id, category_id, raw_name, raw_description, raw_price, exclude_id=None):
    name = clean_name(raw_name)
    if not name:
        raise MenuError("Enter an item name.")
    if len(name) > 120:
        raise MenuError("Keep the item name under 120 characters.")

    category = menu_service.get_category(restaurant_id, category_id)
    if category is None:
        raise MenuError("Choose a valid category.")

    price = parse_price(raw_price)
    description = (raw_description or "").strip() or None
    if description and len(description) > 500:
        raise MenuError("Keep the description under 500 characters.")

    if _duplicate_exists(restaurant_id, category.id, name, exclude_id):
        raise MenuError(f'"{name}" already exists in the {category.name} category.')
    return name, category, price, description


def create_item(restaurant_id, category_id, raw_name, raw_description, raw_price, is_available):
    name, category, price, description = _validated(
        restaurant_id, category_id, raw_name, raw_description, raw_price
    )
    item = MenuItem(
        restaurant_id=restaurant_id,
        category_id=category.id,
        name=name,
        description=description,
        price_paisa=price,
        is_available=bool(is_available),
        sort_order=_next_sort_order(restaurant_id, category.id),
    )
    db.session.add(item)
    db.session.flush()  # gives the item an id
    return item


def update_item(item, category_id, raw_name, raw_description, raw_price, is_available):
    """Apply edits. Returns a dict of what changed (for the audit log)."""
    name, category, price, description = _validated(
        item.restaurant_id, category_id, raw_name, raw_description, raw_price,
        exclude_id=item.id,
    )
    available = bool(is_available)
    changes = {}

    if name != item.name:
        changes["name"] = {"old": item.name, "new": name}
    if price != item.price_paisa:
        changes["price_paisa"] = {"old": item.price_paisa, "new": price}
    if category.id != item.category_id:
        changes["category_id"] = {"old": item.category_id, "new": category.id}
        item.sort_order = _next_sort_order(item.restaurant_id, category.id)
    if description != item.description:
        changes["description"] = "changed"
    if available != item.is_available:
        changes["is_available"] = {"old": item.is_available, "new": available}

    item.name = name
    item.category_id = category.id
    item.price_paisa = price
    item.description = description
    item.is_available = available
    return changes


def toggle_availability(item):
    """Mark available/unavailable. Returns the new is_available value."""
    item.is_available = not item.is_available
    return item.is_available


def soft_delete_item(item):
    """Hide the item everywhere but keep the row for old bills and reports."""
    item.is_deleted = True
    item.is_available = False
    item.image_path = None