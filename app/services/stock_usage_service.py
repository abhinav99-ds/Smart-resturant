"""Reduce stock when an order is served, and the stock usage report.

consume_for_order never commits. The caller (order_status_service) commits it together
with the status change, so both happen or neither does.
"""
from ..extensions import db
from ..models import MOVE_RECIPE, RecipeLine, StockItem, StockMovement
from ..utils.units import format_quantity
from . import history_service
from .audit_service import log_action


class StockConflict(Exception):
    """Another change touched the same stock at the same moment."""


def needs_for_order(order):
    """{stock_item_id: base units needed} for everything in this order."""
    portions = {}
    for line in order.items:
        portions[line.menu_item_id] = portions.get(line.menu_item_id, 0) + line.quantity
    if not portions:
        return {}
    rows = db.session.execute(
        db.select(RecipeLine.menu_item_id, RecipeLine.stock_item_id, RecipeLine.amount)
        .where(RecipeLine.restaurant_id == order.restaurant_id,
               RecipeLine.menu_item_id.in_(list(portions)))).all()
    needs = {}
    for menu_id, stock_id, amount in rows:
        needs[stock_id] = needs.get(stock_id, 0) + amount * portions[menu_id]
    return needs


def consume_for_order(order, user):
    """Take the recipe amounts out of stock. Stops at zero and records any shortage."""
    needs = needs_for_order(order)
    if not needs:
        return
    order_id, number, rid, uid = order.id, order.order_number, order.restaurant_id, user.id

    # Rows are locked in id order (PostgreSQL). SQLite already holds its write lock here.
    stocks = db.session.scalars(
        db.select(StockItem)
        .where(StockItem.id.in_(list(needs)), StockItem.restaurant_id == rid,
               StockItem.is_active.is_(True))
        .order_by(StockItem.id).with_for_update()).all()

    short = []
    for stock in stocks:
        need, have = needs[stock.id], stock.quantity
        take = min(need, have)
        missing = need - take
        if take > 0:
            changed = db.session.execute(
                db.update(StockItem)
                .where(StockItem.id == stock.id, StockItem.quantity == have)
                .values(quantity=have - take)
                .execution_options(synchronize_session=False))
            if changed.rowcount != 1:
                raise StockConflict()
            note = f"Order #{number}"
            if missing:
                note += f" (short by {format_quantity(stock.kind, missing)})"
            db.session.add(StockMovement(
                restaurant_id=rid, stock_item_id=stock.id, kind=MOVE_RECIPE, delta=-take,
                balance_after=have - take, note=note, user_id=uid, order_id=order_id))
        if missing:
            short.append({"name": stock.name, "short": format_quantity(stock.kind, missing)})
    if short:
        log_action("stock_shortfall", rid, user_id=uid, entity_type="order", entity_id=order_id,
                   details={"order_number": number, "items": short})
    db.session.flush()        # surfaces a duplicate-reduction error HERE, before the commit


def _fmt(item, value):
    return format_quantity(item.kind, value) if value else "-"


def usage_report(restaurant_id, start, end):
    """One row per active stock item for the Nepal days start..end (inclusive)."""
    lo, hi = history_service.utc_bounds(start, end)
    sums = {}
    for item_id, kind, total in db.session.execute(
            db.select(StockMovement.stock_item_id, StockMovement.kind,
                      db.func.sum(StockMovement.delta))
            .where(StockMovement.restaurant_id == restaurant_id,
                   StockMovement.created_at >= lo, StockMovement.created_at < hi)
            .group_by(StockMovement.stock_item_id, StockMovement.kind)).all():
        sums.setdefault(item_id, {})[kind] = int(total)

    items = db.session.scalars(
        db.select(StockItem)
        .where(StockItem.restaurant_id == restaurant_id, StockItem.is_active.is_(True))
        .order_by(db.func.lower(StockItem.name))).all()
    rows = []
    for item in items:
        s = sums.get(item.id, {})
        correction = s.get("correction", 0)
        rows.append({
            "id": item.id, "name": item.name,
            "received": _fmt(item, abs(s.get("received", 0))),
            "used": _fmt(item, abs(s.get("used", 0))),
            "wasted": _fmt(item, abs(s.get("wasted", 0))),
            "orders": _fmt(item, abs(s.get("recipe", 0))),
            "correction": (("+" if correction > 0 else "-") + format_quantity(item.kind, abs(correction))
                           if correction else "-"),
            "current": item.quantity_text,
            "low": item.is_empty or item.is_low,
        })
    return rows