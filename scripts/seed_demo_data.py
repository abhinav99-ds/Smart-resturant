"""Create a demo cafe with staff, menu and tables (development only).

Run from the project root:
    python scripts/seed_demo_data.py
    python scripts/seed_demo_data.py --reset    (wipes ALL data first)
"""
import os
import secrets
import sys
from pathlib import Path

# Let this script find the "app" package when run from the scripts folder.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import (  # noqa: E402
    ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN,
    Category, MenuItem, Restaurant, RestaurantSettings, RestaurantTable,
    StaffRole, User,
)
from app.utils.money import rupees_to_paisa  # noqa: E402

DEMO_SLUG = "himalayan-brew"

ROLES = [
    (ROLE_ADMIN, "Full access: settings, menu, tables, staff, reports"),
    (ROLE_CASHIER, "Orders, billing, payments and receipts"),
    (ROLE_KITCHEN, "View and update order preparation status"),
]

DEMO_USERS = [
    ("admin", "Demo Admin", ROLE_ADMIN),
    ("cashier", "Demo Cashier", ROLE_CASHIER),
    ("kitchen", "Demo Kitchen", ROLE_KITCHEN),
]

# category -> [(item name, description, price in NPR)]
MENU = {
    "Breakfast": [
        ("Aloo Paratha with Curd", "Stuffed potato flatbread served with fresh curd and pickle.", "180"),
        ("Pancakes with Honey", "Three fluffy pancakes drizzled with honey.", "250"),
        ("Egg Sandwich", "Toasted sandwich with fried egg, cheese and vegetables.", "200"),
    ],
    "Snacks": [
        ("French Fries", "Crispy salted fries with ketchup.", "220"),
        ("Chicken Chilli", "Spicy Nepali-Chinese style chilli chicken.", "380"),
        ("Veg Spring Roll", "Crispy rolls filled with vegetables, served with sauce.", "200"),
    ],
    "Momo": [
        ("Veg Momo", "Steamed dumplings filled with seasoned vegetables.", "120"),
        ("Buff Momo", "Steamed buffalo meat dumplings with tomato achar.", "140"),
        ("Chicken Momo", "Steamed chicken dumplings with tomato achar.", "150"),
        ("Chicken Jhol Momo", "Chicken momo served in warm, spicy sesame-tomato soup.", "190"),
    ],
    "Pizza": [
        ("Margherita Pizza", "Tomato sauce, mozzarella and basil.", "450"),
        ("Pepperoni Pizza", "Mozzarella and spicy pepperoni slices.", "550"),
        ("Chicken Supreme Pizza", "Grilled chicken, capsicum, onion and olives.", "650"),
    ],
    "Burger": [
        ("Veg Burger", "Crispy vegetable patty with lettuce and house sauce.", "280"),
        ("Chicken Burger", "Juicy chicken patty with cheese and lettuce.", "350"),
    ],
    "Drinks": [
        ("Milk Tea", "Traditional Nepali milk tea.", "50"),
        ("Masala Tea", "Milk tea with ginger, cardamom and spices.", "60"),
        ("Lemon Soda", "Fresh lemon with soda, sweet or salty.", "120"),
    ],
    "Coffee": [
        ("Americano", "Espresso with hot water.", "150"),
        ("Cappuccino", "Espresso with steamed milk and foam.", "180"),
        ("Cold Coffee", "Chilled blended coffee with milk and ice cream.", "200"),
    ],
    "Desserts": [
        ("Brownie with Ice Cream", "Warm chocolate brownie with vanilla ice cream.", "300"),
        ("Cheesecake Slice", "Creamy baked cheesecake with berry sauce.", "350"),
    ],
    "Main Course": [
        ("Dal Bhat Set", "Rice, lentil soup, vegetable curry, saag and pickle.", "400"),
        ("Chicken Thukpa", "Himalayan noodle soup with chicken and vegetables.", "320"),
        ("Chicken Fried Rice", "Wok-fried rice with chicken and egg.", "350"),
    ],
}

TABLE_COUNT = 8


def wipe_all_data():
    """Delete every row from every table (children first)."""
    for table in reversed(db.metadata.sorted_tables):
        db.session.execute(table.delete())
    db.session.commit()


def seed():
    # 1. Roles (shared by all restaurants): reuse them if they already exist.
    roles = {}
    for name, description in ROLES:
        role = db.session.scalar(db.select(StaffRole).filter_by(name=name))
        if role is None:
            role = StaffRole(name=name, description=description)
            db.session.add(role)
        roles[name] = role

    # 2. The restaurant and its settings.
    cafe = Restaurant(
        name="Himalayan Brew Cafe",
        slug=DEMO_SLUG,
        address="Demo Street, Kathmandu",
        phone="01-4000000",
    )
    cafe.settings = RestaurantSettings(
        # DEMO coordinates. Replace with the real cafe location in Settings later.
        latitude=27.7172,
        longitude=85.3240,
        registered_ips=[],
        opening_hours={"daily": {"open": "08:00", "close": "21:00"}},
    )
    db.session.add(cafe)
    db.session.flush()  # assigns ids without saving permanently yet

    # 3. Staff accounts with random passwords.
    credentials = []
    for username, full_name, role_name in DEMO_USERS:
        password = secrets.token_urlsafe(9)
        user = User(
            restaurant_id=cafe.id,
            role_id=roles[role_name].id,
            full_name=full_name,
            username=username,
        )
        user.set_password(password)
        db.session.add(user)
        credentials.append((username, role_name, password))

    # 4. Categories and menu items.
    item_count = 0
    for cat_order, (cat_name, items) in enumerate(MENU.items(), start=1):
        category = Category(restaurant_id=cafe.id, name=cat_name, sort_order=cat_order)
        db.session.add(category)
        db.session.flush()
        for item_order, (name, description, price) in enumerate(items, start=1):
            db.session.add(MenuItem(
                restaurant_id=cafe.id,
                category_id=category.id,
                name=name,
                description=description,
                price_paisa=rupees_to_paisa(price),
                sort_order=item_order,
            ))
            item_count += 1

    # 5. Tables 01 to 08. Each gets a random QR token automatically.
    for number in range(1, TABLE_COUNT + 1):
        db.session.add(RestaurantTable(restaurant_id=cafe.id, table_number=f"{number:02d}"))

    db.session.commit()

    print(f"Created restaurant: {cafe.name}")
    print(f"Created {len(ROLES)} roles, {len(DEMO_USERS)} staff users, "
          f"{len(MENU)} categories, {item_count} menu items, {TABLE_COUNT} tables.")
    print()
    print("Demo staff logins (shown ONCE, copy them now):")
    for username, role_name, password in credentials:
        print(f"  {username:<8} ({role_name:<7})  password: {password}")
    print()
    print("Lost them? Run:  python scripts/seed_demo_data.py --reset")


def main():
    if os.environ.get("APP_ENV", "development") == "production":
        sys.exit("Refusing to seed demo data in production.")

    reset = "--reset" in sys.argv
    app = create_app()

    with app.app_context():
        if reset:
            answer = input("This deletes ALL data in the database. Type YES to continue: ")
            if answer.strip() != "YES":
                print("Cancelled. Nothing was changed.")
                return
            wipe_all_data()
        elif db.session.scalar(db.select(Restaurant).filter_by(slug=DEMO_SLUG)):
            print("Demo data already exists. Use --reset to wipe and recreate it.")
            return
        seed()


if __name__ == "__main__":
    main()