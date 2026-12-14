"""Any signed-in staff member can change their own password."""
from flask import Blueprint, flash, redirect, render_template, url_for
from flask_login import current_user, login_required, login_user
from flask_wtf import FlaskForm
from wtforms import PasswordField

from ..extensions import db, limiter
from ..services import staff_service
from ..services.audit_service import log_action

bp = Blueprint("account", __name__, url_prefix="/staff")


class PasswordForm(FlaskForm):
    current_password = PasswordField("Current password")
    new_password = PasswordField("New password")
    confirm_password = PasswordField("Repeat the new password")


@bp.route("/password", methods=["GET", "POST"])
@login_required
@limiter.limit("10 per minute", methods=["POST"])
def password():
    form = PasswordForm()
    user = current_user._get_current_object()
    forced = bool(user.must_change_password)
    if form.validate_on_submit():
        error = staff_service.validate_new_password(
            user, form.current_password.data, form.new_password.data, form.confirm_password.data)
        if error:
            flash(error, "danger")
        else:
            user.set_password(form.new_password.data)
            user.must_change_password = False
            log_action("password_change", user.restaurant_id, user_id=user.id,
                       entity_type="user", entity_id=user.id, details={"forced": forced})
            db.session.commit()
            login_user(user)          # refresh THIS session; every other session ends
            flash("Your password was changed. Other devices have been signed out.", "success")
            return redirect(url_for("account.password"))
    return render_template("account/password.html", form=form,
                           min_length=staff_service.MIN_PASSWORD, forced=forced)