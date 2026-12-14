"""Orders, order items and status history."""
from ..extensions import db
from .base import TimestampMixin, utcnow

ORDER_RECEIVED = "received"
ORDER_ACCEPTED = "accepted"
ORDER_PREPARING = "preparing"
ORDER_READY = "ready"
ORDER_SERVED = "served"
ORDER_CANCELLED = "cancelled"


class Order(TimestampMixin, db.Model):
    __tablename__ = "orders"
    __table_args__ = (
        db.CheckConstraint(
            "status IN ('received','accepted','preparing','ready','served','cancelled')",
            name="status_valid",
        ),
        # Order numbers restart every day: #1, #2, #3 ... per restaurant per date.
        db.UniqueConstraint(
            "restaurant_id", "order_date", "order_number", name="uq_orders_daily_number"
        ),
        db.Index("ix_orders_restaurant_status", "restaurant_id", "status"),
        db.Index("ix_orders_restaurant_placed", "restaurant_id", "placed_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurants.id"), nullable=False)
    session_id = db.Column(
        db.Integer, db.ForeignKey("table_sessions.id"), nullable=False, index=True
    )

    order_date = db.Column(db.Date, nullable=False)
    order_number = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(20), nullable=False, default=ORDER_RECEIVED)
    cancel_reason = db.Column(db.String(255))

    verification_method = db.Column(db.String(20))   # how this order was authorized
    device_id = db.Column(db.String(64))             # which phone placed it
    idempotency_key = db.Column(db.String(100), unique=True)

    placed_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    accepted_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"))

    session = db.relationship("TableSession", back_populates="orders")
    items = db.relationship(
        "OrderItem", back_populates="order", cascade="all, delete-orphan"
    )
    history = db.relationship(
        "OrderStatusHistory", back_populates="order", order_by="OrderStatusHistory.changed_at"
    )

    def __repr__(self):
        return f"<Order #{self.order_number} {self.status}>"


class OrderItem(TimestampMixin, db.Model):
    __tablename__ = "order_items"
    __table_args__ = (
        db.CheckConstraint("quantity > 0", name="quantity_positive"),
        db.CheckConstraint("unit_price_paisa >= 0", name="price_non_negative"),
        db.CheckConstraint(
            "line_total_paisa = unit_price_paisa * quantity", name="line_total_matches"
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("orders.id"), nullable=False, index=True)
    menu_item_id = db.Column(db.Integer, db.ForeignKey("menu_items.id"), nullable=False)

    # Snapshot: copied from the menu at the moment of ordering.
    item_name_snapshot = db.Column(db.String(120), nullable=False)
    unit_price_paisa = db.Column(db.Integer, nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    line_total_paisa = db.Column(db.Integer, nullable=False)
    special_instructions = db.Column(db.String(255))

    order = db.relationship("Order", back_populates="items")
    menu_item = db.relationship("MenuItem")


class OrderStatusHistory(db.Model):
    """Append-only record of every status change (no updated_at on purpose)."""

    __tablename__ = "order_status_history"

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("orders.id"), nullable=False, index=True)
    old_status = db.Column(db.String(20))
    new_status = db.Column(db.String(20), nullable=False)
    changed_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"))  # null = customer/system
    changed_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    order = db.relationship("Order", back_populates="history")