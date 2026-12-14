"""Maintenance commands, run with:  python -m flask --app run <command>"""
from datetime import timedelta
import re

import click
from flask.cli import with_appcontext
from sqlalchemy.exc import IntegrityError

from .extensions import db
from .models import (
    AccessLog, Restaurant, RestaurantSettings, StaffRole, User,
    ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN, utcnow,
)
from .services import staff_service
from .services.audit_service import log_action


def purge_access_logs(days):
    """Delete access-check rows (they hold IP addresses) older than `days`. Returns the count."""
    cutoff = (utcnow() - timedelta(days=days)).replace(tzinfo=None)
    result = db.session.execute(db.delete(AccessLog).where(AccessLog.created_at < cutoff))
    db.session.commit()
    return result.rowcount


@click.command("purge-logs")
@click.option("--days", default=90, show_default=True, type=click.IntRange(7, 3650),
              help="Keep this many days of access logs.")
@with_appcontext
def purge_logs_command(days):
    removed = purge_access_logs(days)
    click.echo(f"Removed {removed} access log row(s) older than {days} days.")


@click.command("reset-password")
@click.option("--username", required=True, help="The staff username.")
@click.option("--restaurant", "slug", default=None,
              help="Restaurant slug, needed only if several restaurants share the username.")
@with_appcontext
def reset_password_command(username, slug):
    """Recovery for a locked-out account: new one-time password, account re-enabled."""
    query = (db.select(User).join(Restaurant, Restaurant.id == User.restaurant_id)
             .where(User.username == username.strip().lower()))
    if slug:
        query = query.where(Restaurant.slug == slug)
    users = db.session.scalars(query).all()
    if not users:
        raise click.ClickException("No staff member with that username was found.")
    if len(users) > 1:
        raise click.ClickException("More than one restaurant has this username. Add --restaurant <slug>.")
    user = users[0]
    password = staff_service.temp_password()
    user.set_password(password)
    user.is_active = True
    user.must_change_password = True
    log_action("cli_password_reset", user.restaurant_id, entity_type="user",
               entity_id=user.id, details={"username": user.username})
    db.session.commit()
    click.echo(f"Account '{user.username}' is active again.")
    click.echo(f"New one-time password: {password}")
    click.echo("It must be changed at the first sign-in. This is the only time it is shown.")


@click.command("create-admin")
@click.option("--restaurant-name", required=True, help="The restaurant's display name.")
@click.option("--slug", required=True, help="A unique lowercase URL slug, e.g. my-cafe.")
@click.option("--full-name", required=True, help="The administrator's full name.")
@click.option("--username", required=True, help="The administrator's sign-in username.")
@with_appcontext
def create_admin_command(restaurant_name, slug, full_name, username):
    """Create the first restaurant and administrator in an empty database."""
    if db.session.scalar(db.select(Restaurant.id).limit(1)) is not None:
        raise click.ClickException(
            "This command only works before any restaurant has been created."
        )

    restaurant_name = " ".join(restaurant_name.split())
    if not 2 <= len(restaurant_name) <= 120:
        raise click.ClickException("Restaurant name must be 2 to 120 characters.")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or len(slug) > 60:
        raise click.ClickException("Slug must be lowercase letters/numbers separated by hyphens.")

    try:
        full_name = staff_service.clean_full_name(full_name)
    except staff_service.StaffError as exc:
        raise click.ClickException(exc.message) from exc
    username = (username or "").strip().lower()
    if not staff_service.USERNAME.fullmatch(username):
        raise click.ClickException(
            "Username must be 3 to 50 characters: lowercase letters, numbers, "
            "dots, dashes or underscores."
        )

    password = click.prompt("Administrator password", hide_input=True,
                            confirmation_prompt=True)
    if not staff_service.MIN_PASSWORD <= len(password) <= staff_service.MAX_PASSWORD:
        raise click.ClickException(
            f"Password must be {staff_service.MIN_PASSWORD} to "
            f"{staff_service.MAX_PASSWORD} characters."
        )
    if password.lower() == username:
        raise click.ClickException("Password cannot be the username.")

    role_descriptions = {
        ROLE_ADMIN: "Full access to restaurant operations",
        ROLE_CASHIER: "Orders, billing and payments",
        ROLE_KITCHEN: "View and update order preparation status",
    }
    roles = {}
    for role_name, description in role_descriptions.items():
        role = db.session.scalar(db.select(StaffRole).where(StaffRole.name == role_name))
        if role is None:
            role = StaffRole(name=role_name, description=description)
            db.session.add(role)
        roles[role_name] = role

    restaurant = Restaurant(name=restaurant_name, slug=slug)
    restaurant.settings = RestaurantSettings()
    db.session.add(restaurant)
    db.session.flush()

    administrator = User(
        restaurant_id=restaurant.id,
        role_id=roles[ROLE_ADMIN].id,
        full_name=full_name,
        username=username,
    )
    administrator.set_password(password)
    db.session.add(administrator)

    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise click.ClickException(
            "Could not create the administrator. Check the restaurant slug and username."
        ) from exc

    click.echo(f"Created the first administrator for '{restaurant.name}'.")