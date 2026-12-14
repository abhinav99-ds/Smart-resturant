"""Restaurant tables and table sessions."""
import secrets

from ..extensions import db
from .base import TimestampMixin, utcnow

SESSION_ACTIVE = "active"
SESSION_BILL_REQUESTED = "bill_requested"
SESSION_PAYMENT_PENDING = "payment_pending"
SESSION_CLOSED = "closed"
SESSION_VOIDED = "voided"

# A table with a session in one of these states is "in use".
OPEN_SESSION_STATUSES = (SESSION_ACTIVE, SESSION_BILL_REQUESTED, SESSION_PAYMENT_PENDING)


def _new_qr_token():
    """Random, unguessable token printed inside the QR code URL."""
    return secrets.token_urlsafe(16)


def _new_session_token():
    """Random token stored in the customer's cookie to prove it is their session."""
    return secrets.token_urlsafe(32)


class RestaurantTable(TimestampMixin, db.Model):
    __tablename__ = "restaurant_tables"
    __table_args__ = (
        db.UniqueConstraint("restaurant_id", "table_number", name="uq_tables_restaurant_number"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(
        db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True
    )
    table_number = db.Column(db.String(20), nullable=False)  # "05", "A1", "Garden 3"
    qr_token = db.Column(db.String(64), nullable=False, unique=True, default=_new_qr_token)
    qr_regenerated_at = db.Column(db.DateTime)
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    sessions = db.relationship("TableSession", back_populates="table")

    def __repr__(self):
        return f"<Table {self.table_number}>"


class TableSession(TimestampMixin, db.Model):
    __tablename__ = "table_sessions"
    __table_args__ = (
        db.CheckConstraint(
            "session_status IN ('active','bill_requested','payment_pending','closed','voided')",
            name="status_valid",
        ),
        # THE KEY RULE: at most one open session per table.
        db.Index(
            "uq_table_sessions_one_open_per_table",
            "table_id",
            unique=True,
            sqlite_where=db.text("session_status NOT IN ('closed', 'voided')"),
            postgresql_where=db.text("session_status NOT IN ('closed', 'voided')"),
        ),
        db.Index("ix_table_sessions_restaurant_status", "restaurant_id", "session_status"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurants.id"), nullable=False)
    table_id = db.Column(db.Integer, db.ForeignKey("restaurant_tables.id"), nullable=False)

    session_token = db.Column(
        db.String(64), nullable=False, unique=True, default=_new_session_token
    )
    customer_name = db.Column(db.String(120))    # empty until the bill is requested
    customer_phone = db.Column(db.String(20))    # empty until the bill is requested
    access_verified = db.Column(db.Boolean, nullable=False, default=False)
    verification_method = db.Column(db.String(20))  # wifi, gps, wifi+gps
    session_status = db.Column(db.String(20), nullable=False, default=SESSION_ACTIVE)

    started_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    last_order_at = db.Column(db.DateTime)
    bill_requested_at = db.Column(db.DateTime)
    closed_at = db.Column(db.DateTime)

    table = db.relationship("RestaurantTable", back_populates="sessions")
    orders = db.relationship(
        "Order", back_populates="session", order_by="Order.placed_at"
    )
    bill_request = db.relationship("BillRequest", back_populates="session", uselist=False)
    bill = db.relationship("Bill", back_populates="session", uselist=False)

    def __repr__(self):
        return f"<TableSession {self.id} table={self.table_id} {self.session_status}>"