"""TEMPORARY check script for Part 2B. Uses an in-memory database."""
from datetime import date

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.extensions import db
from app.models import (
    Bill, BillRequest, Category, MenuItem, Order, OrderItem, Payment,
    Restaurant, RestaurantSettings, RestaurantTable, StaffRole, TableSession,
    User, utcnow,
)
from app.utils.money import format_money

app = create_app("testing")


def refused(label, *objects):
    """Try to save objects that SHOULD be rejected by the database."""
    db.session.add_all(objects)
    try:
        db.session.commit()
        print(f"   PROBLEM: {label} was accepted")
    except IntegrityError:
        db.session.rollback()
        print(f"   OK: {label} refused")


with app.app_context():
    db.create_all()

    # ---- Setup: café, cashier, menu, two tables ----
    cafe = Restaurant(name="Himalayan Brew Cafe", slug="himalayan-brew")
    cafe.settings = RestaurantSettings()
    role = StaffRole(name="cashier")
    db.session.add_all([cafe, role])
    db.session.commit()

    cashier = User(restaurant_id=cafe.id, role_id=role.id, full_name="Ram Thapa", username="ram")
    cashier.set_password("Test@12345")
    cat = Category(restaurant_id=cafe.id, name="Menu")
    db.session.add_all([cashier, cat])
    db.session.commit()

    coffee = MenuItem(restaurant_id=cafe.id, category_id=cat.id, name="Cold Coffee", price_paisa=20000)
    momo = MenuItem(restaurant_id=cafe.id, category_id=cat.id, name="Chicken Momo", price_paisa=15000)
    pizza = MenuItem(restaurant_id=cafe.id, category_id=cat.id, name="Pizza", price_paisa=55000)
    t5 = RestaurantTable(restaurant_id=cafe.id, table_number="05")
    t6 = RestaurantTable(restaurant_id=cafe.id, table_number="06")
    db.session.add_all([coffee, momo, pizza, t5, t6])
    db.session.commit()

    print(f"1. Table 05 QR token length: {len(t5.qr_token)} (random, unguessable)")

    # ---- Sessions ----
    print("2. One open session per table")
    s5 = TableSession(restaurant_id=cafe.id, table_id=t5.id, access_verified=True, verification_method="gps")
    s6 = TableSession(restaurant_id=cafe.id, table_id=t6.id, access_verified=True, verification_method="wifi")
    db.session.add_all([s5, s6])
    db.session.commit()
    print("   OK: Table 05 and Table 06 each opened a session")

    refused("second open session for Table 05",
            TableSession(restaurant_id=cafe.id, table_id=t5.id, access_verified=True))

    s5.session_status = "closed"
    s5.closed_at = utcnow()
    db.session.commit()
    s5b = TableSession(restaurant_id=cafe.id, table_id=t5.id, access_verified=True, verification_method="gps")
    db.session.add(s5b)
    db.session.commit()
    print("   OK: after closing, a new Table 05 session was accepted")

    # ---- Multiple orders on one session ----
    def place(session, number, lines, key):
        order = Order(restaurant_id=cafe.id, session_id=session.id, order_number=number,
                      order_date=date.today(), verification_method="gps", idempotency_key=key)
        for item, qty in lines:
            order.items.append(OrderItem(
                menu_item_id=item.id, item_name_snapshot=item.name,
                unit_price_paisa=item.price_paisa, quantity=qty,
                line_total_paisa=item.price_paisa * qty))
        db.session.add(order)
        db.session.commit()
        return order

    o1 = place(s5b, 1, [(coffee, 2)], "key-1")   # Cold Coffee x2 = 400
    o2 = place(s5b, 2, [(momo, 2)], "key-2")     # Chicken Momo x2 = 300
    o3 = place(s5b, 3, [(pizza, 1)], "key-3")    # Pizza x1 = 550

    total = (db.session.query(func.sum(OrderItem.line_total_paisa))
             .join(Order, OrderItem.order_id == Order.id)
             .filter(Order.session_id == s5b.id).scalar())
    print("3. Multiple orders, one session")
    print(f"   Table 05 has {len(s5b.orders)} orders on one session, running total {format_money(total)}")

    coffee.price_paisa = 25000   # the admin raises the price tomorrow
    db.session.commit()
    print(f"   Menu price is now {format_money(coffee.price_paisa)}, "
          f"but the first order still shows {format_money(o1.items[0].unit_price_paisa)}")

    # ---- Order rules ----
    print("4. Order rules")
    refused("duplicate idempotency key",
            Order(restaurant_id=cafe.id, session_id=s5b.id, order_number=4,
                  order_date=date.today(), idempotency_key="key-1"))
    refused("quantity 0",
            OrderItem(order_id=o1.id, menu_item_id=coffee.id, item_name_snapshot="x",
                      unit_price_paisa=100, quantity=0, line_total_paisa=0))
    refused("wrong line total",
            OrderItem(order_id=o1.id, menu_item_id=coffee.id, item_name_snapshot="x",
                      unit_price_paisa=100, quantity=2, line_total_paisa=999))
    refused("invalid order status",
            Order(restaurant_id=cafe.id, session_id=s5b.id, order_number=5,
                  order_date=date.today(), status="banana", idempotency_key="key-x"))

    # ---- Bill request and bill ----
    print("5. Bill request and bill")
    db.session.add(BillRequest(restaurant_id=cafe.id, session_id=s5b.id, request_code="BR-0001",
                               customer_name="Hari Gurung", customer_phone="9841234567"))
    db.session.commit()
    refused("second bill request for same session",
            BillRequest(restaurant_id=cafe.id, session_id=s5b.id, request_code="BR-0002",
                        customer_name="Hari Gurung", customer_phone="9841234567"))

    bill = Bill(restaurant_id=cafe.id, session_id=s5b.id, bill_number="B-0001",
                subtotal_paisa=125000, discount_paisa=0, tax_paisa=16250,
                service_charge_paisa=0, grand_total_paisa=141250,
                tax_bp_applied=1300, status="finalized")
    db.session.add(bill)
    db.session.commit()

    refused("second bill for same session",
            Bill(restaurant_id=cafe.id, session_id=s5b.id, bill_number="B-0002",
                 subtotal_paisa=100, tax_paisa=0, grand_total_paisa=100))
    refused("bill with inconsistent grand total",
            Bill(restaurant_id=cafe.id, session_id=s6.id, bill_number="B-0003",
                 subtotal_paisa=100000, tax_paisa=13000, grand_total_paisa=999999))
    print(f"   Bill B-0001: {format_money(125000)} + 13% VAT = {format_money(bill.grand_total_paisa)}")

    # ---- Payments ----
    print("6. Payments")
    refused("unknown payment method",
            Payment(restaurant_id=cafe.id, bill_id=bill.id, method="bitcoin",
                    amount_paisa=100, confirmed_by_user_id=cashier.id))
    refused("zero payment",
            Payment(restaurant_id=cafe.id, bill_id=bill.id, method="cash",
                    amount_paisa=0, confirmed_by_user_id=cashier.id))
    db.session.add(Payment(restaurant_id=cafe.id, bill_id=bill.id, method="esewa",
                           amount_paisa=141250, reference_note="Txn 12345",
                           confirmed_by_user_id=cashier.id))
    db.session.commit()
    print(f"   Payment recorded: {format_money(bill.payments[0].amount_paisa)} via {bill.payments[0].method}")