"""Tests for admin tables, QR codes and the table landing page."""
import io
from datetime import date, datetime

import pytest
import qrcode
from PIL import Image
from sqlalchemy import func

from app.extensions import db
from app.models import (
    AccessLog, AuditLog, Category, MenuItem, Order, OrderItem, Restaurant,
    RestaurantTable, TableSession,
)
from app.utils.timefmt import to_nepal_time


def cafe():
    return db.session.scalar(db.select(Restaurant))


def make_table(number="05", restaurant=None, active=True):
    restaurant = restaurant or cafe()
    table = RestaurantTable(restaurant_id=restaurant.id, table_number=number, is_active=active)
    db.session.add(table)
    db.session.commit()
    return table


def other_restaurant():
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.commit()
    return other


def open_session(table, status="active"):
    session = TableSession(restaurant_id=table.restaurant_id, table_id=table.id,
                           access_verified=True, verification_method="wifi",
                           session_status=status)
    db.session.add(session)
    db.session.commit()
    return session


def add_table(client, number="05"):
    return client.post("/admin/tables/", data={"table_number": number})


def table_numbers():
    db.session.expire_all()
    return list(db.session.scalars(
        db.select(RestaurantTable.table_number)
        .where(RestaurantTable.restaurant_id == cafe().id)
        .order_by(RestaurantTable.table_number)))


def table_count():
    return db.session.scalar(db.select(func.count()).select_from(RestaurantTable))


def test_admin_can_add_table(client, login):
    login("admin")
    response = add_table(client, "05")
    assert response.status_code == 302
    assert table_numbers() == ["05"]


def test_table_number_is_cleaned(client, login):
    login("admin")
    add_table(client, "  Garden   3 ")
    assert table_numbers() == ["Garden 3"]


@pytest.mark.parametrize("number", ["", "   ", "A/B", "<b>x</b>", "x" * 21, "-1", "05;DROP"])
def test_invalid_table_numbers_refused(client, login, number):
    login("admin")
    response = add_table(client, number)
    assert response.status_code == 200
    assert table_count() == 0


def test_duplicate_number_refused_ignoring_case(client, login):
    login("admin")
    add_table(client, "A1")
    response = add_table(client, "a1")
    assert response.status_code == 200
    assert b"already exists" in response.data
    assert table_count() == 1


def test_same_number_allowed_in_other_restaurant(client, login):
    make_table("05", restaurant=other_restaurant())
    login("admin")
    assert add_table(client, "05").status_code == 302
    assert table_count() == 2


@pytest.mark.parametrize("role", ["cashier", "kitchen"])
def test_only_admin_can_manage_tables(client, login, role):
    table = make_table()
    table_id = table.id
    login(role)
    assert client.get("/admin/tables/").status_code == 403
    assert add_table(client, "06").status_code == 403
    assert client.get(f"/admin/tables/{table_id}/qr.png").status_code == 403
    assert client.get("/admin/tables/print").status_code == 403
    assert table_count() == 1


def test_logged_out_visitor_is_sent_to_login(client):
    response = client.get("/admin/tables/")
    assert response.status_code == 302
    assert "/staff/login" in response.headers["Location"]


def test_rename_table(client, login):
    table = make_table("05")
    table_id = table.id
    login("admin")
    client.post(f"/admin/tables/{table_id}/edit", data={"table_number": "A1"})
    assert table_numbers() == ["A1"]


def test_rename_to_same_number_is_fine(client, login):
    table = make_table("05")
    table_id = table.id
    login("admin")
    response = client.post(f"/admin/tables/{table_id}/edit", data={"table_number": "05"})
    assert response.status_code == 302
    assert table_numbers() == ["05"]


def test_rename_to_existing_number_refused(client, login):
    make_table("01")
    second = make_table("02")
    second_id = second.id
    login("admin")
    response = client.post(f"/admin/tables/{second_id}/edit", data={"table_number": "01"})
    assert b"already exists" in response.data
    assert table_numbers() == ["01", "02"]


def test_new_tables_get_unique_random_tokens(client, login):
    login("admin")
    add_table(client, "01")
    add_table(client, "02")
    db.session.expire_all()
    tokens = [t.qr_token for t in db.session.scalars(db.select(RestaurantTable))]
    assert len(tokens) == 2
    assert len(set(tokens)) == 2
    assert all(len(token) >= 20 for token in tokens)


def test_qr_image_is_a_square_png(client, login):
    table = make_table()
    table_id = table.id
    login("admin")
    response = client.get(f"/admin/tables/{table_id}/qr.png")
    assert response.status_code == 200
    assert response.mimetype == "image/png"
    assert response.data.startswith(b"\x89PNG")
    width, height = Image.open(io.BytesIO(response.data)).size
    assert width == height and width >= 200


def test_qr_download_sets_attachment_header(client, login):
    table = make_table("05")
    table_id = table.id
    login("admin")
    inline = client.get(f"/admin/tables/{table_id}/qr.png")
    assert "attachment" not in inline.headers.get("Content-Disposition", "")
    download = client.get(f"/admin/tables/{table_id}/qr.png?download=1")
    disposition = download.headers["Content-Disposition"]
    assert "attachment" in disposition
    assert "table-05-qr.png" in disposition


def test_qr_encodes_the_table_link(client, login, monkeypatch):
    table = make_table("05")
    table_id, token = table.id, table.qr_token
    seen = []
    original = qrcode.QRCode.add_data

    def spy(self, data, *args, **kwargs):
        seen.append(data)
        return original(self, data, *args, **kwargs)

    monkeypatch.setattr(qrcode.QRCode, "add_data", spy)
    login("admin")
    assert client.get(f"/admin/tables/{table_id}/qr.png").status_code == 200
    assert seen == [f"https://menu.example.com/t/{token}"]


def test_regenerate_makes_old_qr_stop_working(client, login):
    table = make_table("05")
    table_id, old_token = table.id, table.qr_token
    login("admin")
    assert client.get(f"/t/{old_token}").status_code == 200
    response = client.post(f"/admin/tables/{table_id}/regenerate")
    assert response.status_code == 302
    db.session.expire_all()
    fresh = db.session.get(RestaurantTable, table_id)
    assert fresh.qr_token != old_token
    assert fresh.qr_regenerated_at is not None
    assert client.get(f"/t/{old_token}").status_code == 404
    assert client.get(f"/t/{fresh.qr_token}").status_code == 200


def test_landing_page_needs_no_login(client):
    table = make_table("05")
    response = client.get(f"/t/{table.qr_token}")
    assert response.status_code == 200
    assert b"Table 05" in response.data
    assert b"Test Cafe" in response.data


def test_landing_unknown_token_is_404(client):
    assert client.get("/t/not-a-real-token").status_code == 404


def test_landing_inactive_table_is_unavailable(client):
    table = make_table("05", active=False)
    response = client.get(f"/t/{table.qr_token}")
    assert response.status_code == 200
    assert b"not available" in response.data


@pytest.mark.parametrize("status,allowed", [
    ("active", False),
    ("bill_requested", False),
    ("payment_pending", False),
    ("closed", True),
])
def test_deactivate_rules(client, login, status, allowed):
    table = make_table("05")
    table_id = table.id
    open_session(table, status)
    login("admin")
    client.post(f"/admin/tables/{table_id}/toggle")
    db.session.expire_all()
    assert db.session.get(RestaurantTable, table_id).is_active is (not allowed)


def test_reactivate_table(client, login):
    table = make_table("05", active=False)
    table_id = table.id
    login("admin")
    client.post(f"/admin/tables/{table_id}/toggle")
    db.session.expire_all()
    assert db.session.get(RestaurantTable, table_id).is_active is True


def test_delete_empty_table(client, login):
    table = make_table("05")
    table_id = table.id
    login("admin")
    client.post(f"/admin/tables/{table_id}/delete")
    assert table_count() == 0


def test_cannot_delete_table_with_sessions(client, login):
    table = make_table("05")
    table_id = table.id
    open_session(table, "closed")
    login("admin")
    client.post(f"/admin/tables/{table_id}/delete")
    assert table_count() == 1


def test_cannot_delete_table_with_access_log(client, login):
    table = make_table("05")
    table_id, restaurant_id = table.id, table.restaurant_id
    db.session.add(AccessLog(restaurant_id=restaurant_id, table_id=table_id, result="blocked"))
    db.session.commit()
    login("admin")
    client.post(f"/admin/tables/{table_id}/delete")
    assert table_count() == 1


def test_cannot_touch_other_restaurants_table(client, login):
    secret = make_table("99", restaurant=other_restaurant())
    secret_id = secret.id
    login("admin")
    assert client.get(f"/admin/tables/{secret_id}").status_code == 404
    assert client.get(f"/admin/tables/{secret_id}/qr.png").status_code == 404
    assert client.get(f"/admin/tables/{secret_id}/edit").status_code == 404
    assert client.get(f"/admin/tables/print?table={secret_id}").status_code == 404
    assert client.post(f"/admin/tables/{secret_id}/toggle").status_code == 404
    assert client.post(f"/admin/tables/{secret_id}/regenerate").status_code == 404
    assert client.post(f"/admin/tables/{secret_id}/delete").status_code == 404
    db.session.expire_all()
    assert db.session.get(RestaurantTable, secret_id).is_active is True


def test_detail_shows_session_history_excluding_cancelled(client, login):
    table = make_table("05")
    table_id, restaurant_id = table.id, table.restaurant_id
    category = Category(restaurant_id=restaurant_id, name="Menu")
    db.session.add(category)
    db.session.commit()
    item = MenuItem(restaurant_id=restaurant_id, category_id=category.id,
                    name="Cold Coffee", price_paisa=20000)
    db.session.add(item)
    db.session.commit()
    session = open_session(table, "closed")

    for number, qty, status in [(1, 2, "served"), (2, 1, "cancelled")]:
        order = Order(restaurant_id=restaurant_id, session_id=session.id,
                      order_date=date.today(), order_number=number, status=status)
        order.items.append(OrderItem(
            menu_item_id=item.id, item_name_snapshot="Cold Coffee",
            unit_price_paisa=20000, quantity=qty, line_total_paisa=20000 * qty))
        db.session.add(order)
    db.session.commit()

    login("admin")
    response = client.get(f"/admin/tables/{table_id}")
    assert response.status_code == 200
    assert b"NPR 400" in response.data       # 2 x 200, served
    assert b"NPR 600" not in response.data   # the cancelled order is not counted


def test_list_shows_table_status(client, login):
    make_table("01")
    busy = make_table("02")
    open_session(busy, "bill_requested")
    login("admin")
    page = client.get("/admin/tables/")
    assert b"Available" in page.data
    assert b"Bill requested" in page.data


def test_print_sheet_lists_only_active_tables(client, login):
    make_table("01")
    make_table("02", active=False)
    login("admin")
    page = client.get("/admin/tables/print")
    assert page.status_code == 200
    assert b"Table 01" in page.data
    assert b"Table 02" not in page.data


def test_print_single_table_even_if_inactive(client, login):
    table = make_table("02", active=False)
    table_id = table.id
    login("admin")
    page = client.get(f"/admin/tables/print?table={table_id}")
    assert b"Table 02" in page.data


def test_actions_are_audit_logged(client, login):
    login("admin")
    add_table(client, "05")
    db.session.expire_all()
    table_id = db.session.scalar(db.select(RestaurantTable.id))
    client.post(f"/admin/tables/{table_id}/edit", data={"table_number": "06"})
    client.post(f"/admin/tables/{table_id}/regenerate")
    client.post(f"/admin/tables/{table_id}/toggle")   # deactivate
    client.post(f"/admin/tables/{table_id}/toggle")   # activate again
    client.post(f"/admin/tables/{table_id}/delete")
    actions = set(db.session.scalars(db.select(AuditLog.action)))
    assert {"table_create", "table_rename", "table_qr_regenerate",
            "table_deactivate", "table_activate", "table_delete"} <= actions


def test_nepal_time_conversion():
    assert to_nepal_time(datetime(2026, 12, 3, 0, 0)) == "03 Dec 2026, 05:45 AM"
    assert to_nepal_time(None) == "-"