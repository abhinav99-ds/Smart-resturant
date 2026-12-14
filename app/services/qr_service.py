"""QR code generation. Images are made on demand and never stored."""
import io

import qrcode
from flask import current_app
from qrcode.constants import ERROR_CORRECT_M


def base_url():
    return current_app.config["BASE_URL"]


def base_url_is_local():
    """True when the address only works on this computer."""
    url = base_url().lower()
    return "localhost" in url or "127.0.0.1" in url


def table_url(table):
    """The link a customer opens after scanning this table's QR code."""
    return f"{base_url()}/t/{table.qr_token}"


def make_qr_png(url):
    """Return a PNG (as a BytesIO) of a QR code containing `url`.

    Error correction level M survives about 15% damage, so a slightly
    scuffed or stained printed code still scans.
    """
    qr = qrcode.QRCode(
        version=None,              # pick the smallest size that fits
        error_correction=ERROR_CORRECT_M,
        box_size=10,
        border=4,                  # the blank margin scanners need
    )
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    return buffer