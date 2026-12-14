"""Staff authentication logic (kept out of the route so it is easy to test)."""
from werkzeug.security import check_password_hash, generate_password_hash

from ..extensions import db
from ..models import User

OUTCOME_OK = "ok"
OUTCOME_BAD_PASSWORD = "bad_password"
OUTCOME_UNKNOWN_USER = "unknown_user"
OUTCOME_DISABLED = "disabled"

# A throwaway hash. If the username does not exist we still check the password
# against this, so "unknown user" and "wrong password" take the same time.
_DUMMY_HASH = generate_password_hash("not-a-real-password")


def authenticate(username, password):
    """Check a username and password.

    Returns (user, outcome). `user` is None only for an unknown username.
    The caller must log the user in ONLY when outcome == OUTCOME_OK.
    """
    candidates = db.session.scalars(
        db.select(User).filter_by(username=username)
    ).all()

    if not candidates:
        check_password_hash(_DUMMY_HASH, password)
        return None, OUTCOME_UNKNOWN_USER

    for user in candidates:
        if user.check_password(password):
            if user.is_active and user.restaurant.is_active:
                return user, OUTCOME_OK
            return user, OUTCOME_DISABLED

    return candidates[0], OUTCOME_BAD_PASSWORD