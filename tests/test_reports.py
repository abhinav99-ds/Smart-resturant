"""Tests for Excel reports: periods, workbook contents, safety, logging and retry."""
import io
import itertools
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from app.extensions import db
from app.models import (
    AuditLog, Bill, Category, ExcelExportLog, MenuItem, Order, OrderItem, Payment,
    Restaurant, RestaurantSettings, RestaurantTable, TableSession, User,
)
from app.services import bill_calc, report_service
from app.services.report_service import (
    NEPAL_OFFSET, ReportError, period_bounds, resolve_period,
)
from app.utils.timefmt import nepal_today

SALES, DETAILS, DAILY = "Consolidated Sales", "Individual Order Details", "Daily Sales Summary"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
E164 = "+9779841234567"
SALES_HEADERS = [
    "Bill_ID", "Session_ID", "Restaurant_Name", "Customer_Name", "Customer_Phone",
    "Table_Number", "Total_Orders", "Items_Summary", "Subtotal", "Discount", "Tax",
    "Service_Charge", "Grand_Total", "Payment_Method", "Payment_Status", "Bill_Date",
    "Bill_Time"]
DETAIL_HEADERS = [
    "Session_ID", "Bill_ID", "Order_ID", "Table_Number", "Customer_Name", "Customer_Phone",
    "Item_Name", "Quantity", "Unit_Price", "Item_Total", "Order_Time", "Order_Status"]
DAILY_HEADERS = [
    "Date", "Total finalized bills", "Total paid revenue", "Pending payment amount",
    "Total orders", "Total customers", "Best-selling food items", "Daily sales summary"]
STANDARD = [("Cold Coffee", 20000, 2), ("Chicken Momo", 15000, 2), ("Pizza", 55000, 1)]

_orders = itertools.count(1)
_bills = itertools.count(1)


@pytest.fixture(autouse=True)
def export_dir(app, tmp_path):
    """Exports go to a temporary folder, never into the real project."""
    app.config["EXPORT_FOLDER"] = str(tmp_path)
    return tmp_path


# ------------------------------------------------------------------ helpers
def world():
    cafe = db.session.scalar(db.select(Restaurant))
    category = Category(restaurant_id=cafe.id, name="Menu")
    db.session.add(category)
    db.session.flush()
    item = MenuItem(restaurant_id=cafe.id, category_id=category.id, name="Any", price_paisa=100)
    db.session.add(item)
    db.session.commit()
    cashier = db.session.scalar(db.select(User).filter_by(username="cashier"))
    return SimpleNamespace(rid=cafe.id, item=item.id, cashier=cashier.id)


def local_dt(day, hour=12, minute=0):
    """A Nepal wall-clock time, as the naive UTC the database stores."""
    return datetime.combine(day, time(hour, minute)) - NEPAL_OFFSET


def make_bill(w, day, lines, *, table="05", hour=12, minute=0, status="paid", payments=None,
              discount=0, name="Hari Gurung", phone=E164, restaurant_id=None):
    rid = restaurant_id or w.rid
    n = next(_bills)
    tbl = db.session.scalar(db.select(RestaurantTable).where(
        RestaurantTable.restaurant_id == rid, RestaurantTable.table_number == table))
    if tbl is None:
        tbl = RestaurantTable(restaurant_id=rid, table_number=table)
        db.session.add(tbl)
        db.session.flush()
    moment = local_dt(day, hour, minute)
    ts = TableSession(restaurant_id=rid, table_id=tbl.id, access_verified=True,
                      verification_method="wifi", session_status="closed",
                      customer_name=name, customer_phone=phone, closed_at=moment)
    db.session.add(ts)
    db.session.flush()

    subtotal = 0
    for line in lines:
        item_name, price, qty = line[:3]
        order_status = line[3] if len(line) > 3 else "served"
        order = Order(restaurant_id=rid, session_id=ts.id, order_date=day,
                      order_number=next(_orders), status=order_status, placed_at=moment)
        order.items.append(OrderItem(
            menu_item_id=w.item, item_name_snapshot=item_name, unit_price_paisa=price,
            quantity=qty, line_total_paisa=price * qty))
        db.session.add(order)
        if order_status != "cancelled":
            subtotal += price * qty

    totals = bill_calc.calculate(subtotal, 1300, 0, discount)
    number = f"B-{day:%y%m%d}-{n:03d}"
    bill = Bill(
        restaurant_id=rid, session_id=ts.id, bill_number=number,
        subtotal_paisa=totals["subtotal_paisa"], discount_paisa=totals["discount_paisa"],
        tax_paisa=totals["tax_paisa"], service_charge_paisa=totals["service_charge_paisa"],
        grand_total_paisa=totals["grand_total_paisa"], tax_bp_applied=1300, status=status,
        finalized_at=None if status == "draft" else moment)
    db.session.add(bill)
    db.session.flush()
    if payments is None:
        payments = [("cash", totals["grand_total_paisa"])] if status == "paid" else []
    for method, amount in payments:
        db.session.add(Payment(restaurant_id=rid, bill_id=bill.id, method=method,
                               amount_paisa=amount, confirmed_by_user_id=w.cashier))
    db.session.commit()
    return number, ts.id


def export(client, report_type="daily", day=None):
    day = day or nepal_today()
    return client.post("/counter/reports/export",
                       data={"report_type": report_type, "date": day.isoformat()})


def book(response):
    assert response.status_code == 200, response.status_code
    return load_workbook(io.BytesIO(response.data))


def rows(wb, sheet):
    return list(wb[sheet].iter_rows(values_only=True))


def count(model):
    return db.session.scalar(db.select(db.func.count()).select_from(model))


def other_restaurant():
    other = Restaurant(name="Other Cafe", slug="other-cafe")
    db.session.add(other)
    db.session.flush()
    other.settings = RestaurantSettings()
    db.session.commit()
    return other.id


# ------------------------------------------------------------ periods (no web)
def test_period_bounds():
    wednesday = date(2026, 12, 9)
    assert period_bounds("daily", wednesday) == (wednesday, wednesday)
    assert period_bounds("weekly", wednesday) == (date(2026, 12, 7), date(2026, 12, 13))
    assert period_bounds("weekly", date(2026, 12, 7)) == (date(2026, 12, 7), date(2026, 12, 13))
    assert period_bounds("weekly", date(2026, 12, 13)) == (date(2026, 12, 7), date(2026, 12, 13))
    assert period_bounds("monthly", wednesday) == (date(2026, 12, 1), date(2026, 12, 31))
    assert period_bounds("monthly", date(2028, 2, 10)) == (date(2028, 2, 1), date(2028, 2, 29))
    assert period_bounds("all", wednesday) == (None, None)


def test_resolve_period_rules():
    today = nepal_today()
    assert resolve_period("daily", today.isoformat(), "cashier") == ("daily", today, today)
    assert resolve_period("all", "", "admin") == ("all", None, None)
    bad = [("banana", today.isoformat()), ("daily", "nope"), ("daily", ""), ("daily", None),
           ("daily", (today + timedelta(days=1)).isoformat()), ("daily", "2019-12-31")]
    for report_type, raw in bad:
        with pytest.raises(ReportError):
            resolve_period(report_type, raw, "admin")
    with pytest.raises(ReportError) as caught:
        resolve_period("all", "", "cashier")
    assert caught.value.status == 403


# ------------------------------------------------------------------- who may
def test_only_admin_and_cashier_can_use_reports(client, login):
    assert client.get("/counter/reports/").status_code == 302
    assert export(client).status_code == 302
    login("kitchen")
    assert client.get("/counter/reports/").status_code == 403
    assert export(client).status_code == 403
    assert count(ExcelExportLog) == 0


def test_all_records_is_for_admins_only(client, login):
    world()
    login("cashier")
    assert b"All records" not in client.get("/counter/reports/").data
    assert export(client, "all").status_code == 403
    assert count(ExcelExportLog) == 0
    client.post("/staff/logout")
    login("admin")
    assert b"All records" in client.get("/counter/reports/").data
    assert export(client, "all").status_code == 200


def test_sidebar_links_to_reports_for_admin_and_cashier(client, login):
    for role in ("admin", "cashier"):
        login(role)
        assert 'href="/counter/reports/"' in client.get("/counter/").data.decode()
        client.post("/staff/logout")


def test_a_bad_request_is_explained_and_changes_nothing(client, login):
    login("cashier")
    response = client.post("/counter/reports/export", data={"report_type": "daily", "date": "nope"})
    assert response.status_code == 302
    assert b"Choose a valid date" in client.get("/counter/reports/").data
    assert count(ExcelExportLog) == 0


def test_export_without_csrf_token_is_refused(app, client, login):
    login("cashier")
    app.config["WTF_CSRF_ENABLED"] = True
    assert export(client).status_code == 400
    assert count(ExcelExportLog) == 0


# ---------------------------------------------------------- the workbook
def test_the_spec_example_in_all_three_sheets(client, login):
    w, today = world(), nepal_today()
    number, session_id = make_bill(w, today, STANDARD)
    login("cashier")
    response = export(client)
    assert response.mimetype == XLSX
    disposition = response.headers["Content-Disposition"]
    assert "attachment" in disposition
    assert f"test-cafe_sales_daily_{today.isoformat()}.xlsx" in disposition

    wb = book(response)
    assert wb.sheetnames == [SALES, DETAILS, DAILY]

    sales = rows(wb, SALES)
    assert list(sales[0]) == SALES_HEADERS and len(sales) == 2
    (bill_id, sess, cafe_name, customer, phone, table, orders, summary, subtotal, discount,
     tax, service, grand, method, status, bill_date, bill_time) = sales[1]
    assert (bill_id, sess, cafe_name) == (number, session_id, "Test Cafe")
    assert (customer, phone, table, orders) == ("Hari Gurung", E164, "05", 3)
    assert summary == "Cold Coffee x2, Chicken Momo x2, Pizza x1"
    assert (subtotal, discount, tax, service, grand) == (1250, 0, 162.5, 0, 1412.5)
    assert (method, status) == ("Cash", "Paid")
    assert bill_date.strftime("%Y-%m-%d") == today.isoformat()
    assert bill_time.strftime("%H:%M") == "12:00"

    detail = rows(wb, DETAILS)
    assert list(detail[0]) == DETAIL_HEADERS and len(detail) == 4
    first = detail[1]
    assert first[0] == session_id and first[1] == number
    assert first[3:9] == ("05", "Hari Gurung", E164, "Cold Coffee", 2, 200)
    assert first[9] == 400 and first[11] == "Served"
    assert first[10].strftime("%Y-%m-%d %H:%M") == f"{today.isoformat()} 12:00"

    assert list(rows(wb, DAILY)[0]) == DAILY_HEADERS


def test_cancelled_orders_are_listed_but_not_billed(client, login):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD + [("Pizza", 55000, 3, "cancelled")])
    login("cashier")
    wb = book(export(client))
    sale = rows(wb, SALES)[1]
    assert sale[6] == 3 and sale[8] == 1250 and "Pizza x1" in sale[7]
    detail = rows(wb, DETAILS)
    assert len(detail) == 5
    assert [r[11] for r in detail[1:]].count("Cancelled") == 1


def test_discount_and_totals(client, login):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD, discount=12500)
    login("cashier")
    sale = rows(book(export(client)), SALES)[1]
    assert (sale[8], sale[9], sale[10], sale[12]) == (1250, 125, 146.25, 1271.25)


def test_payment_methods_and_statuses(client, login):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD, table="01", payments=[("cash", 50000), ("esewa", 91250)])
    make_bill(w, today, STANDARD, table="02", status="finalized",
              payments=[("khalti", 20000)], phone="+9779801111111")
    make_bill(w, today, STANDARD, table="03", status="finalized", phone="+9779802222222")
    login("cashier")
    sales = rows(book(export(client)), SALES)[1:]
    by_table = {r[5]: r for r in sales}
    assert by_table["01"][13:15] == ("Cash + eSewa", "Paid")
    assert by_table["02"][13:15] == ("Khalti", "Partly paid")
    assert by_table["03"][13:15] == ("-", "Unpaid")


def test_daily_summary_row_and_total(client, login):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD, table="01")
    make_bill(w, today, [("Pizza", 55000, 1)], table="02", status="finalized",
              payments=[("cash", 20000)], phone="+9779801111111")
    login("cashier")
    daily = rows(book(export(client)), DAILY)
    day_row, total_row = daily[1], daily[2]
    assert day_row[0].strftime("%Y-%m-%d") == today.isoformat()
    assert day_row[1:6] == (2, 1612.5, 421.5, 4, 2)
    assert day_row[6] == "Chicken Momo (2), Cold Coffee (2), Pizza (2)"
    assert day_row[7] == "2 bills, NPR 1,612.50 received, NPR 421.50 pending"
    assert total_row[0] == "TOTAL" and total_row[1:6] == (2, 1612.5, 421.5, 4, 2)
    assert any("Paid revenue" in str(r[0]) for r in daily if r[0])


def test_the_same_customer_twice_is_one_customer(client, login):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD, table="01")
    make_bill(w, today, STANDARD, table="02")
    login("cashier")
    day_row = rows(book(export(client)), DAILY)[1]
    assert day_row[1] == 2 and day_row[5] == 1


def test_only_finalised_and_paid_bills_of_this_cafe_are_exported(client, login):
    w, today = world(), nepal_today()
    kept = make_bill(w, today, STANDARD, table="01")[0]
    pending = make_bill(w, today, STANDARD, table="02", status="finalized")[0]
    make_bill(w, today, STANDARD, table="03", status="draft")
    make_bill(w, today, STANDARD, table="04", status="void")
    make_bill(w, today, STANDARD, table="05", restaurant_id=other_restaurant())
    login("cashier")
    ids = [r[0] for r in rows(book(export(client)), SALES)[1:]]
    assert sorted(ids) == sorted([kept, pending])
    assert len(ids) == len(set(ids))                      # every Bill_ID once


def test_periods_pick_the_right_bills(client, login):
    w, today = world(), nepal_today()
    now = make_bill(w, today, STANDARD, table="01")[0]
    yesterday = make_bill(w, today - timedelta(days=1), STANDARD, table="02")[0]
    ten_days = make_bill(w, today - timedelta(days=10), STANDARD, table="03")[0]
    long_ago = make_bill(w, today - timedelta(days=40), STANDARD, table="04")[0]
    login("admin")

    def ids(report_type):
        return {r[0] for r in rows(book(export(client, report_type)), SALES)[1:]}

    assert ids("daily") == {now}
    assert now in ids("weekly") and ten_days not in ids("weekly") and long_ago not in ids("weekly")
    assert {now} <= ids("monthly") and long_ago not in ids("monthly")
    assert ids("all") == {now, yesterday, ten_days, long_ago}


def test_bills_land_on_the_right_nepal_day(client, login):
    w, today = world(), nepal_today()
    yesterday = today - timedelta(days=1)
    late = make_bill(w, yesterday, STANDARD, table="01", hour=23, minute=50)[0]
    early = make_bill(w, today, STANDARD, table="02", hour=0, minute=10)[0]
    login("cashier")
    assert [r[0] for r in rows(book(export(client, "daily", today)), SALES)[1:]] == [early]
    assert [r[0] for r in rows(book(export(client, "daily", yesterday)), SALES)[1:]] == [late]


def test_an_empty_period_gives_a_valid_workbook(client, login):
    world()
    login("cashier")
    wb = book(export(client, "daily", nepal_today() - timedelta(days=400)))
    assert wb.sheetnames == [SALES, DETAILS, DAILY]
    assert len(rows(wb, SALES)) == 1 and len(rows(wb, DETAILS)) == 1
    assert rows(wb, DAILY)[1][0] == "TOTAL" and rows(wb, DAILY)[1][1] == 0
    assert db.session.scalar(db.select(ExcelExportLog)).row_count == 0


def test_formatting(client, login):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD)
    login("cashier")
    ws = book(export(client))[SALES]
    assert ws.freeze_panes == "A2"
    assert ws["A1"].font.bold and ws["A1"].fill.start_color.rgb.endswith("1F5E4B")
    assert '"NPR"' in ws["I2"].number_format and "#,##0.00" in ws["I2"].number_format
    assert ws["P2"].number_format == "yyyy-mm-dd" and "AM/PM" in ws["Q2"].number_format
    assert ws.column_dimensions["H"].width > ws.column_dimensions["G"].width


def test_the_currency_is_configurable(client, login):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD)
    db.session.scalar(db.select(RestaurantSettings)).currency_code = "USD"
    db.session.commit()
    login("cashier")
    wb = book(export(client))
    assert '"USD"' in wb[SALES]["I2"].number_format
    assert "USD" in rows(wb, DAILY)[1][7]


# ------------------------------------------------------- Excel safety
def test_text_that_looks_like_a_formula_stays_text(client, login):
    w, today = world(), nepal_today()
    make_bill(w, today, [('=HYPERLINK("http://evil","x")', 20000, 1)], name="=1+1")
    login("cashier")
    wb = book(export(client))
    for sheet, cell in ((SALES, "D2"), (SALES, "H2"), (DETAILS, "E2"), (DETAILS, "G2")):
        assert wb[sheet][cell].data_type == "s", (sheet, cell)
        assert str(wb[sheet][cell].value).startswith("=")


def test_control_characters_do_not_break_the_export(client, login):
    w, today = world(), nepal_today()
    make_bill(w, today, [("Bad\x01Name", 20000, 1)])
    login("cashier")
    assert "BadName x1" == rows(book(export(client)), SALES)[1][7]


# ------------------------------------------------- logging, failure, retry
def test_a_successful_export_is_logged_and_marks_only_exported_bills(client, login, export_dir):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD, table="01")
    make_bill(w, today - timedelta(days=3), STANDARD, table="02")
    login("cashier")
    export(client)

    log = db.session.scalar(db.select(ExcelExportLog))
    assert (log.status, log.report_type, log.row_count) == ("success", "daily", 1)
    assert log.period_start == log.period_end == today
    assert log.requested_by_user_id is not None and log.error_message is None
    assert (export_dir / log.file_path).is_file()
    assert list(export_dir.rglob("*.tmp")) == []
    db.session.expire_all()
    marked = [b.last_exported_at is not None for b in db.session.scalars(db.select(Bill).order_by(Bill.id))]
    assert marked == [True, False]
    assert db.session.scalar(db.select(AuditLog).where(AuditLog.action == "report_export"))


def test_a_failed_export_loses_nothing_and_can_be_retried(client, login, monkeypatch, export_dir):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD)
    login("cashier")

    def boom(*args, **kwargs):
        raise RuntimeError("disk exploded")

    monkeypatch.setattr(report_service, "build_workbook", boom)
    response = export(client)
    assert response.status_code == 302 and response.headers["Location"].endswith("/counter/reports/")

    failed = db.session.scalar(db.select(ExcelExportLog))
    failed_id = failed.id
    assert failed.status == "failed" and "disk exploded" in failed.error_message
    assert failed.file_path is None
    assert list(export_dir.rglob("*.xlsx")) == [] and list(export_dir.rglob("*.tmp")) == []
    db.session.expire_all()
    assert db.session.scalar(db.select(Bill)).last_exported_at is None
    assert count(Bill) == 1 and count(Payment) == 1
    assert db.session.scalar(db.select(AuditLog).where(AuditLog.action == "report_export_failed"))
    assert b"did not finish" in client.get("/counter/reports/").data

    monkeypatch.undo()
    retry = client.post(f"/counter/reports/{failed_id}/retry")
    assert retry.status_code == 200 and retry.mimetype == XLSX
    assert len(rows(load_workbook(io.BytesIO(retry.data)), SALES)) == 2
    logs = db.session.scalars(db.select(ExcelExportLog).order_by(ExcelExportLog.id)).all()
    assert [entry.status for entry in logs] == ["failed", "success"]
    db.session.expire_all()
    assert db.session.scalar(db.select(Bill)).last_exported_at is not None


def test_a_failure_while_writing_leaves_no_half_file(client, login, monkeypatch, export_dir):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD)
    login("cashier")

    def broken_replace(*args, **kwargs):
        raise OSError("cannot rename")

    monkeypatch.setattr(report_service.os, "replace", broken_replace)
    assert export(client).status_code == 302
    assert db.session.scalar(db.select(ExcelExportLog)).status == "failed"
    assert list(export_dir.rglob("*")) == [] or all(p.is_dir() for p in export_dir.rglob("*"))


def test_only_a_failed_export_can_be_retried(client, login):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD)
    login("cashier")
    export(client)
    done = db.session.scalar(db.select(ExcelExportLog))
    response = client.post(f"/counter/reports/{done.id}/retry")
    assert response.status_code == 302
    assert count(ExcelExportLog) == 1


def test_history_download_serves_the_stored_file_or_rebuilds_it(client, login, export_dir):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD)
    login("cashier")
    first = export(client)
    log = db.session.scalar(db.select(ExcelExportLog))
    log_id, path = log.id, export_dir / log.file_path

    again = client.get(f"/counter/reports/{log_id}/download")
    assert again.status_code == 200 and again.data == first.data

    path.unlink()
    rebuilt = client.get(f"/counter/reports/{log_id}/download")
    assert rebuilt.status_code == 200 and rebuilt.data.startswith(b"PK")
    assert count(ExcelExportLog) == 2
    assert len(rows(load_workbook(io.BytesIO(rebuilt.data)), SALES)) == 2


def test_a_tampered_file_path_cannot_leak_other_files(client, login, export_dir):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD)
    login("cashier")
    export(client)
    log = db.session.scalar(db.select(ExcelExportLog))
    log_id = log.id
    (export_dir.parent / "outside.txt").write_text("secret")
    log.file_path = "../outside.txt"
    db.session.commit()
    response = client.get(f"/counter/reports/{log_id}/download")
    assert b"secret" not in response.data and response.data.startswith(b"PK")


def test_other_restaurants_exports_are_off_limits(client, login):
    world()
    other = other_restaurant()
    foreign = ExcelExportLog(restaurant_id=other, report_type="daily", status="failed")
    db.session.add(foreign)
    db.session.commit()
    login("admin")
    assert client.get(f"/counter/reports/{foreign.id}/download").status_code == 404
    assert client.post(f"/counter/reports/{foreign.id}/retry").status_code == 404


def test_cashiers_cannot_fetch_or_see_all_record_exports(client, login):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD)
    login("admin")
    export(client, "all")
    log_id = db.session.scalar(db.select(ExcelExportLog.id))
    client.post("/staff/logout")
    login("cashier")
    assert client.get(f"/counter/reports/{log_id}/download").status_code == 403
    assert client.post(f"/counter/reports/{log_id}/retry").status_code == 403
    assert b"All records" not in client.get("/counter/reports/").data


def test_history_lists_exports_with_download_and_retry(client, login, monkeypatch):
    w, today = world(), nepal_today()
    make_bill(w, today, STANDARD)
    login("cashier")
    export(client)
    monkeypatch.setattr(report_service, "build_workbook",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    export(client, "weekly")
    html = client.get("/counter/reports/").data.decode()
    assert "Done" in html and "Failed" in html
    assert "/download" in html and "/retry" in html and "Test Cashier" in html