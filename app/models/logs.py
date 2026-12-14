"""Access logs, audit logs, Excel export logs and idempotency keys."""
from ..extensions import db
from .base import utcnow


class AccessLog(db.Model):
    """One row per ordering-access check (Wi-Fi / GPS / PIN)."""

    __tablename__ = "access_logs"

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(
        db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True
    )
    table_id = db.Column(db.Integer, db.ForeignKey("restaurant_tables.id"))
    ip_address = db.Column(db.String(45))      # long enough for IPv6
    wifi_passed = db.Column(db.Boolean)
    gps_passed = db.Column(db.Boolean)
    distance_m = db.Column(db.Float)
    gps_accuracy_m = db.Column(db.Float)
    result = db.Column(db.String(20), nullable=False)   # allowed / blocked
    reason = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)


class AuditLog(db.Model):
    """Who did what: discounts, payments, voids, QR regeneration, role changes."""

    __tablename__ = "audit_logs"
    __table_args__ = (db.Index("ix_audit_entity", "entity_type", "entity_id"),)

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(
        db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    action = db.Column(db.String(60), nullable=False)
    entity_type = db.Column(db.String(40))
    entity_id = db.Column(db.Integer)
    details = db.Column(db.JSON)
    ip_address = db.Column(db.String(45))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)


class ExcelExportLog(db.Model):
    """Every export attempt, successful or failed, so failures can be retried."""

    __tablename__ = "excel_export_logs"
    __table_args__ = (
        db.CheckConstraint("status IN ('success','failed')", name="status_valid"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(
        db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True
    )
    report_type = db.Column(db.String(30), nullable=False)  # daily / weekly / monthly / all
    period_start = db.Column(db.Date)
    period_end = db.Column(db.Date)
    file_path = db.Column(db.String(255))
    row_count = db.Column(db.Integer)
    status = db.Column(db.String(20), nullable=False)
    error_message = db.Column(db.Text)
    requested_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class IdempotencyKey(db.Model):
    """Remembers requests already processed, so repeats return the same result."""

    __tablename__ = "idempotency_keys"

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(100), nullable=False, unique=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurants.id"), nullable=False)
    session_id = db.Column(db.Integer, db.ForeignKey("table_sessions.id"))
    endpoint = db.Column(db.String(60), nullable=False)
    response_snapshot = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)