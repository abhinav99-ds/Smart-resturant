"""Bill requests, bills and payments."""
from ..extensions import db
from .base import TimestampMixin, utcnow

BILL_DRAFT = "draft"
BILL_FINALIZED = "finalized"
BILL_PAID = "paid"
BILL_VOID = "void"

PAYMENT_METHODS = ("cash", "esewa", "khalti", "bank_transfer", "card", "other")


class BillRequest(TimestampMixin, db.Model):
    __tablename__ = "bill_requests"
    __table_args__ = (
        db.CheckConstraint("status IN ('pending','handled')", name="status_valid"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(
        db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True
    )
    # unique=True: one bill request per session, so pressing the button twice
    # can never create two.
    session_id = db.Column(
        db.Integer, db.ForeignKey("table_sessions.id"), nullable=False, unique=True
    )
    request_code = db.Column(db.String(30), nullable=False, unique=True)
    customer_name = db.Column(db.String(120), nullable=False)
    customer_phone = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="pending")
    requested_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    session = db.relationship("TableSession", back_populates="bill_request")


class Bill(TimestampMixin, db.Model):
    __tablename__ = "bills"
    __table_args__ = (
        db.CheckConstraint(
            "status IN ('draft','finalized','paid','void')", name="status_valid"
        ),
        db.CheckConstraint("subtotal_paisa >= 0", name="subtotal_non_negative"),
        db.CheckConstraint(
            "discount_paisa >= 0 AND discount_paisa <= subtotal_paisa", name="discount_valid"
        ),
        db.CheckConstraint("tax_paisa >= 0 AND service_charge_paisa >= 0", name="charges_non_negative"),
        db.CheckConstraint(
            "grand_total_paisa = subtotal_paisa - discount_paisa + tax_paisa + service_charge_paisa",
            name="grand_total_matches",
        ),
        db.UniqueConstraint("restaurant_id", "bill_number", name="uq_bills_restaurant_number"),
        db.Index("ix_bills_restaurant_status", "restaurant_id", "status"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurants.id"), nullable=False)
    # unique=True: exactly one bill per session.
    session_id = db.Column(
        db.Integer, db.ForeignKey("table_sessions.id"), nullable=False, unique=True
    )
    bill_number = db.Column(db.String(30), nullable=False)

    subtotal_paisa = db.Column(db.Integer, nullable=False)
    discount_paisa = db.Column(db.Integer, nullable=False, default=0)
    tax_paisa = db.Column(db.Integer, nullable=False, default=0)
    service_charge_paisa = db.Column(db.Integer, nullable=False, default=0)
    grand_total_paisa = db.Column(db.Integer, nullable=False)

    # The rates used to calculate this bill (basis points: 1300 = 13%).
    tax_bp_applied = db.Column(db.Integer, nullable=False, default=0)
    service_charge_bp_applied = db.Column(db.Integer, nullable=False, default=0)

    status = db.Column(db.String(20), nullable=False, default=BILL_DRAFT)
    discount_reason = db.Column(db.String(255))
    discount_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    finalized_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    finalized_at = db.Column(db.DateTime)
    paid_at = db.Column(db.DateTime)
    last_exported_at = db.Column(db.DateTime)  # set when the Excel export succeeds

    session = db.relationship("TableSession", back_populates="bill")
    payments = db.relationship("Payment", back_populates="bill", order_by="Payment.confirmed_at")


class Payment(TimestampMixin, db.Model):
    __tablename__ = "payments"
    __table_args__ = (
        db.CheckConstraint(
            "method IN ('cash','esewa','khalti','bank_transfer','card','other')",
            name="method_valid",
        ),
        db.CheckConstraint("amount_paisa > 0", name="amount_positive"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(
        db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True
    )
    bill_id = db.Column(db.Integer, db.ForeignKey("bills.id"), nullable=False, index=True)
    method = db.Column(db.String(20), nullable=False)
    amount_paisa = db.Column(db.Integer, nullable=False)
    reference_note = db.Column(db.String(255))  # e.g. eSewa transaction ID typed by staff
    # Always a staff member. Digital payments are confirmed BY STAFF, not auto-verified.
    confirmed_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    confirmed_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    bill = db.relationship("Bill", back_populates="payments")