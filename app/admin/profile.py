"""Admin page for the restaurant profile."""
from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from flask_wtf.file import FileAllowed, FileField
from wtforms import BooleanField, StringField
from wtforms.validators import DataRequired, Length

from ..auth.decorators import role_required
from ..extensions import db
from ..models import ROLE_ADMIN
from ..services import restaurant_service, settings_service
from ..services.audit_service import log_action
from ..services.restaurant_service import ProfileError
from ..utils.uploads import UploadError, delete_image, save_menu_image

bp = Blueprint("profile", __name__, url_prefix="/admin/restaurant")


class ProfileForm(FlaskForm):
    name = StringField("Restaurant name", validators=[DataRequired("Enter the name."), Length(max=120)])
    address = StringField("Address", validators=[Length(max=255)])
    phone = StringField("Phone number", validators=[Length(max=30)])
    currency = StringField("Currency code", validators=[DataRequired("Enter a currency code."), Length(max=3)])
    tax_percent = StringField("Tax (%)", validators=[DataRequired("Enter a tax percentage.")])
    service_percent = StringField("Service charge (%)", validators=[DataRequired("Enter 0 if none.")])
    logo = FileField("Logo", validators=[FileAllowed(["jpg", "jpeg", "png", "webp"],
                                                     "Upload a JPG, PNG or WebP image.")])
    remove_logo = BooleanField("Remove the current logo")


@bp.route("/", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def edit():
    restaurant = current_user.restaurant
    settings = settings_service.get_settings(restaurant.id)
    form = ProfileForm()

    if request.method == "GET":
        form.name.data = restaurant.name
        form.address.data = restaurant.address or ""
        form.phone.data = restaurant.phone or ""
        form.currency.data = settings.currency_code
        form.tax_percent.data = restaurant_service.bp_to_input(settings.tax_bp)
        form.service_percent.data = restaurant_service.bp_to_input(settings.service_charge_bp)

    if form.validate_on_submit():
        root = current_app.config["UPLOAD_FOLDER"]
        old_logo, new_logo, to_delete = restaurant.logo_path, None, None
        try:
            changes = restaurant_service.update_profile(
                restaurant, settings, name=form.name.data, address=form.address.data,
                phone=form.phone.data, currency=form.currency.data,
                tax_raw=form.tax_percent.data, service_raw=form.service_percent.data)
            if form.logo.data and getattr(form.logo.data, "filename", ""):
                new_logo = save_menu_image(form.logo.data, root, "logo", 600)
                restaurant.logo_path = new_logo
                to_delete = old_logo
                changes["logo"] = "replaced"
            elif form.remove_logo.data and old_logo:
                restaurant.logo_path = None
                to_delete = old_logo
                changes["logo"] = "removed"
            log_action("restaurant_profile_update", restaurant.id, user_id=current_user.id,
                       entity_type="restaurant", entity_id=restaurant.id, details=changes)
            db.session.commit()
        except (ProfileError, UploadError) as error:
            db.session.rollback()
            delete_image(new_logo, root)
            flash(error.message if isinstance(error, ProfileError) else str(error), "danger")
        except Exception:
            db.session.rollback()
            delete_image(new_logo, root)
            raise
        else:
            delete_image(to_delete, root)          # only after a successful save
            flash("Restaurant profile saved. New tax rates apply to bills finalised from now on.",
                  "success")
            return redirect(url_for("profile.edit"))

    return render_template("admin/profile.html", active_page="profile", form=form,
                           restaurant=restaurant)