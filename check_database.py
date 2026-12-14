"""TEMPORARY: inspect the REAL database (instance/restaurant.db)."""
from sqlalchemy import func, inspect, text

from app import create_app
from app.extensions import db
from app.models import (
    Category, MenuItem, Restaurant, RestaurantTable, StaffRole, User,
)
from app.utils.money import format_money

app = create_app()

with app.app_context():
    # 1. Which tables exist?
    names = sorted(inspect(db.engine).get_table_names())
    print(f"1. Tables in the database: {len(names)} (18 ours + alembic_version)")
    for name in names:
        print(f"   - {name}")

    # 2. Is the one-open-session-per-table rule really in the database?
    index_sql = db.session.execute(text(
        "SELECT sql FROM sqlite_master WHERE name = 'uq_table_sessions_one_open_per_table'"
    )).scalar()
    print(f"2. One-open-session rule present: {'YES' if index_sql and 'WHERE' in index_sql else 'NO  <-- PROBLEM'}")
    print(f"   {index_sql}")

    # 3. Safety settings active on this connection?
    fk = db.session.execute(text("PRAGMA foreign_keys")).scalar()
    mode = db.session.execute(text("PRAGMA journal_mode")).scalar()
    print(f"3. Foreign keys: {'ON' if fk == 1 else 'OFF  <-- PROBLEM'}, journal mode: {mode}")

    # 4. Row counts.
    def count(model):
        return db.session.scalar(db.select(func.count()).select_from(model))

    print(f"4. Rows: restaurants={count(Restaurant)}, roles={count(StaffRole)}, "
          f"users={count(User)}, categories={count(Category)}, "
          f"menu items={count(MenuItem)}, tables={count(RestaurantTable)}")

    # 5. Restaurant and settings.
    cafe = db.session.scalar(db.select(Restaurant))
    s = cafe.settings
    print(f"5. {cafe.name}: {s.tax_bp / 100:.2f}% VAT, GPS radius {s.gps_radius_m} m, "
          f"currency {s.currency_code}")

    # 6. A few menu items with prices.
    print("6. Sample menu:")
    for item in db.session.scalars(db.select(MenuItem).order_by(MenuItem.id).limit(5)):
        print(f"   {item.category.name:<10} {item.name:<24} {format_money(item.price_paisa)}")

    # 7. What a QR code for Table 05 will contain.
    table5 = db.session.scalar(db.select(RestaurantTable).filter_by(table_number="05"))
    print(f"7. Table 05 QR link will be: /t/{table5.qr_token}")