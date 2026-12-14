"""Admin pages for location and ordering settings."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..auth.decorators import role_required
from ..extensions import db
from ..models import ROLE_ADMIN
from ..services import pin_service, settings_service
from ..services.audit_service import log_action
from ..utils.network import ip_kind
from .settings_forms import LocationSettingsForm

bp = Blueprint("settings", __name__, url_prefix="/admin/settings")


@bp.route("/location", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def location():
    restaurant_id = current_user.restaurant_id
    settings = settings_service.get_settings(restaurant_id)
    form = LocationSettingsForm(obj=settings)

    if request.method == "GET":
        form.registered_ips.data = "\n".join(settings.registered_ips or [])

    if form.validate_on_submit():
        try:
            changes = settings_service.update_location(
                settings,
                latitude=form.latitude.data,
                longitude=form.longitude.data,
                gps_radius_m=form.gps_radius_m.data,
                max_gps_accuracy_m=form.max_gps_accuracy_m.data,
                ip_text=form.registered_ips.data,
                order_grant_minutes=form.order_grant_minutes.data,
                ordering_enabled=form.ordering_enabled.data,
                daily_pin_enabled=form.daily_pin_enabled.data,
                pin_valid_hours=form.pin_valid_hours.data,
            )
            # The PIN secret is never part of `changes`, so it can never reach the log.
            log_action("settings_location_update", restaurant_id, user_id=current_user.id,
                       entity_type="settings", entity_id=settings.id, details=changes)
            db.session.commit()
            flash("Location and ordering settings saved.", "success")
            return redirect(url_for("settings.location"))
        except settings_service.SettingsError as error:
            db.session.rollback()
            flash(str(error), "danger")

    your_ip = request.remote_addr or ""
    pin = pin_expires = None
    if settings.daily_pin_enabled:
        pin = pin_service.current_pin(settings, restaurant_id)
        pin_expires = pin_service.pin_expires_at(settings)

    return render_template(
        "admin/settings_location.html",
        active_page="settings",
        form=form,
        settings=settings,
        your_ip=your_ip,
        your_ip_kind=ip_kind(your_ip),
        pin=pin,
        pin_expires=pin_expires,
    )


@bp.post("/add-my-ip")
@role_required(ROLE_ADMIN)
def add_my_ip():
    restaurant_id = current_user.restaurant_id
    settings = settings_service.get_settings(restaurant_id)
    try:
        ip, added = settings_service.add_current_ip(settings, request.remote_addr or "")
    except (settings_service.SettingsError, ValueError) as error:
        db.session.rollback()
        flash(str(error) or "Could not read your address.", "danger")
        return redirect(url_for("settings.location"))

    if added:
        log_action("settings_ip_add", restaurant_id, user_id=current_user.id,
                   entity_type="settings", entity_id=settings.id, details={"ip": ip})
        db.session.commit()
        flash(f"{ip} was added to the cafe Wi-Fi addresses.", "success")
    else:
        flash(f"{ip} is already in the list.", "info")
    return redirect(url_for("settings.location"))