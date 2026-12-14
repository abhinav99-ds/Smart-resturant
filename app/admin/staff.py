"""Admin pages for staff accounts."""
from flask import Blueprint, abort, flash, redirect, render_template, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from sqlalchemy.exc import IntegrityError
from wtforms import SelectField, StringField
from wtforms.validators import DataRequired, Length

from ..auth.decorators import role_required
from ..extensions import db
from ..models import ROLE_ADMIN
from ..services import staff_service
from ..services.audit_service import log_action
from ..services.staff_service import ROLE_CHOICES, StaffError

bp = Blueprint("staff", __name__, url_prefix="/admin/staff")


class CreateStaffForm(FlaskForm):
    full_name = StringField("Full name", validators=[DataRequired("Enter a name."), Length(max=100)])
    username = StringField("Username", validators=[DataRequired("Enter a username."), Length(max=50)])
    role = SelectField("Role", choices=ROLE_CHOICES)


class EditStaffForm(FlaskForm):
    full_name = StringField("Full name", validators=[DataRequired("Enter a name."), Length(max=100)])
    role = SelectField("Role", choices=ROLE_CHOICES)


def _user_or_404(user_id):
    user = staff_service.get_user(current_user.restaurant_id, user_id)
    if user is None:
        abort(404)
    return user


def _actor():
    return current_user._get_current_object()


def _credentials(user, password, heading):
    """Show a one-time password directly (no redirect, so it is never kept in a cookie)."""
    return render_template("admin/staff_credentials.html", active_page="staff",
                           user=user, password=password, heading=heading)


@bp.route("/", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def index():
    rid = current_user.restaurant_id
    form = CreateStaffForm()
    if form.validate_on_submit():
        try:
            user, password = staff_service.create_user(
                rid, form.full_name.data, form.username.data, form.role.data)
            log_action("user_create", rid, user_id=current_user.id, entity_type="user",
                       entity_id=user.id, details={"username": user.username, "role": form.role.data})
            db.session.commit()
            return _credentials(user, password, "Account created")
        except StaffError as error:
            db.session.rollback()
            flash(error.message, "danger")
        except IntegrityError:
            db.session.rollback()
            flash("That username is already used.", "danger")
    return render_template("admin/staff.html", active_page="staff", form=form,
                           staff=staff_service.list_staff(rid), me=current_user.id)


@bp.route("/<int:user_id>/edit", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def edit(user_id):
    user = _user_or_404(user_id)
    form = EditStaffForm()
    if form.validate_on_submit():
        try:
            changes = staff_service.update_user(user, _actor(), form.full_name.data, form.role.data)
            log_action("user_update", user.restaurant_id, user_id=current_user.id,
                       entity_type="user", entity_id=user.id, details=changes)
            db.session.commit()
            flash("Staff member updated.", "success")
            return redirect(url_for("staff.index"))
        except StaffError as error:
            db.session.rollback()
            flash(error.message, "danger")
    else:
        if not form.is_submitted():
            form.full_name.data = user.full_name
            form.role.data = user.role.name
    return render_template("admin/staff_edit.html", active_page="staff", form=form, user=user)


@bp.post("/<int:user_id>/toggle")
@role_required(ROLE_ADMIN)
def toggle(user_id):
    user = _user_or_404(user_id)
    want_active = not user.is_active
    try:
        staff_service.set_active(user, _actor(), want_active)
    except StaffError as error:
        db.session.rollback()
        flash(error.message, "danger")
        return redirect(url_for("staff.index"))
    log_action("user_enable" if want_active else "user_disable", user.restaurant_id,
               user_id=current_user.id, entity_type="user", entity_id=user.id,
               details={"username": user.username})
    db.session.commit()
    flash(f"{user.full_name} is now {'active' if want_active else 'disabled'}.", "success")
    return redirect(url_for("staff.index"))


@bp.post("/<int:user_id>/reset-password")
@role_required(ROLE_ADMIN)
def reset_password(user_id):
    user = _user_or_404(user_id)
    try:
        password = staff_service.reset_password(user, _actor())
    except StaffError as error:
        db.session.rollback()
        flash(error.message, "danger")
        return redirect(url_for("staff.index"))
    log_action("user_password_reset", user.restaurant_id, user_id=current_user.id,
               entity_type="user", entity_id=user.id, details={"username": user.username})
    db.session.commit()
    return _credentials(user, password, "Password reset")