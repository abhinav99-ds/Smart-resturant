"""Staff accounts: create, edit, disable, reset passwords, change your own password."""
import re
import secrets

from sqlalchemy import func
from sqlalchemy.orm import joinedload

from ..extensions import db
from ..models import ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN, StaffRole, User

USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{2,49}")
ROLE_CHOICES = [(ROLE_ADMIN, "Administrator"), (ROLE_CASHIER, "Cashier"), (ROLE_KITCHEN, "Kitchen")]
MIN_PASSWORD = 10
MAX_PASSWORD = 128


class StaffError(Exception):
    """A rule was broken. The message is safe to show to the admin."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def list_staff(restaurant_id):
    return db.session.scalars(
        db.select(User).options(joinedload(User.role))
        .where(User.restaurant_id == restaurant_id)
        .order_by(User.is_active.desc(), User.full_name)).all()


def get_user(restaurant_id, user_id):
    """The user ONLY if they belong to this restaurant, else None."""
    return db.session.scalar(
        db.select(User).where(User.id == user_id, User.restaurant_id == restaurant_id))


def _role(name):
    return db.session.scalar(db.select(StaffRole).where(StaffRole.name == name))


def active_admin_count(restaurant_id, exclude_id=None):
    query = (db.select(func.count()).select_from(User).join(StaffRole, User.role_id == StaffRole.id)
             .where(User.restaurant_id == restaurant_id, User.is_active.is_(True),
                    StaffRole.name == ROLE_ADMIN))
    if exclude_id is not None:
        query = query.where(User.id != exclude_id)
    return db.session.scalar(query) or 0


def clean_full_name(raw):
    name = " ".join(raw.split()) if isinstance(raw, str) else ""
    if len(name) < 2 or len(name) > 100:
        raise StaffError("Enter a full name of 2 to 100 characters.")
    if any(ord(ch) < 32 for ch in name):
        raise StaffError("The name contains characters that are not allowed.")
    return name


def temp_password():
    return secrets.token_urlsafe(9)          # 12 characters


def create_user(restaurant_id, raw_name, raw_username, role_name):
    """Returns (user, one_time_password). The CALLER must commit."""
    name = clean_full_name(raw_name)
    username = (raw_username or "").strip().lower()
    if not USERNAME.fullmatch(username):
        raise StaffError("Username must be 3 to 50 characters: lowercase letters, numbers, "
                         "dots, dashes or underscores, starting with a letter or number.")
    role = _role(role_name)
    if role is None:
        raise StaffError("Choose a role.")
    taken = db.session.scalar(db.select(User.id).where(
        User.restaurant_id == restaurant_id, User.username == username))
    if taken is not None:
        raise StaffError(f'The username "{username}" is already used.')
    password = temp_password()
    user = User(restaurant_id=restaurant_id, role_id=role.id, full_name=name,
                username=username, must_change_password=True)
    user.set_password(password)
    db.session.add(user)
    db.session.flush()
    return user, password


def update_user(user, actor, raw_name, role_name):
    """Change name and role. Returns what changed (for the audit log)."""
    name = clean_full_name(raw_name)
    role = _role(role_name)
    if role is None:
        raise StaffError("Choose a role.")
    changes = {}
    if role.name != user.role.name:
        if user.id == actor.id:
            raise StaffError("You cannot change your own role.")
        if (user.role.name == ROLE_ADMIN and user.is_active
                and active_admin_count(user.restaurant_id, exclude_id=user.id) == 0):
            raise StaffError("There must always be at least one active administrator.")
        changes["role"] = {"old": user.role.name, "new": role.name}
        user.role_id = role.id
    if name != user.full_name:
        changes["full_name"] = {"old": user.full_name, "new": name}
        user.full_name = name
    return changes


def set_active(user, actor, active):
    if not active:
        if user.id == actor.id:
            raise StaffError("You cannot disable your own account.")
        if (user.role.name == ROLE_ADMIN and user.is_active
                and active_admin_count(user.restaurant_id, exclude_id=user.id) == 0):
            raise StaffError("There must always be at least one active administrator.")
    user.is_active = active


def reset_password(user, actor):
    """Give the person a new one-time password. Returns it. The CALLER must commit."""
    if user.id == actor.id:
        raise StaffError("To change your own password, use the Password button at the top.")
    password = temp_password()
    user.set_password(password)
    user.must_change_password = True
    return password


def validate_new_password(user, current, new, confirm):
    """Returns an error message, or None if the new password is acceptable."""
    if not user.check_password(current or ""):
        return "Your current password is not correct."
    if not isinstance(new, str) or not MIN_PASSWORD <= len(new) <= MAX_PASSWORD:
        return f"The new password must be {MIN_PASSWORD} to {MAX_PASSWORD} characters."
    if new != confirm:
        return "The two new passwords do not match."
    if new == current:
        return "The new password must be different from the current one."
    if new.lower() == user.username.lower():
        return "The password cannot be your username."
    return None