"""Tests for recipes, automatic stock reduction when an order is served, and the usage report."""
import itertools
from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    AuditLog, Category, MenuItem, Order, OrderItem, OrderStatusHistory, RecipeLine,
    Restaurant, RestaurantTable, StockItem, StockMovement, TableSession, utcnow,
)
from app.services import history_service, stock_usage_service
from app.services.history_service import NEPAL_OFFSET
from app.utils.timefmt import nepal_today

_n = itertools.count(1)


# ------------------------------------------------------------------ helpers
def cafe_id():
    return db.session.scalar(db.select(Restaurant)).id


def other_cafe():
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.commit()
    return other.id


def make_menu(name="Chicken Momo", rid=None, deleted=False):
    rid = rid or cafe_id()
    category = db.session.scalar(db.select(Category).where(Category.restaurant_id == rid))
    if category is None:
        category = Category(restaurant_id=rid, name="Menu")
        db.session.add(category)
        db.session.flush()
    item = MenuItem(restaurant_id=rid, category_id=category.id, name=name,
                    price_paisa=15000, is_deleted=deleted)
    db.session.add(item)
    db.session.commit()
    return item.id


def make_stock(name="Chicken", kind="weight", qty=10000, low=0, active=True, rid=None):
    item = StockItem(restaurant_id=rid or cafe_id(), name=name, kind=kind,
                     quantity=qty, low_level=low, is_active=active)
    db.session.add(item)
    db.session.commit()
    return item.id


def make_line(menu_id, stock_id, amount, rid=None):
    line = RecipeLine(restaurant_id=rid or cafe_id(), menu_item_id=menu_id,
                      stock_item_id=stock_id, amount=amount)
    db.session.add(line)
    db.session.commit()
    return line.id


def make_order(lines, status="ready", rid=None):
    rid = rid or cafe_id()
    table = RestaurantTable(restaurant_id=rid, table_number=f"T{next(_n)}")
    db.session.add(table)
    db.session.flush()
    session = TableSession(restaurant_id=rid, table_id=table.id, access_verified=True)
    db.session.add(session)
    db.session.flush()
    number = next(_n)
    order = Order(restaurant_id=rid, session_id=session.id, order_date=date.today(),
                  order_number=number, status=status)
    for menu_id, qty in lines:
        order.items.append(OrderItem(menu_item_id=menu_id, item_name_snapshot="X",
                                     unit_price_paisa=100, quantity=qty,
                                     line_total_paisa=100 * qty))
    db.session.add(order)
    db.session.commit()
    return order.id, number


def set_status(client, order_id, status):
    return client.post(f"/counter/orders/{order_id}/status", json={"status": status})


def serve(client, order_id):
    return set_status(client, order_id, "served")


def quantity(name):
    db.session.expire_all()
    return db.session.scalar(db.select(StockItem.quantity).where(StockItem.name == name))


def movements(kind="recipe"):
    db.session.expire_all()
    return db.session.scalars(
        db.select(StockMovement).where(StockMovement.kind == kind).order_by(StockMovement.id)).all()


def lines():
    db.session.expire_all()
    return db.session.scalars(db.select(RecipeLine).order_by(RecipeLine.id)).all()


def add_line(client, menu_id, stock_id, amount="120", unit="g"):
    return client.post(f"/stock/recipes/{menu_id}/lines",
                       data={"stock_item_id": stock_id, "amount": amount, "unit": unit})


def audit(action):
    db.session.expire_all()
    return db.session.scalar(db.select(AuditLog).where(AuditLog.action == action))


# ----------------------------------------------------------- automatic reduction
def test_serving_reduces_stock_by_recipe_times_portions(client, login):
    chicken, momo = make_stock("Chicken", qty=10000), make_menu()
    make_line(momo, chicken, 120)
    order_id, number = make_order([(momo, 3)])
    login("cashier")
    assert serve(client, order_id).status_code == 200
    assert quantity("Chicken") == 10000 - 360
    row = movements()[0]
    assert (row.kind, row.delta, row.balance_after, row.order_id) == ("recipe", -360, 9640, order_id)
    assert row.note == f"Order #{number}" and row.user_id is not None
    assert audit("stock_shortfall") is None


def test_nothing_is_reduced_before_served(client, login):
    chicken, momo = make_stock("Chicken"), make_menu()
    make_line(momo, chicken, 100)
    order_id, _ = make_order([(momo, 1)], status="received")
    login("cashier")
    for step in ("accepted", "preparing", "ready"):
        assert set_status(client, order_id, step).status_code == 200
        assert quantity("Chicken") == 10000
    assert serve(client, order_id).status_code == 200
    assert quantity("Chicken") == 9900


def test_several_items_using_the_same_stock_make_one_movement(client, login):
    chicken, momo, burger = make_stock("Chicken"), make_menu("Momo"), make_menu("Burger")
    make_line(momo, chicken, 120)
    make_line(burger, chicken, 200)
    order_id, _ = make_order([(momo, 2), (burger, 1)])
    login("cashier")
    assert serve(client, order_id).status_code == 200
    assert quantity("Chicken") == 10000 - 440
    assert len(movements()) == 1 and movements()[0].delta == -440


def test_every_ingredient_in_the_recipe_is_reduced(client, login):
    chicken, wrapper, momo = make_stock("Chicken"), make_stock("Wrapper", "count", 100), make_menu()
    make_line(momo, chicken, 120)
    make_line(momo, wrapper, 1)
    order_id, _ = make_order([(momo, 4)])
    login("cashier")
    serve(client, order_id)
    assert (quantity("Chicken"), quantity("Wrapper")) == (9520, 96)
    assert len(movements()) == 2


def test_items_without_a_recipe_change_nothing(client, login):
    make_stock("Chicken")
    momo = make_menu()
    order_id, _ = make_order([(momo, 2)])
    login("cashier")
    assert serve(client, order_id).status_code == 200
    assert quantity("Chicken") == 10000 and movements() == []


def test_cancelled_orders_use_no_stock(client, login):
    chicken, momo = make_stock("Chicken"), make_menu()
    make_line(momo, chicken, 100)
    order_id, _ = make_order([(momo, 1)], status="received")
    login("cashier")
    assert set_status(client, order_id, "cancelled").status_code == 200
    assert quantity("Chicken") == 10000 and movements() == []


def test_not_enough_stock_still_serves_and_records_the_shortage(client, login):
    chicken, momo = make_stock("Chicken", qty=100), make_menu()
    make_line(momo, chicken, 300)
    order_id, number = make_order([(momo, 1)])
    login("cashier")
    assert serve(client, order_id).status_code == 200
    assert quantity("Chicken") == 0
    row = movements()[0]
    assert (row.delta, row.balance_after) == (-100, 0)
    assert row.note == f"Order #{number} (short by 200 g)"
    entry = audit("stock_shortfall")
    assert entry.details["items"] == [{"name": "Chicken", "short": "200 g"}]
    db.session.expire_all()
    assert db.session.get(Order, order_id).status == "served"


def test_empty_stock_serves_and_leaves_only_an_audit_entry(client, login):
    chicken, momo = make_stock("Chicken", qty=0), make_menu()
    make_line(momo, chicken, 500)
    order_id, _ = make_order([(momo, 1)])
    login("cashier")
    assert serve(client, order_id).status_code == 200
    assert quantity("Chicken") == 0 and movements() == []
    assert audit("stock_shortfall").details["items"] == [{"name": "Chicken", "short": "500 g"}]


def test_disabled_stock_items_are_not_reduced(client, login):
    chicken, momo = make_stock("Chicken", active=False), make_menu()
    make_line(momo, chicken, 100)
    order_id, _ = make_order([(momo, 1)])
    login("cashier")
    assert serve(client, order_id).status_code == 200
    assert quantity("Chicken") == 10000 and movements() == []


def test_serving_twice_reduces_only_once(client, login):
    chicken, momo = make_stock("Chicken"), make_menu()
    make_line(momo, chicken, 100)
    order_id, _ = make_order([(momo, 1)])
    login("cashier")
    assert serve(client, order_id).status_code == 200
    again = serve(client, order_id)
    assert again.status_code == 409
    assert quantity("Chicken") == 9900 and len(movements()) == 1


def test_a_stock_conflict_undoes_the_status_change(client, login, monkeypatch):
    chicken, momo = make_stock("Chicken"), make_menu()
    make_line(momo, chicken, 100)
    order_id, _ = make_order([(momo, 1)])

    def boom(order, user):
        raise stock_usage_service.StockConflict()

    monkeypatch.setattr(stock_usage_service, "consume_for_order", boom)
    login("cashier")
    response = serve(client, order_id)
    assert response.status_code == 409 and response.get_json()["code"] == "changed"
    db.session.expire_all()
    assert db.session.get(Order, order_id).status == "ready"
    assert db.session.scalars(db.select(OrderStatusHistory)).all() == []
    assert quantity("Chicken") == 10000


def test_the_database_refuses_a_second_reduction_for_the_same_order(app):
    chicken = make_stock("Chicken")
    order_id, _ = make_order([])
    for _ in range(2):
        db.session.add(StockMovement(restaurant_id=cafe_id(), stock_item_id=chicken,
                                     kind="recipe", delta=-1, balance_after=9,
                                     order_id=order_id))
    with pytest.raises(IntegrityError):
        db.session.commit()


def test_other_restaurants_recipes_and_stock_are_untouched(client, login):
    other = other_cafe()
    foreign_stock = make_stock("Secret", qty=5000, rid=other)
    foreign_menu = make_menu("Their Momo", rid=other)
    make_line(foreign_menu, foreign_stock, 100, rid=other)
    momo = make_menu()
    order_id, _ = make_order([(momo, 2)])
    login("cashier")
    serve(client, order_id)
    assert quantity("Secret") == 5000


# ------------------------------------------------------------- recipe pages
def test_who_may_view_and_edit_recipes(client, login):
    momo, chicken = make_menu(), make_stock("Chicken")
    assert client.get("/stock/recipes").status_code == 302
    for role in ("admin", "cashier", "kitchen"):
        login(role)
        assert client.get("/stock/recipes").status_code == 200
        assert client.get(f"/stock/recipes/{momo}").status_code == 200
        client.post("/staff/logout")
    for role in ("cashier", "kitchen"):
        login(role)
        assert add_line(client, momo, chicken).status_code == 403
        client.post("/staff/logout")
    assert lines() == []


def test_the_add_form_is_for_admins_only(client, login):
    momo = make_menu()
    make_stock("Chicken")
    login("kitchen")
    assert b"Add an ingredient" not in client.get(f"/stock/recipes/{momo}").data
    client.post("/staff/logout")
    login("admin")
    assert b"Add an ingredient" in client.get(f"/stock/recipes/{momo}").data


def test_admin_adds_and_replaces_an_ingredient(client, login):
    momo, chicken = make_menu(), make_stock("Chicken")
    login("admin")
    assert add_line(client, momo, chicken, "120", "g").status_code == 302
    assert [(l.amount, l.stock_item_id) for l in lines()] == [(120, chicken)]
    add_line(client, momo, chicken, "0.15", "kg")
    assert [l.amount for l in lines()] == [150]
    assert audit("recipe_line_add") is not None and audit("recipe_line_update") is not None
    assert b"150 g" in client.get(f"/stock/recipes/{momo}").data


@pytest.mark.parametrize("amount,unit", [
    ("", "g"), ("abc", "g"), ("0", "g"), ("-5", "g"), ("1e3", "g"), ("0.5", "g"),
    ("100", "l"), ("100", "ml"), ("100", "pcs"), ("100", ""), ("100", "lbs"),
])
def test_bad_recipe_amounts_and_units_are_refused(client, login, amount, unit):
    momo, chicken = make_menu(), make_stock("Chicken")
    login("admin")
    assert add_line(client, momo, chicken, amount, unit).status_code == 302
    assert lines() == []


def test_unit_mismatch_explains_itself(client, login):
    momo, chicken = make_menu(), make_stock("Chicken")
    login("admin")
    add_line(client, momo, chicken, "100", "l")
    assert b"matching unit" in client.get(f"/stock/recipes/{momo}").data


def test_pieces_ingredients_take_whole_numbers(client, login):
    momo, wrapper = make_menu(), make_stock("Wrapper", "count", 50)
    login("admin")
    add_line(client, momo, wrapper, "1", "pcs")
    add_line(client, momo, wrapper, "1.5", "pcs")
    assert [l.amount for l in lines()] == [1]


def test_unusable_stock_items_are_refused(client, login):
    momo = make_menu()
    disabled = make_stock("Old", active=False)
    foreign = make_stock("Secret", rid=other_cafe())
    login("admin")
    for stock_id in (disabled, foreign, 99999):
        add_line(client, momo, stock_id)
    client.post(f"/stock/recipes/{momo}/lines", data={"amount": "1", "unit": "g"})
    assert lines() == []


def test_unknown_foreign_and_deleted_menu_items_are_404(client, login):
    chicken = make_stock("Chicken")
    foreign_menu = make_menu("Theirs", rid=other_cafe())
    deleted = make_menu("Gone", deleted=True)
    login("admin")
    for menu_id in (foreign_menu, deleted, 99999):
        assert client.get(f"/stock/recipes/{menu_id}").status_code == 404
        assert add_line(client, menu_id, chicken).status_code == 404
    assert lines() == []


def test_a_recipe_can_have_at_most_twenty_ingredients(client, login):
    momo = make_menu()
    first = None
    for n in range(20):
        stock_id = make_stock(f"Item {n}")
        first = first or stock_id
        make_line(momo, stock_id, 10)
    extra = make_stock("One too many")
    login("admin")
    add_line(client, momo, extra)
    assert len(lines()) == 20
    add_line(client, momo, first, "20", "g")
    assert sorted(l.amount for l in lines())[-1] == 20 and len(lines()) == 20


def test_removing_an_ingredient(client, login):
    momo, chicken = make_menu(), make_stock("Chicken")
    line_id = make_line(momo, chicken, 100)
    login("admin")
    response = client.post(f"/stock/recipes/{momo}/lines/{line_id}/delete")
    assert response.status_code == 302 and lines() == []
    assert audit("recipe_line_remove").details["ingredient"] == "Chicken"


def test_removing_with_the_wrong_menu_item_or_cafe_does_nothing(client, login):
    momo, burger, chicken = make_menu("Momo"), make_menu("Burger"), make_stock("Chicken")
    line_id = make_line(momo, chicken, 100)
    other = other_cafe()
    foreign_menu = make_menu("Theirs", rid=other)
    foreign_line = make_line(foreign_menu, make_stock("Secret", rid=other), 5, rid=other)
    login("admin")
    client.post(f"/stock/recipes/{burger}/lines/{line_id}/delete")
    assert client.post(f"/stock/recipes/{momo}/lines/{foreign_line}/delete").status_code == 302
    client.post(f"/stock/recipes/{foreign_menu}/lines/{foreign_line}/delete")
    assert len(lines()) == 2


def test_recipe_list_shows_ingredient_counts_and_search(client, login):
    momo, burger, chicken = make_menu("Chicken Momo"), make_menu("Burger"), make_stock("Chicken")
    make_line(momo, chicken, 100)
    make_line(momo, make_stock("Wrapper", "count", 10), 1)
    login("kitchen")
    page = client.get("/stock/recipes").data.decode()
    assert "2 ingredients" in page and "No recipe" in page
    found = client.get("/stock/recipes?q=burger").data.decode()
    assert "Burger" in found and "Chicken Momo" not in found


def test_stock_page_links_to_recipes_and_usage(client, login):
    login("kitchen")
    page = client.get("/stock/").data.decode()
    assert 'href="/stock/recipes"' in page and 'href="/stock/usage"' in page


# ----------------------------------------------------------------- low stock
def test_low_stock_is_counted_on_the_boards_and_dashboard(client, login):
    make_stock("Milk", "volume", qty=500, low=1000)
    make_stock("Sugar", qty=9000, low=1000)
    login("cashier")
    assert client.get("/counter/api/board").get_json()["counts"]["low_stock"] == 1
    assert 'data-count="low_stock"' in client.get("/counter/").data.decode()
    assert b"low or out of stock" in client.get("/counter/kitchen").data
    client.post("/staff/logout")
    login("admin")
    page = client.get("/admin/").data.decode()
    assert "Low stock items" in page


def test_no_low_stock_means_no_banner(client, login):
    make_stock("Sugar", qty=9000, low=1000)
    login("kitchen")
    assert b"low or out of stock" not in client.get("/counter/kitchen").data


# --------------------------------------------------------------- usage report
def add_move(stock_id, kind, delta, balance, when=None, rid=None):
    db.session.add(StockMovement(restaurant_id=rid or cafe_id(), stock_item_id=stock_id,
                                 kind=kind, delta=delta, balance_after=balance,
                                 created_at=when or utcnow()))
    db.session.commit()


def noon(day):
    return datetime.combine(day, time(12)) - NEPAL_OFFSET


def test_usage_report_totals_by_kind():
    sid = make_stock("Chicken", qty=2940)
    add_move(sid, "received", 5000, 5000)
    add_move(sid, "used", -1000, 4000)
    add_move(sid, "used", -500, 3500)
    add_move(sid, "wasted", -500, 3000)
    add_move(sid, "recipe", -360, 2640)
    add_move(sid, "correction", -200, 2440)
    row = stock_usage_service.usage_report(cafe_id(), *history_service.default_range())[0]
    assert (row["received"], row["used"], row["wasted"], row["orders"],
            row["correction"], row["current"]) == ("5 kg", "1.5 kg", "500 g", "360 g", "-200 g", "2.94 kg")


def test_usage_report_shows_dashes_when_nothing_happened():
    make_stock("Chicken")
    row = stock_usage_service.usage_report(cafe_id(), *history_service.default_range())[0]
    assert (row["received"], row["used"], row["wasted"], row["orders"], row["correction"]) == ("-",) * 5


def test_usage_report_respects_dates_cafe_and_disabled_items():
    today = nepal_today()
    sid = make_stock("Chicken")
    add_move(sid, "used", -300, 9700, when=noon(today - timedelta(days=30)))
    assert stock_usage_service.usage_report(cafe_id(), *history_service.default_range())[0]["used"] == "-"
    wide = stock_usage_service.usage_report(cafe_id(), today - timedelta(days=40), today)
    assert wide[0]["used"] == "300 g"

    other = other_cafe()
    secret = make_stock("Secret", rid=other)
    add_move(secret, "used", -100, 1, rid=other)
    make_stock("Old", active=False)
    names = [r["name"] for r in stock_usage_service.usage_report(cafe_id(), *history_service.default_range())]
    assert names == ["Chicken"]


def test_usage_page_access_and_content(client, login):
    sid = make_stock("Chicken")
    add_move(sid, "received", 5000, 5000)
    assert client.get("/stock/usage").status_code == 302
    for role in ("admin", "cashier", "kitchen"):
        login(role)
        page = client.get("/stock/usage")
        assert page.status_code == 200 and b"Chicken" in page.data and b"5 kg" in page.data
        client.post("/staff/logout")


def test_usage_page_survives_bad_dates(client, login):
    make_stock("Chicken")
    login("cashier")
    page = client.get("/stock/usage?from=nope&to=2999-01-01")
    assert page.status_code == 200 and b"valid dates" in page.data