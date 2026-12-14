"""Role-based access control."""
from functools import wraps

from flask import abort, current_app, url_for
from flask_login import current_user

from ..models import ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN

# Where each role lands after login.
ROLE_HOME_ENDPOINTS = {
    ROLE_ADMIN: "admin.home",
    ROLE_CASHIER: "counter.home",
    ROLE_KITCHEN: "counter.kitchen",
}


def role_home_url(user):
    return url_for(ROLE_HOME_ENDPOINTS.get(user.role.name, "auth.login"))


def role_required(*allowed_roles):
    """Allow a page only for the listed roles.

    Usage:
        @bp.get("/")
        @role_required(ROLE_ADMIN, ROLE_CASHIER)
        def home(): ...

    Not logged in -> sent to the login page.
    Logged in with the wrong role -> 403 Access denied.
    """
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated:
                return current_app.login_manager.unauthorized()
            if current_user.role.name not in allowed_roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator