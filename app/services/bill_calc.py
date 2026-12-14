"""Bill arithmetic. Money is whole paisa; percentages are basis points (1300 = 13%)."""


def _percent(amount, basis_points):
    """Round half up to a whole paisa."""
    return (amount * basis_points + 5000) // 10000


def calculate(subtotal, tax_bp, service_bp, discount=0):
    """Always satisfies: grand = subtotal - discount + service + tax."""
    discount = max(0, min(discount, subtotal))
    after_discount = subtotal - discount
    service = _percent(after_discount, service_bp)
    tax = _percent(after_discount + service, tax_bp)
    return {
        "subtotal_paisa": subtotal,
        "discount_paisa": discount,
        "service_charge_paisa": service,
        "tax_paisa": tax,
        "grand_total_paisa": after_discount + service + tax,
        "tax_bp": tax_bp,
        "service_charge_bp": service_bp,
    }