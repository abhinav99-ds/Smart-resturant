"""Friendly error pages (staff version, customer version, JSON for scripts)."""
from flask import jsonify, render_template, request, url_for
from flask_login import current_user
from flask_wtf.csrf import CSRFError

from .auth.decorators import role_home_url

ERROR_TEXT = {
    400: ("Request could not be verified",
          "Your form expired or is invalid. Go back, refresh the page and try again."),
    403: ("Access denied",
          "Your account does not have permission to open this page."),
    404: ("Page not found",
          "The page you are looking for does not exist."),
    413: ("File too large",
          "That upload is too big. Photos must be smaller than 5 MB."),
    429: ("Too many attempts",
          "Please wait a minute and try again."),
    500: ("Something went wrong",
          "An unexpected error occurred. Please try again."),
}

# Shown to customers who open an old, copied or regenerated QR code.
CUSTOMER_404 = ("This QR code is no longer valid",
                "Please ask a member of staff for help or a current QR code.")


def _is_staff_script_request():
    """Requests made by the board's JavaScript expect JSON, not a web page."""
    path = request.path
    return path.startswith("/counter/api/") or (
        path.startswith("/counter/orders/") and request.method == "POST")


def register_error_handlers(app):
    def render_error(error):
        code = getattr(error, "code", None) or 500
        title, message = ERROR_TEXT.get(code, ERROR_TEXT[500])

        # Customers (QR pages) must never be sent to the staff login.
        if request.path.startswith("/t/"):
            if code == 404:
                title, message = CUSTOMER_404
            if request.method == "POST":
                # The menu page's script reads this JSON and shows the message.
                return jsonify(ok=False, state="needs_location",
                               message=message, code="error"), code
            return render_template(
                "customer/message.html", restaurant=None, title=title, message=message
            ), code

        if _is_staff_script_request():
            return jsonify(ok=False, message=message, code="error"), code

        try:
            if current_user.is_authenticated:
                home_url = role_home_url(current_user)
            else:
                home_url = url_for("auth.login")
        except Exception:  # never let the error page itself crash
            home_url = url_for("auth.login")
        return render_template(
            "errors/error.html",
            code=code, title=title, message=message, home_url=home_url,
        ), code

    for status_code in ERROR_TEXT:
        app.register_error_handler(status_code, render_error)
    app.register_error_handler(CSRFError, render_error)  # expired CSRF token