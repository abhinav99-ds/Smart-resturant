"""Validation for customer names and Nepal mobile numbers."""
import re
import unicodedata

_MOBILE = re.compile(r"9[678][0-9]{8}")
PHONE_HELP = "Enter a valid Nepal mobile number, for example 9841234567 or +977 9841234567."


def normalize_nepal_mobile(raw):
    """'98 4123-4567' / '+977 9841234567' / '9779841234567' -> '+9779841234567'."""
    if not isinstance(raw, str):
        raise ValueError(PHONE_HELP)
    text = re.sub(r"[ \-().]", "", raw.strip())
    if text.startswith("+977"):
        local = text[4:]
    elif text.startswith("00977"):
        local = text[5:]
    elif text.startswith("977") and len(text) == 13:
        local = text[3:]
    else:
        local = text
    if not _MOBILE.fullmatch(local):
        raise ValueError(PHONE_HELP)
    return "+977" + local


def clean_person_name(raw):
    """Trim and collapse spaces. Letters (any language), spaces, . ' - only."""
    if not isinstance(raw, str):
        raise ValueError("Enter your full name.")
    name = " ".join(raw.split())
    if len(name) < 2:
        raise ValueError("Enter your full name.")
    if len(name) > 100:
        raise ValueError("Keep your name under 100 characters.")
    for ch in name:
        if not (ch.isalpha() or ch in " .'-\u2019" or unicodedata.category(ch).startswith("M")):
            raise ValueError("Use letters only in your name.")
    return name
def mask_phone(value):
    """'+9779841234567' -> '+977 98*****567' (for screens other customers could see)."""
    if not isinstance(value, str) or not value.startswith("+977") or len(value) != 14:
        return "-"
    local = value[4:]
    return f"+977 {local[:2]}*****{local[-3:]}"