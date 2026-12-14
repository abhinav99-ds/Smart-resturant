"""Admin pages for tables and QR codes."""
import re

from flask import (
    Blueprint, abort, flash, redirect, render_template, request,
    send_file, url_for,
)
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from ..auth.decorators import role_required
from ..extensions import db
from ..models import ROLE_ADMIN
from ..services import qr_service, table_service
from ..services.audit_service import log_action
from .table_forms import TableForm

bp = Blueprint("tables", __name__, url_prefix="/admin/tables")


def _table_or_404(table_id):
    """Fetch a table of THIS restaurant, or show a 404 page."""
    table = table_service.get_table(current_user.restaurant_id, table_id)
    if table is None:
        abort(404)
    return table


def _download_name(table):
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", table.table_number).strip("-")
    return f"table-{safe}-qr.png"


@bp.route("/", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def index():
    restaurant_id = current_user.restaurant_id
    form = TableForm()

    if form.validate_on_submit():
        try:
            table = table_service.create_table(restaurant_id, form.table_number.data)
            log_action("table_create", restaurant_id, user_id=current_user.id,
                       entity_type="table", entity_id=table.id,
                       details={"table_number": table.table_number})
            db.session.commit()
            flash(f"Table {table.table_number} added.", "success")
            return redirect(url_for("tables.index"))
        except table_service.TableError as error:
            db.session.rollback()
            flash(str(error), "danger")
        except IntegrityError:  # two admins adding the same number at once
            db.session.rollback()
            flash("That table already exists.", "danger")

    return render_template(
        "admin/tables.html",
        active_page="tables",
        form=form,
        tables=table_service.list_tables(restaurant_id),
        in_use=table_service.open_sessions_by_table(restaurant_id),
        base_url=qr_service.base_url(),
        base_url_is_local=qr_service.base_url_is_local(),
    )


@bp.get("/print")
@role_required(ROLE_ADMIN)
def print_sheet():
    """A printable sheet: one table (?table=ID) or every active table."""
    table_id = request.args.get("table", type=int)
    if table_id:
        tables = [_table_or_404(table_id)]
    else:
        tables = [t for t in table_service.list_tables(current_user.restaurant_id)
                  if t.is_active]
    return render_template("admin/qr_print.html", tables=tables,
                           restaurant=current_user.restaurant)


@bp.get("/<int:table_id>")
@role_required(ROLE_ADMIN)
def detail(table_id):
    table = _table_or_404(table_id)
    return render_template(
        "admin/table_detail.html",
        active_page="tables",
        table=table,
        link=qr_service.table_url(table),
        open_status=table_service.open_session_status(table),
        sessions=table_service.list_sessions(table),
        base_url_is_local=qr_service.base_url_is_local(),
        base_url=qr_service.base_url(),
    )


@bp.get("/<int:table_id>/qr.png")
@role_required(ROLE_ADMIN)
def qr_png(table_id):
    table = _table_or_404(table_id)
    buffer = qr_service.make_qr_png(qr_service.table_url(table))
    return send_file(
        buffer,
        mimetype="image/png",
        as_attachment=request.args.get("download") == "1",
        download_name=_download_name(table),
    )


@bp.route("/<int:table_id>/edit", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def edit(table_id):
    table = _table_or_404(table_id)
    form = TableForm(obj=table)

    if form.validate_on_submit():
        try:
            old = table_service.rename_table(table, form.table_number.data)
            log_action("table_rename", table.restaurant_id, user_id=current_user.id,
                       entity_type="table", entity_id=table.id,
                       details={"old": old, "new": table.table_number})
            db.session.commit()
            flash("Table renamed. Its QR code did not change.", "success")
            return redirect(url_for("tables.detail", table_id=table.id))
        except table_service.TableError as error:
            db.session.rollback()
            flash(str(error), "danger")
        except IntegrityError:
            db.session.rollback()
            flash("That table already exists.", "danger")

    return render_template("admin/table_edit.html", active_page="tables",
                           form=form, table=table)


@bp.post("/<int:table_id>/toggle")
@role_required(ROLE_ADMIN)
def toggle(table_id):
    table = _table_or_404(table_id)
    try:
        now_active = table_service.toggle_table(table)
    except table_service.TableError as error:
        flash(str(error), "danger")
        return redirect(url_for("tables.index"))
    log_action("table_activate" if now_active else "table_deactivate",
               table.restaurant_id, user_id=current_user.id,
               entity_type="table", entity_id=table.id,
               details={"table_number": table.table_number})
    db.session.commit()
    flash(f"Table {table.table_number} is now {'active' if now_active else 'inactive'}.",
          "success")
    return redirect(url_for("tables.index"))


@bp.post("/<int:table_id>/regenerate")
@role_required(ROLE_ADMIN)
def regenerate(table_id):
    table = _table_or_404(table_id)
    table_service.regenerate_qr(table)
    # The token itself is a secret, so it is never written to the audit log.
    log_action("table_qr_regenerate", table.restaurant_id, user_id=current_user.id,
               entity_type="table", entity_id=table.id,
               details={"table_number": table.table_number})
    db.session.commit()
    flash(f"New QR code created for Table {table.table_number}. "
          "Print it and replace the old one. The old code no longer works.", "success")
    return redirect(url_for("tables.detail", table_id=table.id))


@bp.post("/<int:table_id>/delete")
@role_required(ROLE_ADMIN)
def delete(table_id):
    table = _table_or_404(table_id)
    number = table.table_number
    try:
        table_service.delete_table(table)
        log_action("table_delete", table.restaurant_id, user_id=current_user.id,
                   entity_type="table", entity_id=table_id,
                   details={"table_number": number})
        db.session.commit()
        flash(f"Table {number} deleted.", "success")
    except table_service.TableError as error:
        db.session.rollback()
        flash(str(error), "danger")
    return redirect(url_for("tables.index"))