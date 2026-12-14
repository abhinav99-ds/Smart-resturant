"""Menu categories and food items."""
from ..extensions import db
from .base import TimestampMixin


class Category(TimestampMixin, db.Model):
    __tablename__ = "categories"
    __table_args__ = (
        db.UniqueConstraint("restaurant_id", "name", name="uq_categories_restaurant_name"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(
        db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True
    )
    name = db.Column(db.String(80), nullable=False)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    items = db.relationship(
        "MenuItem", back_populates="category", order_by="MenuItem.sort_order"
    )

    def __repr__(self):
        return f"<Category {self.name}>"


class MenuItem(TimestampMixin, db.Model):
    __tablename__ = "menu_items"
    __table_args__ = (
        db.CheckConstraint("price_paisa >= 0", name="price_non_negative"),
        db.Index("ix_menu_items_restaurant_category", "restaurant_id", "category_id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurants.id"), nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey("categories.id"), nullable=False)

    name = db.Column(db.String(120), nullable=False)
    description = db.Column(db.Text)
    price_paisa = db.Column(db.Integer, nullable=False)
    image_path = db.Column(db.String(255))
    is_available = db.Column(db.Boolean, nullable=False, default=True)
    is_deleted = db.Column(db.Boolean, nullable=False, default=False)
    sort_order = db.Column(db.Integer, nullable=False, default=0)

    category = db.relationship("Category", back_populates="items")

    def __repr__(self):
        return f"<MenuItem {self.name} {self.price_paisa}>"