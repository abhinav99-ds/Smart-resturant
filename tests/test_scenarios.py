"""End-to-end journeys and real concurrency (your scenarios 10 and 19)."""
import io
import threading
import uuid
from types import SimpleNamespace

from openpyxl import load_workbook

from app import create_app
from app.extensions import db, limiter
from app.models import (
    Bill, Category, MenuItem, Order, Restaurant, RestaurantSettings,
    RestaurantTable, TableSession,
)
from app.utils.timefmt import nepal_today

CAFE_IP, OTHER_IP = "203.0.113.10", "198.51.100.7"


def seed(registered_ip=CAFE_IP):
    """Fill the current database with a cafe, a table and three menu items."""
    settings = db.session.scalar(db.select(RestaurantSettings))
    settings.registered_ips = [registered_ip]
    cafe = db.session.scalar(db.select(Restaurant))
    table = RestaurantTable(restaurant_id=cafe.id, table_number="05")
    category = Category(restaurant_id=cafe.id, name="Menu")
    db.session.add_all([table, category])
    db.session.flush()
    items = [MenuItem(restaurant_id=cafe.id, category_id=category.id, name=name, price_paisa=price)
             for name, price in (("Cold Coffee", 20000), ("Chicken Momo", 15000), ("Pizza", 55000))]
    db.session.add_all(items)
    db.session.commit()
    return SimpleNamespace(token=table.qr_token, coffee=items[0].id,
                           momo=items[1].id, pizza=items[2].id)


def verified_phone(app, token):
    phone = app.test_client()
    assert phone.post(f"/t/{token}/access", environ_base={"REMOTE_ADDR": CAFE_IP}).get_json()["ok"]
    return phone


def order(phone, token, item_id, qty=1, key=None):
    return phone.post(
        f"/t/{token}/orders",
        json={"items": [{"id": item_id, "qty": qty}], "idempotency_key": key or uuid.uuid4().hex},
        environ_base={"REMOTE_ADDR": OTHER_IP})


def count(model):
    db.session.expire_all()
    return db.session.scalar(db.select(db.func.count()).select_from(model))


def test_the_whole_visit_from_scan_to_the_next_customer(app, client, login, tmp_path):
    app.config["EXPORT_FOLDER"] = str(tmp_path)
    shop = seed()
    guest = verified_phone(app, shop.token)

    assert guest.get(f"/t/{shop.token}", environ_base={"REMOTE_ADDR": OTHER_IP}).status_code == 200
    for item_id, qty in ((shop.coffee, 2), (shop.momo, 2), (shop.pizza, 1)):
        assert order(guest, shop.token, item_id, qty).status_code == 201
    assert count(TableSession) == 1 and count(Order) == 3

    login("cashier")
    for order_id in list(db.session.scalars(db.select(Order.id).order_by(Order.id))):
        for step in ("accepted", "preparing", "ready", "served"):
            assert client.post(f"/counter/orders/{order_id}/status",
                               json={"status": step}).status_code == 200

    asked = guest.post(f"/t/{shop.token}/bill-request",
                       json={"name": "Hari Gurung", "phone": "98-41234567"},
                       environ_base={"REMOTE_ADDR": OTHER_IP})
    assert asked.status_code == 201
    sid = db.session.scalar(db.select(TableSession.id))

    client.post(f"/counter/sessions/{sid}/finalize",
                data={"discount_kind": "none", "discount_value": "", "discount_reason": ""})
    client.post(f"/counter/sessions/{sid}/payments",
                data={"method": "cash", "amount": "1412.50", "reference": ""})
    client.post(f"/counter/sessions/{sid}/close")

    db.session.expire_all()
    bill = db.session.scalar(db.select(Bill))
    assert (bill.status, bill.grand_total_paisa) == ("paid", 141250)
    assert db.session.get(TableSession, sid).session_status == "closed"

    final = guest.get(f"/t/{shop.token}/bill", environ_base={"REMOTE_ADDR": OTHER_IP}).get_json()
    assert final["final_bill"]["status"] == "paid"
    receipt = guest.get(f"/t/{shop.token}/receipt", environ_base={"REMOTE_ADDR": OTHER_IP})
    assert receipt.status_code == 200 and b"PAID" in receipt.data

    export = client.post("/counter/reports/export",
                         data={"report_type": "daily", "date": nepal_today().isoformat()})
    rows = list(load_workbook(io.BytesIO(export.data))["Consolidated Sales"].iter_rows(values_only=True))
    assert rows[1][0] == bill.bill_number and rows[1][12] == 1412.5

    next_guest = verified_phone(app, shop.token)
    assert order(next_guest, shop.token, shop.coffee).status_code == 201
    assert count(TableSession) == 2
    fresh = next_guest.get(f"/t/{shop.token}/bill", environ_base={"REMOTE_ADDR": OTHER_IP}).get_json()
    assert len(fresh["orders"]) == 1 and fresh["final_bill"] is None


def test_refreshing_keeps_the_phone_the_bill_and_a_retry_safe(app):
    app.config["REQUIRE_LOCATION_CHECK"] = False
    shop = seed()
    phone = app.test_client()
    url = f"/t/{shop.token}"
    assert phone.get(url, environ_base={"REMOTE_ADDR": OTHER_IP}).status_code == 200
    first_cookie = phone.get_cookie("order_grant").value

    key = uuid.uuid4().hex
    assert order(phone, shop.token, shop.coffee, key=key).status_code == 201
    for _ in range(3):
        assert phone.get(url, environ_base={"REMOTE_ADDR": OTHER_IP}).status_code == 200
    assert phone.get_cookie("order_grant").value == first_cookie

    bill = phone.get(f"{url}/bill", environ_base={"REMOTE_ADDR": OTHER_IP}).get_json()
    assert bill["empty"] is False and len(bill["orders"]) == 1
    again = order(phone, shop.token, shop.coffee, key=key)
    assert again.status_code == 200 and again.get_json()["replayed"] is True
    assert count(Order) == 1


def test_phones_ordering_at_the_very_same_moment(tmp_path, monkeypatch):
    """Real threads against a real database file. Invariants must hold even under contention."""
    import config
    monkeypatch.setattr(config.TestingConfig, "SQLALCHEMY_DATABASE_URI",
                        f"sqlite:///{(tmp_path / 'race.db').as_posix()}")
    app = create_app("testing")
    limiter.reset()

    with app.app_context():
        db.create_all()
        cafe = Restaurant(name="Race Cafe", slug="race-cafe")
        cafe.settings = RestaurantSettings(registered_ips=[CAFE_IP])
        db.session.add(cafe)
        db.session.commit()
        shop = seed()

    phones = [verified_phone(app, shop.token) for _ in range(5)]
    barrier = threading.Barrier(len(phones))
    outcomes = []

    def worker(phone):
        try:
            barrier.wait(timeout=10)
            outcomes.append(order(phone, shop.token, shop.coffee).status_code)
        except Exception as error:               # a crash is a test failure, not a hang
            outcomes.append(f"error: {error!r}")

    threads = [threading.Thread(target=worker, args=(p,)) for p in phones]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    with app.app_context():
        numbers = list(db.session.scalars(db.select(Order.order_number)))
        sessions = db.session.scalar(db.select(db.func.count()).select_from(TableSession))
        db.session.remove()
        db.engine.dispose()

    created = outcomes.count(201)
    assert all(o in (201, 503) for o in outcomes), outcomes     # never a crash or a wrong answer
    assert created >= 1
    assert sessions == 1                                        # the database rule held
    assert len(numbers) == created and len(set(numbers)) == created   # no lost or duplicate order