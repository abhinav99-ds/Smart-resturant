"""The data a receipt shows. Built from the FROZEN bill, never recalculated."""
from ..models import BILL_PAID, ORDER_CANCELLED
from ..utils.phone import mask_phone
from ..utils.timefmt import to_nepal_time
from . import billing_service, running_bill_service
from .running_bill_service import METHOD_LABELS


def build_receipt(table_session, bill, restaurant, hide_phone=False):
    """Everything the receipt page needs.

    hide_phone=True is used for customers (the bill is shared by everyone who
    ordered at the table), staff see the full number.
    """
    lines = {}
    for order in running_bill_service.session_orders(table_session.id):
        if order.status == ORDER_CANCELLED:
            continue
        for item in sorted(order.items, key=lambda i: i.id):
            key = (item.item_name_snapshot, item.unit_price_paisa)
            line = lines.setdefault(key, {
                "name": item.item_name_snapshot,
                "unit_price_paisa": item.unit_price_paisa,
                "qty": 0, "total_paisa": 0})
            line["qty"] += item.quantity
            line["total_paisa"] += item.line_total_paisa

    payments = billing_service.payments_for(bill.id)
    paid = sum(p.amount_paisa for p in payments)
    labels = []
    for payment in payments:
        label = METHOD_LABELS.get(payment.method, payment.method)
        if label not in labels:
            labels.append(label)

    if bill.status == BILL_PAID:
        status_label = "PAID"
    elif paid > 0:
        status_label = "PARTLY PAID"
    else:
        status_label = "UNPAID"
    if labels:
        method_summary = " + ".join(labels)
    else:
        method_summary = "No payment needed" if bill.grand_total_paisa == 0 else "-"

    phone = table_session.customer_phone
    return {
        "restaurant_name": restaurant.name,
        "address": restaurant.address,
        "phone": restaurant.phone,
        "logo_path": restaurant.logo_path,
        "currency": restaurant.settings.currency_code if restaurant.settings else "NPR",
        "bill_number": bill.bill_number,
        "session_id": table_session.id,
        "table_number": table_session.table.table_number,
        "customer_name": table_session.customer_name or "-",
        "customer_phone": (mask_phone(phone) if hide_phone else (phone or "-")),
        "bill_time": to_nepal_time(bill.finalized_at),
        "paid_time": to_nepal_time(bill.paid_at) if bill.paid_at else None,
        "lines": list(lines.values()),
        "subtotal_paisa": bill.subtotal_paisa,
        "discount_paisa": bill.discount_paisa,
        "service_paisa": bill.service_charge_paisa,
        "service_pct": f"{bill.service_charge_bp_applied / 100:g}",
        "tax_paisa": bill.tax_paisa,
        "tax_pct": f"{bill.tax_bp_applied / 100:g}",
        "total_paisa": bill.grand_total_paisa,
        "payments": [{"label": METHOD_LABELS.get(p.method, p.method),
                      "amount_paisa": p.amount_paisa,
                      "reference": p.reference_note or ""} for p in payments],
        "paid_paisa": paid,
        "due_paisa": max(0, bill.grand_total_paisa - paid),
        "method_summary": method_summary,
        "status_label": status_label,
    }