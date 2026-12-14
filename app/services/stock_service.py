"""Stock: items, quantities and the movement log.

Quantities change only through record_movement, which uses a conditional database
update ("only if the result is still valid"). That makes two simultaneous changes
safe, and it writes one permanent history row for every change.
"""
import unicodedata

from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import (
    MOVE_CORRECTION, MOVE_RECEIVED, MOVE_USED, MOVE_WASTED, ROLE_ADMIN,
    StockItem, StockMovement, User,
)
from ..utils.units import MAX_BASE, format_quantity, kind_for_unit, parse_quantity
from .audit_service import log_action
from .menu_service import clean_name

MANUAL_KINDS = (MOVE_RECEIVED, MOVE_USED, MOVE_WASTED, MOVE_CORRECTION)
NOTE_REQUIRED = (MOVE_WASTED, MOVE_CORRECTION)


class StockError(Exception):
    """A rule was broken. The message is safe to show to staff."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _qty(kind, raw, unit, allow_zero=False):
    try:
        return parse_quantity(kind, raw, unit, allow_zero)
    except ValueError as error:
        raise StockError(str(error))


def _blank_zero(raw):
    return raw.strip() if isinstance(raw, str) and raw.strip() else "0"


def _note(raw):
    return " ".join(raw.split())[:255] if isinstance(raw, str) else ""


def _name(raw):
    name = unicodedata.normalize("NFKC", clean_name(raw)).strip()
    if not 2 <= len(name) <= 100:
        raise StockError("Enter a name of 2 to 100 characters.")
    return name


def _canonical_name(name):
    return unicodedata.normalize("NFKC", name).strip().casefold()


def _name_taken(restaurant_id, name, exclude_id=None):
    query = db.select(StockItem.id, StockItem.name).where(
        StockItem.restaurant_id == restaurant_id)
    if exclude_id is not None:
        query = query.where(StockItem.id != exclude_id)
    canonical = _canonical_name(name)
    return any(_canonical_name(existing) == canonical
               for _item_id, existing in db.session.execute(query).all())


# ------------------------------------------------------------------ reading
def get_item(restaurant_id, item_id):
    """The item ONLY if it belongs to this restaurant, else None."""
    return db.session.scalar(
        db.select(StockItem).where(
            StockItem.id == item_id, StockItem.restaurant_id == restaurant_id))


def list_items(restaurant_id, search=None, only_low=False, include_inactive=False):
    query = db.select(StockItem).where(StockItem.restaurant_id == restaurant_id)
    if not include_inactive:
        query = query.where(StockItem.is_active.is_(True))
    if search:
        query = query.where(StockItem.name.icontains(search, autoescape=True))
    items = db.session.scalars(query.order_by(func.lower(StockItem.name))).all()
    if only_low:
        items = [i for i in items if i.is_empty or i.is_low]
    return items


def low_count(restaurant_id):
    """How many active items are empty or at/below their low level."""
    return db.session.scalar(
        db.select(func.count()).select_from(StockItem).where(
            StockItem.restaurant_id == restaurant_id, StockItem.is_active.is_(True),
            or_(StockItem.quantity == 0,
                and_(StockItem.low_level > 0, StockItem.quantity <= StockItem.low_level)))) or 0


def movements_for(restaurant_id, item_id, limit=100):
    """[(movement, staff name)] newest first."""
    return db.session.execute(
        db.select(StockMovement, User.full_name)
        .outerjoin(User, User.id == StockMovement.user_id)
        .where(StockMovement.restaurant_id == restaurant_id,
               StockMovement.stock_item_id == item_id)
        .order_by(StockMovement.created_at.desc(), StockMovement.id.desc())
        .limit(limit)).all()


# ----------------------------------------------------------------- creating
def create_item(restaurant_id, user, raw_name, unit, raw_quantity, raw_low):
    name = _name(raw_name)
    kind = kind_for_unit(unit)
    if kind is None:
        raise StockError("Choose how this item is counted.")
    quantity = _qty(kind, _blank_zero(raw_quantity), unit, allow_zero=True)
    low = _qty(kind, _blank_zero(raw_low), unit, allow_zero=True)
    if _name_taken(restaurant_id, name):
        raise StockError(f'"{name}" already exists in your stock.')

    user_id = user.id
    item = StockItem(restaurant_id=restaurant_id, name=name, kind=kind,
                     quantity=quantity, low_level=low)
    db.session.add(item)
    try:
        db.session.flush()
    except IntegrityError:                      # two people added the same name at once
        db.session.rollback()
        raise StockError(f'"{name}" already exists in your stock.')
    if quantity > 0:
        db.session.add(StockMovement(
            restaurant_id=restaurant_id, stock_item_id=item.id, kind=MOVE_RECEIVED,
            delta=quantity, balance_after=quantity, user_id=user_id, note="Opening stock"))
    log_action("stock_item_create", restaurant_id, user_id=user_id,
               entity_type="stock_item", entity_id=item.id,
               details={"name": name, "kind": kind, "quantity": quantity})
    db.session.commit()
    return item


# ---------------------------------------------------------------- movements
def _apply_delta(restaurant_id, item_id, kind, delta):
    """Add or remove stock atomically. Refuses to go below zero or above the maximum."""
    result = db.session.execute(
        db.update(StockItem)
        .where(StockItem.id == item_id, StockItem.restaurant_id == restaurant_id,
               StockItem.is_active.is_(True),
               StockItem.quantity + delta >= 0, StockItem.quantity + delta <= MAX_BASE)
        .values(quantity=StockItem.quantity + delta)
        .execution_options(synchronize_session=False))
    if result.rowcount == 1:
        return
    db.session.rollback()
    current = db.session.scalar(db.select(StockItem.quantity).where(StockItem.id == item_id))
    if current is not None and delta < 0 and current + delta < 0:
        raise StockError(f"Only {format_quantity(kind, current)} in stock.", 409)
    if current is not None and current + delta > MAX_BASE:
        raise StockError("That would be more than the largest quantity allowed.", 409)
    raise StockError("This item just changed. Refresh the page and try again.", 409)


def _set_count(restaurant_id, item_id, new_quantity):
    """Admin correction. Compare-and-set, so two people cannot both win. Returns the change."""
    old = db.session.scalar(
        db.select(StockItem.quantity).where(StockItem.id == item_id).with_for_update())
    if old is None or new_quantity == old:
        db.session.rollback()
        raise StockError("The count already matches. Nothing was changed.", 409)
    result = db.session.execute(
        db.update(StockItem)
        .where(StockItem.id == item_id, StockItem.restaurant_id == restaurant_id,
               StockItem.quantity == old)
        .values(quantity=new_quantity)
        .execution_options(synchronize_session=False))
    if result.rowcount != 1:
        db.session.rollback()
        raise StockError("This item just changed. Refresh the page and try again.", 409)
    return new_quantity - old


def record_movement(restaurant_id, item_id, user, kind, raw_quantity, unit, raw_note):
    """Receive, use, waste or correct stock. Returns (change, balance)."""
    if kind not in MANUAL_KINDS:
        raise StockError("Choose what happened to the stock.")
    if kind == MOVE_CORRECTION and user.role.name != ROLE_ADMIN:
        raise StockError("Only an administrator can correct a count.", 403)
    item = get_item(restaurant_id, item_id)
    if item is None:
        raise StockError("Stock item not found.", 404)
    if not item.is_active:
        raise StockError("This item is disabled. Enable it first.", 409)

    item_kind, name, user_id = item.kind, item.name, user.id
    note = _note(raw_note)
    if kind in NOTE_REQUIRED and not note:
        raise StockError("Please write a reason.")
    amount = _qty(item_kind, raw_quantity, unit, allow_zero=(kind == MOVE_CORRECTION))

    if kind == MOVE_CORRECTION:
        delta = _set_count(restaurant_id, item_id, amount)
    else:
        delta = amount if kind == MOVE_RECEIVED else -amount
        _apply_delta(restaurant_id, item_id, item_kind, delta)

    balance = db.session.scalar(db.select(StockItem.quantity).where(StockItem.id == item_id))
    db.session.add(StockMovement(
        restaurant_id=restaurant_id, stock_item_id=item_id, kind=kind, delta=delta,
        balance_after=balance, note=note or None, user_id=user_id))
    if kind == MOVE_CORRECTION:
        log_action("stock_correction", restaurant_id, user_id=user_id,
                   entity_type="stock_item", entity_id=item_id,
                   details={"name": name, "delta": delta, "balance": balance, "reason": note})
    db.session.commit()
    return delta, balance


# ------------------------------------------------------- editing (admin)
def update_item(item, user, raw_name, raw_low, unit):
    """Rename and change the low-stock level. Returns what changed."""
    name = _name(raw_name)
    if kind_for_unit(unit) != item.kind:
        raise StockError("Choose a unit that matches how this item is counted.")
    low = _qty(item.kind, _blank_zero(raw_low), unit, allow_zero=True)
    if _name_taken(item.restaurant_id, name, exclude_id=item.id):
        raise StockError(f'"{name}" already exists in your stock.')
    changes = {}
    if name != item.name:
        changes["name"] = {"old": item.name, "new": name}
        item.name = name
    if low != item.low_level:
        changes["low_level"] = {"old": item.low_level, "new": low}
        item.low_level = low
    log_action("stock_item_update", item.restaurant_id, user_id=user.id,
               entity_type="stock_item", entity_id=item.id, details=changes)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise StockError(f'"{name}" already exists in your stock.')
    return changes


def set_active(item, user, active):
    item.is_active = bool(active)
    log_action("stock_item_enable" if active else "stock_item_disable", item.restaurant_id,
               user_id=user.id, entity_type="stock_item", entity_id=item.id,
               details={"name": item.name})
    db.session.commit()