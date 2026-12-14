"""Excel reports (OpenPyXL). Everything is built from the database, never the other way round.

Each workbook is rebuilt from scratch, so a bill can appear only once per file.
Exports are written to a temporary name and renamed, and every attempt is logged.
"""
import calendar
import os
import re
import secrets
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from flask import current_app
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import joinedload

from ..extensions import db
from ..models import (
    BILL_FINALIZED, BILL_PAID, ROLE_ADMIN, Bill, ExcelExportLog, Order, OrderItem,
    Payment, TableSession, utcnow,
)
from ..utils.money import format_money
from ..utils.timefmt import nepal_today
from .audit_service import log_action
from .running_bill_service import METHOD_LABELS

NEPAL_OFFSET = timedelta(hours=5, minutes=45)
REPORT_TYPES = ("daily", "weekly", "monthly", "all")
FINAL_STATUSES = (BILL_FINALIZED, BILL_PAID)
MIN_YEAR = 2020
MAX_TEXT = 32000

SALES_SHEET = "Consolidated Sales"
DETAIL_SHEET = "Individual Order Details"
DAILY_SHEET = "Daily Sales Summary"

SALES_COLUMNS = [
    ("Bill_ID", "text"), ("Session_ID", "int"), ("Restaurant_Name", "text"),
    ("Customer_Name", "text"), ("Customer_Phone", "text"), ("Table_Number", "text"),
    ("Total_Orders", "int"), ("Items_Summary", "wrap"), ("Subtotal", "money"),
    ("Discount", "money"), ("Tax", "money"), ("Service_Charge", "money"),
    ("Grand_Total", "money"), ("Payment_Method", "text"), ("Payment_Status", "text"),
    ("Bill_Date", "date"), ("Bill_Time", "time"),
]
DETAIL_COLUMNS = [
    ("Session_ID", "int"), ("Bill_ID", "text"), ("Order_ID", "int"),
    ("Table_Number", "text"), ("Customer_Name", "text"), ("Customer_Phone", "text"),
    ("Item_Name", "text"), ("Quantity", "int"), ("Unit_Price", "money"),
    ("Item_Total", "money"), ("Order_Time", "datetime"), ("Order_Status", "text"),
]
DAILY_COLUMNS = [
    ("Date", "date"), ("Total finalized bills", "int"), ("Total paid revenue", "money"),
    ("Pending payment amount", "money"), ("Total orders", "int"),
    ("Total customers", "int"), ("Best-selling food items", "wrap"),
    ("Daily sales summary", "wrap"),
]
FORMATS = {"int": "0", "date": "yyyy-mm-dd", "time": "hh:mm AM/PM",
           "datetime": "yyyy-mm-dd hh:mm AM/PM"}
HEADER_FILL = PatternFill("solid", start_color="1F5E4B")
HEADER_FONT = Font(bold=True, color="FFFFFF")


class ReportError(Exception):
    """A request was refused. `message` is safe to show to staff."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


# ------------------------------------------------------------------ periods
def period_bounds(report_type, anchor):
    """The first and last day (inclusive) of the report. 'all' has no limits."""
    if report_type == "daily":
        return anchor, anchor
    if report_type == "weekly":
        start = anchor - timedelta(days=anchor.weekday())      # Monday
        return start, start + timedelta(days=6)
    if report_type == "monthly":
        last = calendar.monthrange(anchor.year, anchor.month)[1]
        return anchor.replace(day=1), anchor.replace(day=last)
    return None, None


def resolve_period(report_type, raw_date, role_name):
    """Check what the staff member asked for. Returns (type, start, end)."""
    if report_type not in REPORT_TYPES:
        raise ReportError("Choose a report type.")
    if report_type == "all":
        if role_name != ROLE_ADMIN:
            raise ReportError("Only an administrator can download all records.", 403)
        return "all", None, None
    try:
        anchor = date.fromisoformat(raw_date.strip())
    except (AttributeError, ValueError):
        raise ReportError("Choose a valid date.")
    if anchor.year < MIN_YEAR or anchor > nepal_today():
        raise ReportError(f"Choose a date from {MIN_YEAR} up to today.")
    start, end = period_bounds(report_type, anchor)
    return report_type, start, end


def _conditions(restaurant_id, start, end):
    """Which bills belong in the report (by the Nepal day they were finalised)."""
    conds = [Bill.restaurant_id == restaurant_id,
             Bill.status.in_(FINAL_STATUSES),
             Bill.finalized_at.is_not(None)]
    if start is not None:
        conds.append(Bill.finalized_at >= datetime.combine(start, time.min) - NEPAL_OFFSET)
    if end is not None:
        conds.append(Bill.finalized_at
                     < datetime.combine(end + timedelta(days=1), time.min) - NEPAL_OFFSET)
    return conds


# ------------------------------------------------------------------ reading
def collect(restaurant_id, start, end):
    """Read everything the workbook needs from the database."""
    conds = _conditions(restaurant_id, start, end)

    bills = db.session.scalars(
        db.select(Bill)
        .options(joinedload(Bill.session).joinedload(TableSession.table))
        .where(*conds).order_by(Bill.finalized_at, Bill.id)).all()

    payments = defaultdict(list)
    for bill_id, method, amount in db.session.execute(
            db.select(Payment.bill_id, Payment.method, Payment.amount_paisa)
            .select_from(Payment).join(Bill, Payment.bill_id == Bill.id)
            .where(*conds).order_by(Payment.confirmed_at, Payment.id)):
        payments[bill_id].append((method, amount))

    items = defaultdict(list)
    for row in db.session.execute(
            db.select(Order.session_id,
                      Order.id.label("order_id"),
                      Order.placed_at,
                      Order.status.label("order_status"),
                      OrderItem.item_name_snapshot.label("item_name"),
                      OrderItem.quantity,
                      OrderItem.unit_price_paisa,
                      OrderItem.line_total_paisa)
            .select_from(Order)
            .join(OrderItem, OrderItem.order_id == Order.id)
            .join(Bill, Bill.session_id == Order.session_id)
            .where(*conds).order_by(Order.placed_at, Order.id, OrderItem.id)):
        items[row.session_id].append(row)

    return SimpleNamespace(bills=bills, payments=payments, items=items)


# ------------------------------------------------------------------ writing
def _safe_currency(code):
    code = (code or "").upper()
    return code if re.fullmatch(r"[A-Z0-9]{1,3}", code) else "NPR"


def _put(ws, row, col, value, kind, money_fmt):
    """Write one cell. Text is ALWAYS stored as text, so it can never run as a formula."""
    cell = ws.cell(row=row, column=col)
    if value is None or value == "":
        return cell
    if isinstance(value, str):
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)[:MAX_TEXT]
        cell.data_type = "s"
        if kind == "wrap":
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    else:
        cell.value = value
        cell.number_format = money_fmt if kind == "money" else FORMATS.get(kind, "General")
    return cell


def _display_length(value, kind):
    if isinstance(value, str):
        return min(len(value), 50 if kind == "wrap" else 60)
    return {"money": 16, "int": 8, "date": 12, "time": 10, "datetime": 20}.get(kind, 12)


def _write_table(ws, columns, rows, money_fmt):
    widths = [len(name) + 3 for name, _ in columns]
    for c, (name, _kind) in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=c, value=name)
        cell.font, cell.fill = HEADER_FONT, HEADER_FILL
        cell.alignment = Alignment(vertical="center")
    for r, row in enumerate(rows, start=2):
        for c, ((_name, kind), value) in enumerate(zip(columns, row), start=1):
            _put(ws, r, c, value, kind, money_fmt)
            widths[c - 1] = max(widths[c - 1], _display_length(value, kind))
    for c, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(c)].width = min(max(width, 10), 60)
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(rows) + 1}"


def _top_items(counter, limit=3):
    ranked = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return ", ".join(f"{name} ({qty})" for name, qty in ranked) or "-"


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def build_workbook(raw, restaurant_name, currency):
    """Turn the collected rows into the three-sheet workbook. Returns the file's bytes."""
    cur = _safe_currency(currency)
    money_fmt = f'"{cur}" #,##0.00'
    sales, details, days = [], [], {}
    period_customers, period_items = set(), Counter()
    seen = set()

    for bill in raw.bills:
        if bill.bill_number in seen:                 # the duplicate guard
            raise ReportError(f"Bill {bill.bill_number} appears twice. Export stopped.", 500)
        seen.add(bill.bill_number)

        session = bill.session
        table = session.table.table_number
        name = session.customer_name or ""
        phone = session.customer_phone or ""
        rows = raw.items.get(bill.session_id, [])
        counted = [r for r in rows if r.order_status != "cancelled"]
        order_ids = {r.order_id for r in counted}

        by_name = {}
        for r in counted:
            by_name[r.item_name] = by_name.get(r.item_name, 0) + r.quantity
        summary = ", ".join(f"{n} x{q}" for n, q in by_name.items())

        pays = raw.payments.get(bill.id, [])
        paid = sum(amount for _method, amount in pays)
        labels = []
        for method, _amount in pays:
            label = METHOD_LABELS.get(method, method)
            if label not in labels:
                labels.append(label)
        if labels:
            method_text = " + ".join(labels)
        else:
            method_text = "No payment needed" if bill.grand_total_paisa == 0 else "-"
        if bill.status == BILL_PAID:
            status_text = "Paid"
        elif paid > 0:
            status_text = "Partly paid"
        else:
            status_text = "Unpaid"

        local = bill.finalized_at + NEPAL_OFFSET
        sales.append([
            bill.bill_number, bill.session_id, restaurant_name, name, phone, table,
            len(order_ids), summary,
            bill.subtotal_paisa / 100, bill.discount_paisa / 100, bill.tax_paisa / 100,
            bill.service_charge_paisa / 100, bill.grand_total_paisa / 100,
            method_text, status_text, local.date(), local.time().replace(microsecond=0),
        ])

        for r in rows:
            details.append([
                bill.session_id, bill.bill_number, r.order_id, table, name, phone,
                r.item_name, r.quantity, r.unit_price_paisa / 100, r.line_total_paisa / 100,
                (r.placed_at + NEPAL_OFFSET).replace(microsecond=0), r.order_status.capitalize(),
            ])

        day = days.setdefault(local.date(), {
            "bills": 0, "paid": 0, "pending": 0, "orders": 0,
            "customers": set(), "items": Counter()})
        customer_key = phone or f"bill:{bill.id}"
        day["bills"] += 1
        day["paid"] += paid
        day["pending"] += max(0, bill.grand_total_paisa - paid)
        day["orders"] += len(order_ids)
        day["customers"].add(customer_key)
        period_customers.add(customer_key)
        for item_name, qty in by_name.items():
            day["items"][item_name] += qty
            period_items[item_name] += qty

    daily = []
    for the_day in sorted(days):
        d = days[the_day]
        text = (f"{_plural(d['bills'], 'bill')}, {format_money(d['paid'], cur)} received, "
                f"{format_money(d['pending'], cur)} pending")
        daily.append([the_day, d["bills"], d["paid"] / 100, d["pending"] / 100, d["orders"],
                      len(d["customers"]), _top_items(d["items"]), text])

    total_bills = sum(d["bills"] for d in days.values())
    total_paid = sum(d["paid"] for d in days.values())
    total_pending = sum(d["pending"] for d in days.values())
    total_orders = sum(d["orders"] for d in days.values())

    wb = Workbook()
    ws_sales = wb.active
    ws_sales.title = SALES_SHEET
    ws_details = wb.create_sheet(DETAIL_SHEET)
    ws_daily = wb.create_sheet(DAILY_SHEET)
    _write_table(ws_sales, SALES_COLUMNS, sales, money_fmt)
    _write_table(ws_details, DETAIL_COLUMNS, details, money_fmt)
    _write_table(ws_daily, DAILY_COLUMNS, daily, money_fmt)

    total_row = len(daily) + 2
    totals = ["TOTAL", total_bills, total_paid / 100, total_pending / 100, total_orders,
              len(period_customers), _top_items(period_items),
              f"{_plural(total_bills, 'bill')}, {format_money(total_paid, cur)} received, "
              f"{format_money(total_pending, cur)} pending"]
    for c, ((_name, kind), value) in enumerate(zip(DAILY_COLUMNS, totals), start=1):
        _put(ws_daily, total_row, c, value, kind, money_fmt).font = Font(bold=True)

    notes = [
        "Paid revenue is the money received against bills finalised on that day.",
        "Pending is the balance still due on those bills.",
        "Order totals do not include cancelled orders (they are listed, with their status, "
        "on the order details sheet).",
        "Days are in Nepal time. Days without bills are not listed.",
    ]
    for i, note in enumerate(notes):
        _put(ws_daily, total_row + 2 + i, 1, note, "text", money_fmt).font = Font(italic=True)

    wb.properties.creator = "WebCraft Restaurant"
    wb.properties.title = f"{restaurant_name} sales report"
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


# ------------------------------------------------------------------ exporting
def run_export(restaurant, user, report_type, start, end):
    """Build and store one export. Returns the ExcelExportLog row (success or failed).

    The database is only changed after the file is safely on disk. If anything goes
    wrong, nothing is changed, no half file is left behind, and the failure is logged.
    """
    rid, uid, name = restaurant.id, user.id, restaurant.name
    currency = restaurant.settings.currency_code if restaurant.settings else "NPR"
    stamp = utcnow().strftime("%Y%m%d%H%M%S")
    filename = (f"{report_type}-{start or 'all'}-{end or 'all'}-{stamp}-"
                f"{secrets.token_hex(3)}.xlsx")
    folder = Path(current_app.config["EXPORT_FOLDER"]) / str(rid)
    final_path = folder / filename
    tmp_path = folder / (filename + ".tmp")
    period = {"report_type": report_type, "period_start": start, "period_end": end}

    try:
        raw = collect(rid, start, end)
        content = build_workbook(raw, name, currency)
        folder.mkdir(parents=True, exist_ok=True)
        tmp_path.write_bytes(content)
        os.replace(tmp_path, final_path)

        log = ExcelExportLog(restaurant_id=rid, file_path=f"{rid}/{filename}",
                             row_count=len(raw.bills), status="success",
                             requested_by_user_id=uid, **period)
        db.session.add(log)
        db.session.flush()
        db.session.execute(
            db.update(Bill).where(*_conditions(rid, start, end))
            .values(last_exported_at=utcnow()))
        log_action("report_export", rid, user_id=uid, entity_type="export", entity_id=log.id,
                   details={"type": report_type, "start": str(start), "end": str(end),
                            "bills": len(raw.bills)})
        db.session.commit()
        return log
    except Exception as error:
        db.session.rollback()
        for path in (tmp_path, final_path):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        current_app.logger.exception("Excel export failed")
        log = ExcelExportLog(restaurant_id=rid, status="failed", requested_by_user_id=uid,
                             error_message=f"{type(error).__name__}: {error}"[:500], **period)
        db.session.add(log)
        db.session.flush()
        log_action("report_export_failed", rid, user_id=uid, entity_type="export",
                   entity_id=log.id, details={"type": report_type})
        db.session.commit()
        return log


# ------------------------------------------------------------------ history
def recent_exports(restaurant_id, include_all, limit=20):
    query = db.select(ExcelExportLog).where(ExcelExportLog.restaurant_id == restaurant_id)
    if not include_all:
        query = query.where(ExcelExportLog.report_type != "all")
    return db.session.scalars(
        query.order_by(ExcelExportLog.id.desc()).limit(limit)).all()


def get_export(restaurant_id, export_id):
    """The log row ONLY if it belongs to this restaurant, else None."""
    return db.session.scalar(
        db.select(ExcelExportLog).where(ExcelExportLog.id == export_id,
                                        ExcelExportLog.restaurant_id == restaurant_id))


def stored_file(log):
    """The saved file for a successful export, or None if it is missing or the path is unsafe."""
    if not log.file_path:
        return None
    root = Path(current_app.config["EXPORT_FOLDER"]).resolve()
    target = (root / log.file_path).resolve()
    if root not in target.parents or not target.is_file():
        return None
    return target


def download_name(restaurant, log):
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", restaurant.slug or "").strip("-") or "cafe"
    if log.period_start is None:
        period = "all"
    elif log.period_start == log.period_end:
        period = log.period_start.isoformat()
    else:
        period = f"{log.period_start.isoformat()}_to_{log.period_end.isoformat()}"
    return f"{slug}_sales_{log.report_type}_{period}.xlsx"