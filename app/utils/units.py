"""Units for stock quantities. Everything is stored as whole base units (g, ml or pieces)."""
import re
from decimal import Decimal

UNITS = {
    "weight": {"g": 1, "kg": 1000},
    "volume": {"ml": 1, "l": 1000},
    "count": {"pcs": 1},
}
KIND_OF_UNIT = {unit: kind for kind, units in UNITS.items() for unit in units}
DEFAULT_UNIT = {"weight": "kg", "volume": "l", "count": "pcs"}

# Unit choices for an existing item (only units of its own kind).
UNIT_OPTIONS = {
    "weight": [("kg", "kg"), ("g", "g")],
    "volume": [("l", "L"), ("ml", "ml")],
    "count": [("pcs", "pieces")],
}
# Unit choices when creating an item (this choice also decides the item's kind).
CREATE_UNIT_OPTIONS = [
    ("kg", "Kilograms (kg)"), ("g", "Grams (g)"), ("l", "Litres (L)"),
    ("ml", "Millilitres (ml)"), ("pcs", "Pieces"),
]

MAX_BASE = 100_000_000          # 100,000 kg or litres
_NUMBER = re.compile(r"[0-9]{1,9}(\.[0-9]{1,3})?")


def kind_for_unit(unit):
    """'kg' -> 'weight'. Returns None for an unknown unit."""
    if not isinstance(unit, str):
        return None
    return KIND_OF_UNIT.get(unit.strip().lower())


def parse_quantity(kind, raw, unit, allow_zero=False):
    """'2.5' + 'kg' -> 2500 (grams). Raises ValueError with a message safe to show."""
    if kind not in UNITS:
        raise ValueError("Choose how this item is counted.")
    unit = unit.strip().lower() if isinstance(unit, str) and unit.strip() else DEFAULT_UNIT[kind]
    factor = UNITS[kind].get(unit)
    if factor is None:
        raise ValueError("Choose a valid unit for this item.")
    text = raw.replace(",", "").strip() if isinstance(raw, str) else ""
    if not _NUMBER.fullmatch(text):
        raise ValueError("Enter a quantity like 12 or 2.5.")
    value = Decimal(text) * factor
    if value != value.to_integral_value():
        raise ValueError("That is too precise. The smallest amount is 1 g, 1 ml or 1 piece.")
    base = int(value)
    if base > MAX_BASE:
        raise ValueError("That quantity is too large.")
    if base == 0 and not allow_zero:
        raise ValueError("The quantity must be more than zero.")
    return base


def format_quantity(kind, base):
    """12500 (weight) -> '12.5 kg', 500 -> '500 g', 1500 (volume) -> '1.5 L'."""
    if kind == "weight":
        return f"{base} g" if base < 1000 else f"{format(Decimal(base) / 1000, 'f')} kg"
    if kind == "volume":
        return f"{base} ml" if base < 1000 else f"{format(Decimal(base) / 1000, 'f')} L"
    return f"{base} pcs"


def to_input(kind, base, unit=None):
    """2000 (weight) -> '2', for filling an edit form in the item's default unit."""
    unit = unit or DEFAULT_UNIT[kind]
    return format(Decimal(base) / UNITS[kind][unit], "f")