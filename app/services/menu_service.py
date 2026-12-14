"""Menu management logic. Categories now; menu items come in Part 5B."""
from sqlalchemy import func

from ..extensions import db
from ..models import Category, MenuItem


class MenuError(Exception):
    """A rule was broken. The message is safe to show to staff."""


def clean_name(raw):
    """Trim and collapse repeated spaces: '  Fast   Food ' -> 'Fast Food'."""
    return " ".join((raw or "").split())


def list_categories(restaurant_id):
    return db.session.scalars(
        db.select(Category)
        .where(Category.restaurant_id == restaurant_id)
        .order_by(Category.sort_order, Category.id)
    ).all()


def get_category(restaurant_id, category_id):
    """Returns the category ONLY if it belongs to this restaurant, else None."""
    return db.session.scalar(
        db.select(Category).where(
            Category.id == category_id,
            Category.restaurant_id == restaurant_id,
        )
    )


def item_counts(restaurant_id):
    """{category_id: number of live (not deleted) items}."""
    rows = db.session.execute(
        db.select(MenuItem.category_id, func.count())
        .where(MenuItem.restaurant_id == restaurant_id, MenuItem.is_deleted.is_(False))
        .group_by(MenuItem.category_id)
    ).all()
    return {category_id: count for category_id, count in rows}


def _name_taken(restaurant_id, name, exclude_id=None):
    """Case-insensitive duplicate check: 'Momo' and 'momo' count as the same."""
    query = db.select(Category.id).where(
        Category.restaurant_id == restaurant_id,
        func.lower(Category.name) == name.lower(),
    )
    if exclude_id is not None:
        query = query.where(Category.id != exclude_id)
    return db.session.scalar(query) is not None


def create_category(restaurant_id, raw_name):
    name = clean_name(raw_name)
    if not name:
        raise MenuError("Enter a category name.")
    if _name_taken(restaurant_id, name):
        raise MenuError(f'A category named "{name}" already exists.')

    last_order = db.session.scalar(
        db.select(func.max(Category.sort_order)).where(Category.restaurant_id == restaurant_id)
    )
    category = Category(restaurant_id=restaurant_id, name=name,
                        sort_order=(last_order or 0) + 1)
    db.session.add(category)
    db.session.flush()  # gives the new category an id
    return category


def rename_category(category, raw_name):
    """Renames the category and returns the OLD name (for the audit log)."""
    name = clean_name(raw_name)
    if not name:
        raise MenuError("Enter a category name.")
    if _name_taken(category.restaurant_id, name, exclude_id=category.id):
        raise MenuError(f'A category named "{name}" already exists.')
    old_name = category.name
    category.name = name
    return old_name


def toggle_category(category):
    """Hide or show a category. Returns the new is_active value."""
    category.is_active = not category.is_active
    return category.is_active


def move_category(restaurant_id, category_id, direction):
    """Swap a category with its neighbour, then renumber everything 1..n.

    Renumbering keeps the order values tidy, so repeated moves never drift.
    Moving the first item up (or the last down) changes nothing.
    """
    categories = list_categories(restaurant_id)
    ids = [c.id for c in categories]
    if category_id not in ids:
        return False

    i = ids.index(category_id)
    j = i - 1 if direction == "up" else i + 1
    if 0 <= j < len(categories):
        categories[i], categories[j] = categories[j], categories[i]

    for position, category in enumerate(categories, start=1):
        category.sort_order = position
    return True


def delete_category(category):
    """Delete only if the category has no items at all (even deleted ones)."""
    live = db.session.scalar(
        db.select(func.count()).select_from(MenuItem).where(
            MenuItem.category_id == category.id, MenuItem.is_deleted.is_(False)
        )
    )
    total = db.session.scalar(
        db.select(func.count()).select_from(MenuItem).where(MenuItem.category_id == category.id)
    )
    if live:
        raise MenuError(
            f'"{category.name}" still has {live} item(s). Move or delete them first, '
            "or hide the category instead."
        )
    if total:
        raise MenuError(
            f'"{category.name}" has deleted items that are kept for old bills, '
            "so it cannot be removed. Hide the category instead."
        )
    db.session.delete(category)