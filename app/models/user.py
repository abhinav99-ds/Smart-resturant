"""Staff roles and user accounts."""
import hashlib

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from ..extensions import db
from .base import TimestampMixin

ROLE_ADMIN = "admin"
ROLE_CASHIER = "cashier"
ROLE_KITCHEN = "kitchen"


class StaffRole(TimestampMixin, db.Model):
    __tablename__ = "staff_roles"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(30), nullable=False, unique=True)
    description = db.Column(db.String(255))

    def __repr__(self):
        return f"<StaffRole {self.name}>"


class User(UserMixin, TimestampMixin, db.Model):
    __tablename__ = "users"
    __table_args__ = (
        # The same username may exist in two different restaurants,
        # but only once inside one restaurant.
        db.UniqueConstraint("restaurant_id", "username", name="uq_users_restaurant_username"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(
        db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True
    )
    role_id = db.Column(db.Integer, db.ForeignKey("staff_roles.id"), nullable=False)

    full_name = db.Column(db.String(120), nullable=False)
    username = db.Column(db.String(50), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    last_login_at = db.Column(db.DateTime)
    must_change_password = db.Column(
        db.Boolean, nullable=False, default=False, server_default=db.false())
    

    restaurant = db.relationship("Restaurant")
    role = db.relationship("StaffRole")

    def set_password(self, plain_password):
        self.password_hash = generate_password_hash(plain_password)

    def check_password(self, plain_password):
        return check_password_hash(self.password_hash, plain_password)

    def session_stamp(self):
        """A fingerprint of the current password. If the password changes, it changes."""
        return hashlib.sha256(self.password_hash.encode()).hexdigest()[:16]

    def get_id(self):
        """What Flask-Login stores in the cookie: the id plus the fingerprint."""
        return f"{self.id}:{self.session_stamp()}"

    def __repr__(self):
        return f"<User {self.username}>"