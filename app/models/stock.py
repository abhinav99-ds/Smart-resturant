"""Stock items, the movement log and recipes."""
from ..extensions import db
from ..utils.units import format_quantity
from .base import TimestampMixin, utcnow

MOVE_RECEIVED = "received"
MOVE_USED = "used"
MOVE_WASTED = "wasted"
MOVE_CORRECTION = "correction"
MOVE_RECIPE = "recipe"          # used automatically by served orders (Part B)


class StockItem(TimestampMixin, db.Model):
    __tablename__ = "stock_items"
    __table_args__ = (
        db.UniqueConstraint("restaurant_id", "name", name="uq_stock_items_restaurant_name"),
        db.CheckConstraint("kind IN ('weight','volume','count')", name="kind_valid"),
        db.CheckConstraint("quantity >= 0", name="quantity_non_negative"),
        db.CheckConstraint("low_level >= 0", name="low_level_non_negative"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    kind = db.Column(db.String(10), nullable=False)          # weight, volume or count
    quantity = db.Column(db.Integer, nullable=False, default=0)    # base units (g, ml, pieces)
    low_level = db.Column(db.Integer, nullable=False, default=0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    @property
    def quantity_text(self):
        return format_quantity(self.kind, self.quantity)

    @property
    def low_text(self):
        return format_quantity(self.kind, self.low_level) if self.low_level else "-"

    @property
    def is_empty(self):
        return self.quantity == 0

    @property
    def is_low(self):
        return self.low_level > 0 and self.quantity <= self.low_level

    def __repr__(self):
        return f"<StockItem {self.name} {self.quantity}>"


class StockMovement(db.Model):
    """One permanent row per change. Nobody edits a quantity directly."""

    __tablename__ = "stock_movements"
    __table_args__ = (
        db.CheckConstraint(
            "kind IN ('received','used','wasted','correction','recipe')", name="kind_valid"),
        db.CheckConstraint("delta <> 0", name="delta_not_zero"),
        db.CheckConstraint("balance_after >= 0", name="balance_non_negative"),
        # An order can reduce a given stock item only once (used by Part B).
        db.UniqueConstraint("order_id", "stock_item_id", name="uq_stock_movements_order_item"),
        db.Index("ix_stock_movements_item_created", "stock_item_id", "created_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True)
    stock_item_id = db.Column(db.Integer, db.ForeignKey("stock_items.id"), nullable=False)
    kind = db.Column(db.String(12), nullable=False)
    delta = db.Column(db.Integer, nullable=False)             # signed, base units
    balance_after = db.Column(db.Integer, nullable=False)
    note = db.Column(db.String(255))
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    order_id = db.Column(db.Integer, db.ForeignKey("orders.id"))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    stock_item = db.relationship("StockItem")

    @property
    def delta_text(self):
        sign = "+" if self.delta > 0 else "-"
        return sign + format_quantity(self.stock_item.kind, abs(self.delta))

    @property
    def balance_text(self):
        return format_quantity(self.stock_item.kind, self.balance_after)


class RecipeLine(TimestampMixin, db.Model):
    """How much of a stock item ONE portion of a menu item uses (used by Part B)."""

    __tablename__ = "recipe_lines"
    __table_args__ = (
        db.UniqueConstraint("menu_item_id", "stock_item_id", name="uq_recipe_lines_item_stock"),
        db.CheckConstraint("amount > 0", name="amount_positive"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True)
    menu_item_id = db.Column(db.Integer, db.ForeignKey("menu_items.id"), nullable=False, index=True)
    stock_item_id = db.Column(db.Integer, db.ForeignKey("stock_items.id"), nullable=False)
    amount = db.Column(db.Integer, nullable=False)            # base units per portion

    menu_item = db.relationship("MenuItem")
    stock_item = db.relationship("StockItem")