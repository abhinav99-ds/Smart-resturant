"""Money helpers. Money is always stored as whole paisa (integers)."""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def format_money(paisa, currency="NPR"):
    """40000 -> 'NPR 400', 40050 -> 'NPR 400.50', 125000 -> 'NPR 1,250'."""
    sign = "-" if paisa < 0 else ""
    rupees, remainder = divmod(abs(paisa), 100)
    if remainder == 0:
        return f"{currency} {sign}{rupees:,}"
    return f"{currency} {sign}{rupees:,}.{remainder:02d}"


def rupees_to_paisa(value):
    """Convert text like '400.50' (what an admin types) to 40050 paisa."""
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        raise ValueError("Enter a valid amount, for example 250 or 250.50")
    if not amount.is_finite():
        raise ValueError("Enter a valid amount, for example 250 or 250.50")
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))