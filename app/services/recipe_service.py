"""Recipes: how much of each stock item ONE portion of a menu item uses."""
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from ..extensions import db
from ..models import RecipeLine
from ..utils.units import kind_for_unit, parse_quantity
from . import item_service, stock_service
from .audit_service import log_action

MAX_LINES = 20
KIND_HINT = {"weight": "weight (g or kg)", "volume": "volume (ml or L)", "count": "pieces"}


class RecipeError(Exception):
    """A rule was broken. The message is safe to show to staff."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def menu_items_with_counts(restaurant_id, search=None):
    """[(menu item, number of recipe lines)] for every live menu item."""
    counts = dict(db.session.execute(
        db.select(RecipeLine.menu_item_id, func.count())
        .where(RecipeLine.restaurant_id == restaurant_id)
        .group_by(RecipeLine.menu_item_id)).all())
    items = item_service.list_items(restaurant_id, None, search)
    return [(item, counts.get(item.id, 0)) for item in items]


def lines_for(restaurant_id, menu_item_id):
    return db.session.scalars(
        db.select(RecipeLine).options(joinedload(RecipeLine.stock_item))
        .where(RecipeLine.restaurant_id == restaurant_id,
               RecipeLine.menu_item_id == menu_item_id)
        .order_by(RecipeLine.id)).all()


def set_line(restaurant_id, menu_item, user, stock_item_id, raw_amount, unit):
    """Add an ingredient, or replace its amount if it is already in the recipe."""
    if not isinstance(stock_item_id, int):
        raise RecipeError("Choose an ingredient.")
    stock = stock_service.get_item(restaurant_id, stock_item_id)
    if stock is None or not stock.is_active:
        raise RecipeError("Choose an active stock item.")
    if kind_for_unit(unit) != stock.kind:
        raise RecipeError(f'"{stock.name}" is counted in {KIND_HINT[stock.kind]}. '
                          "Choose a matching unit.")
    try:
        amount = parse_quantity(stock.kind, raw_amount, unit)
    except ValueError as error:
        raise RecipeError(str(error))

    menu_id, menu_name, stock_name, uid = menu_item.id, menu_item.name, stock.name, user.id
    existing = db.session.scalar(
        db.select(RecipeLine).where(RecipeLine.menu_item_id == menu_id,
                                    RecipeLine.stock_item_id == stock_item_id))
    if existing is not None:
        old = existing.amount
        existing.amount = amount
        action, details = "recipe_line_update", {"old": old, "new": amount}
    else:
        total = db.session.scalar(
            db.select(func.count()).select_from(RecipeLine).where(
                RecipeLine.menu_item_id == menu_id)) or 0
        if total >= MAX_LINES:
            raise RecipeError(f"A recipe can have at most {MAX_LINES} ingredients.")
        db.session.add(RecipeLine(restaurant_id=restaurant_id, menu_item_id=menu_id,
                                  stock_item_id=stock_item_id, amount=amount))
        action, details = "recipe_line_add", {"amount": amount}
    log_action(action, restaurant_id, user_id=uid, entity_type="menu_item", entity_id=menu_id,
               details={"menu_item": menu_name, "ingredient": stock_name, **details})
    try:
        db.session.commit()
    except IntegrityError:                     # two admins added the same ingredient at once
        db.session.rollback()
        raise RecipeError("Someone else just changed this recipe. Refresh the page.", 409)


def remove_line(restaurant_id, menu_item, user, line_id):
    line = db.session.scalar(
        db.select(RecipeLine).options(joinedload(RecipeLine.stock_item)).where(
            RecipeLine.id == line_id, RecipeLine.restaurant_id == restaurant_id,
            RecipeLine.menu_item_id == menu_item.id))
    if line is None:
        raise RecipeError("That ingredient is not in this recipe.", 404)
    details = {"menu_item": menu_item.name, "ingredient": line.stock_item.name}
    menu_id, uid = menu_item.id, user.id
    db.session.delete(line)
    log_action("recipe_line_remove", restaurant_id, user_id=uid,
               entity_type="menu_item", entity_id=menu_id, details=details)
    db.session.commit()