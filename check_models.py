"""TEMPORARY check script. Uses an in-memory database."""
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.extensions import db
from app.models import Category, MenuItem, Restaurant, RestaurantSettings, StaffRole, User
from app.utils.money import format_money, rupees_to_paisa

app = create_app("testing")

with app.app_context():
    db.create_all()

    # 1. Create a restaurant with default settings and an admin role.
    cafe = Restaurant(name="Himalayan Brew Cafe", slug="himalayan-brew")
    cafe.settings = RestaurantSettings()
    role = StaffRole(name="admin", description="Full access")
    db.session.add_all([cafe, role])
    db.session.commit()
    print(f"1. Saved: {cafe.name} (id {cafe.id})")

    s = cafe.settings
    print(f"2. Defaults: radius={s.gps_radius_m}m, tax={s.tax_bp / 100:.2f}%, "
          f"currency={s.currency_code}, pin secret length={len(s.pin_secret)}")

    # 2. User and password hashing.
    user = User(restaurant_id=cafe.id, role_id=role.id, full_name="Sita Sharma", username="sita")
    user.set_password("Test@12345")
    db.session.add(user)
    db.session.commit()
    print(f"3. Password right: {user.check_password('Test@12345')}, "
          f"wrong: {user.check_password('nope')}, role: {user.role.name}")
    print(f"   Stored hash starts with: {user.password_hash[:20]}...")

    # 3. Menu with money helpers.
    coffee = Category(restaurant_id=cafe.id, name="Coffee", sort_order=1)
    db.session.add(coffee)
    db.session.commit()
    item = MenuItem(restaurant_id=cafe.id, category_id=coffee.id,
                    name="Cold Coffee", price_paisa=rupees_to_paisa("200"))
    db.session.add(item)
    db.session.commit()
    print(f"4. {item.name}: {format_money(item.price_paisa)} in category "
          f"'{item.category.name}'; 40050 paisa shows as {format_money(40050)}")

    # 4. Duplicate username in the same restaurant must be refused.
    dup = User(restaurant_id=cafe.id, role_id=role.id, full_name="Other", username="sita")
    dup.set_password("x")
    db.session.add(dup)
    try:
        db.session.commit()
        print("5. PROBLEM: duplicate username was accepted")
    except IntegrityError:
        db.session.rollback()
        print("5. Duplicate username refused (good)")

    # 5. A row pointing to a restaurant that does not exist must be refused.
    ghost = MenuItem(restaurant_id=999, category_id=999, name="Ghost", price_paisa=100)
    db.session.add(ghost)
    try:
        db.session.commit()
        print("6. PROBLEM: foreign keys are not enforced")
    except IntegrityError:
        db.session.rollback()
        print("6. Invalid restaurant reference refused (foreign keys work)")