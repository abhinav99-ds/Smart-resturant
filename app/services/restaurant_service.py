"""The restaurant profile: name, contact details, currency, tax and service charge."""
import re
from decimal import Decimal

PERCENT = re.compile(r"\d{1,3}(\.\d{1,2})?")
PHONE = re.compile(r"[0-9+()\- ]{0,30}")
CURRENCY = re.compile(r"[A-Za-z]{3}")
MAX_TAX_PERCENT = 50
MAX_SERVICE_PERCENT = 30


class ProfileError(Exception):
    """A value was refused. The message is safe to show to the admin."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def parse_percent(raw, label, maximum):
    """'13' or '5.5' (or '13%') -> basis points (1300)."""
    text = (raw or "").strip().replace("%", "").strip()
    if not PERCENT.fullmatch(text):
        raise ProfileError(f"Enter the {label} like 13 or 5.5.")
    basis_points = int((Decimal(text) * 100).to_integral_value())
    if basis_points > maximum * 100:
        raise ProfileError(f"The {label} cannot be more than {maximum}%.")
    return basis_points


def bp_to_input(basis_points):
    return f"{basis_points / 100:g}"


def update_profile(restaurant, settings, *, name, address, phone, currency, tax_raw, service_raw):
    """Check everything first, then apply. Returns what changed (for the audit log)."""
    name = " ".join((name or "").split())
    if not 2 <= len(name) <= 120:
        raise ProfileError("Enter the restaurant name (2 to 120 characters).")
    address = " ".join((address or "").split())[:255] or None
    phone = (phone or "").strip()
    if not PHONE.fullmatch(phone):
        raise ProfileError("The phone number may contain digits, spaces, + ( ) and - only.")
    phone = phone or None
    currency = (currency or "").strip()
    if not CURRENCY.fullmatch(currency):
        raise ProfileError("The currency code is three letters, for example NPR.")
    currency = currency.upper()
    tax_bp = parse_percent(tax_raw, "tax percentage", MAX_TAX_PERCENT)
    service_bp = parse_percent(service_raw, "service charge", MAX_SERVICE_PERCENT)

    new_values = [
        (restaurant, "name", name), (restaurant, "address", address),
        (restaurant, "phone", phone), (settings, "currency_code", currency),
        (settings, "tax_bp", tax_bp), (settings, "service_charge_bp", service_bp),
    ]
    changes = {}
    for target, field, new in new_values:
        old = getattr(target, field)
        if old != new:
            changes[field] = {"old": old, "new": new}
            setattr(target, field, new)
    return changes