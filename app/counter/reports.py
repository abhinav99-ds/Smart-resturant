"""The reports page and Excel downloads (admin and cashier)."""
from flask import (
    Blueprint, abort, flash, redirect, render_template, request, send_file, url_for,
)
from flask_login import current_user

from ..auth.decorators import role_required
from ..extensions import db, limiter
from ..models import ROLE_ADMIN, ROLE_CASHIER, User
from ..services import report_service
from ..services.report_service import ReportError
from ..utils.timefmt import nepal_today

bp = Blueprint("reports", __name__, url_prefix="/counter/reports")

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _is_admin():
    return current_user.role.name == ROLE_ADMIN


def _log_or_404(export_id):
    log = report_service.get_export(current_user.restaurant_id, export_id)
    if log is None:
        abort(404)
    if log.report_type == "all" and not _is_admin():
        abort(403)
    return log


def _deliver(log):
    """Send the file for a finished export, or explain the failure."""
    if log.status != "success":
        flash("The export did not finish. Your records are safe. "
              "Use Retry in the history below.", "danger")
        return redirect(url_for("reports.index"))
    path = report_service.stored_file(log)
    if path is None:
        flash("The file could not be found. Please try the export again.", "danger")
        return redirect(url_for("reports.index"))
    return send_file(path, mimetype=XLSX, as_attachment=True, max_age=0,
                     download_name=report_service.download_name(current_user.restaurant, log))


@bp.get("/")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def index():
    history = report_service.recent_exports(current_user.restaurant_id, _is_admin())
    user_ids = {h.requested_by_user_id for h in history if h.requested_by_user_id}
    names = {}
    if user_ids:
        names = {u.id: u.full_name for u in db.session.scalars(
            db.select(User).where(User.id.in_(user_ids)))}
    return render_template(
        "counter/reports.html",
        active_page="reports",
        today=nepal_today().isoformat(),
        is_admin=_is_admin(),
        history=history,
        names=names,
    )


@bp.post("/export")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
@limiter.limit("10 per minute")
def export():
    try:
        report_type, start, end = report_service.resolve_period(
            request.form.get("report_type"), request.form.get("date"), current_user.role.name)
    except ReportError as error:
        if error.status == 403:
            abort(403)
        flash(error.message, "danger")
        return redirect(url_for("reports.index"))
    log = report_service.run_export(
        current_user.restaurant, current_user._get_current_object(), report_type, start, end)
    return _deliver(log)


@bp.get("/<int:export_id>/download")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
def download(export_id):
    log = _log_or_404(export_id)
    if log.status != "success":
        flash("That export did not finish, so there is no file. Use Retry.", "danger")
        return redirect(url_for("reports.index"))
    if report_service.stored_file(log) is None:
        # The saved file is gone: rebuild the same period from the database.
        log = report_service.run_export(
            current_user.restaurant, current_user._get_current_object(),
            log.report_type, log.period_start, log.period_end)
    return _deliver(log)


@bp.post("/<int:export_id>/retry")
@role_required(ROLE_ADMIN, ROLE_CASHIER)
@limiter.limit("10 per minute")
def retry(export_id):
    log = _log_or_404(export_id)
    if log.status != "failed":
        flash("Only a failed export can be retried.", "info")
        return redirect(url_for("reports.index"))
    new_log = report_service.run_export(
        current_user.restaurant, current_user._get_current_object(),
        log.report_type, log.period_start, log.period_end)
    return _deliver(new_log)