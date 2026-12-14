"""Staff login and logout pages."""
from urllib.parse import urlparse

from flask import (
    Blueprint, current_app, flash, redirect, render_template,
    request, session, url_for,
)
from flask_login import current_user, login_required, login_user, logout_user

from ..extensions import db, limiter
from ..models import utcnow
from ..services.audit_service import log_action
from ..services.auth_service import OUTCOME_DISABLED, OUTCOME_OK, authenticate
from .decorators import role_home_url
from .forms import LoginForm

bp = Blueprint("auth", __name__, url_prefix="/staff")


def is_safe_next(target):
    """Only allow redirects to a path on THIS site (blocks open redirects)."""
    if not target:
        return False
    parts = urlparse(target)
    return (
        not parts.scheme
        and not parts.netloc
        and target.startswith("/")
        and not target.startswith("//")
        and "\\" not in target
    )


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute; 40 per hour", methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect(role_home_url(current_user))

    form = LoginForm()
    if form.validate_on_submit():
        username = form.username.data.strip()
        user, outcome = authenticate(username, form.password.data)

        if outcome == OUTCOME_OK:
            session.clear()          # start a fresh session on login
            login_user(user)
            user.last_login_at = utcnow()
            log_action("login", user.restaurant_id, user_id=user.id,
                       entity_type="user", entity_id=user.id)
            db.session.commit()

            next_url = request.args.get("next")
            if not is_safe_next(next_url):
                next_url = role_home_url(user)
            return redirect(next_url)

        # ---- Login failed ----
        if user is not None:
            log_action("login_failed", user.restaurant_id, user_id=user.id,
                       entity_type="user", entity_id=user.id,
                       details={"reason": outcome})
            db.session.commit()
        current_app.logger.warning(
            "Failed staff login for %r from %s (%s)",
            username, request.remote_addr, outcome,
        )

        if outcome == OUTCOME_DISABLED:
            flash("This account has been disabled. Please contact your administrator.", "danger")
        else:
            # Same message for unknown user and wrong password, on purpose.
            flash("Invalid username or password.", "danger")

    return render_template("auth/login.html", form=form)


@bp.post("/logout")
@login_required
def logout():
    log_action("logout", current_user.restaurant_id, user_id=current_user.id,
               entity_type="user", entity_id=current_user.id)
    db.session.commit()
    logout_user()
    session.clear()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))