"""Restaurant and its settings."""
import secrets

from ..extensions import db
from .base import TimestampMixin


def _new_pin_secret():
    """Random per-restaurant secret used to derive the daily PIN."""
    return secrets.token_hex(16)


class Restaurant(TimestampMixin, db.Model):
    __tablename__ = "restaurants"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    slug = db.Column(db.String(60), nullable=False, unique=True)
    logo_path = db.Column(db.String(255))
    address = db.Column(db.String(255))
    phone = db.Column(db.String(30))
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    # uselist=False means one settings row per restaurant, not a list.
    settings = db.relationship(
        "RestaurantSettings",
        back_populates="restaurant",
        uselist=False,
        cascade="all, delete-orphan",
    )

    def __repr__(self):
        return f"<Restaurant {self.id} {self.name}>"


class RestaurantSettings(TimestampMixin, db.Model):
    __tablename__ = "restaurant_settings"
    __table_args__ = (
        db.CheckConstraint("gps_radius_m > 0", name="radius_positive"),
        db.CheckConstraint("tax_bp BETWEEN 0 AND 10000", name="tax_range"),
        db.CheckConstraint("service_charge_bp BETWEEN 0 AND 10000", name="service_range"),
        db.CheckConstraint("default_discount_bp BETWEEN 0 AND 10000", name="discount_range"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(
        db.Integer, db.ForeignKey("restaurants.id"), nullable=False, unique=True
    )

    # Billing. Percentages are in basis points: 1300 = 13.00%.
    currency_code = db.Column(db.String(3), nullable=False, default="NPR")
    tax_bp = db.Column(db.Integer, nullable=False, default=1300)
    service_charge_bp = db.Column(db.Integer, nullable=False, default=0)
    default_discount_bp = db.Column(db.Integer, nullable=False, default=0)

    # Location security (Wi-Fi OR GPS).
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)
    gps_radius_m = db.Column(db.Integer, nullable=False, default=200)
    max_gps_accuracy_m = db.Column(db.Integer, nullable=False, default=100)
    registered_ips = db.Column(db.JSON, nullable=False, default=list)

    # How long a verified device may keep ordering without re-checking GPS.
    order_grant_minutes = db.Column(db.Integer, nullable=False, default=30)
    ordering_enabled = db.Column(db.Boolean, nullable=False, default=True)

    # Optional daily PIN.
    daily_pin_enabled = db.Column(db.Boolean, nullable=False, default=False)
    pin_valid_hours = db.Column(db.Integer, nullable=False, default=24)
    pin_secret = db.Column(db.String(64), nullable=False, default=_new_pin_secret)

    opening_hours = db.Column(db.JSON)

    restaurant = db.relationship("Restaurant", back_populates="settings")