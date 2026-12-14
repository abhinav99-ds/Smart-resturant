"""What a customer is allowed to see on the menu."""
from sqlalchemy.orm import joinedload

from ..extensions import db
from ..models import Category, MenuItem


def public_menu(restaurant_id):
    """Visible categories with their orderable items.

    Returns [{"category": Category, "items": [MenuItem, ...]}, ...] in the
    admin's order. A category with no orderable items is left out.
    """
    items = db.session.scalars(
        db.select(MenuItem)
        .join(Category, MenuItem.category_id == Category.id)
        .options(joinedload(MenuItem.category))
        .where(
            MenuItem.restaurant_id == restaurant_id,
            Category.restaurant_id == restaurant_id,
            Category.is_active.is_(True),
            MenuItem.is_deleted.is_(False),
            MenuItem.is_available.is_(True),
        )
        .order_by(Category.sort_order, Category.id, MenuItem.sort_order, MenuItem.id)
    ).all()

    groups = []
    for item in items:
        if not groups or groups[-1]["category"].id != item.category_id:
            groups.append({"category": item.category, "items": []})
        groups[-1]["items"].append(item)
    return groups


def js_payload(groups, cart_key, currency):
    """The small data block the cart script reads (names and prices only)."""
    items = {}
    for group in groups:
        for item in group["items"]:
            items[str(item.id)] = {"name": item.name, "price_paisa": item.price_paisa}
    return {"cart_key": cart_key, "currency": currency, "items": items}