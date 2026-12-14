"""Table sessions: one open session per table, shared by everyone seated there."""
from ..extensions import db
from ..models import OPEN_SESSION_STATUSES, TableSession


def find_open_session(table_id):
    """The table's current session, or None if the table is free."""
    return db.session.scalar(
        db.select(TableSession).where(
            TableSession.table_id == table_id,
            TableSession.session_status.in_(OPEN_SESSION_STATUSES),
        )
    )


def get_or_create_session(restaurant_id, table_id, verification_method):
    """Returns (session, created).

    If two phones create the first session at the same instant, the database's
    one-open-session-per-table rule rejects the second one with IntegrityError.
    The caller (order_service) rolls back and tries again, and the retry finds
    the session that won.
    """
    session = find_open_session(table_id)
    if session is not None:
        return session, False
    session = TableSession(
        restaurant_id=restaurant_id,
        table_id=table_id,
        access_verified=True,
        verification_method=verification_method,
    )
    db.session.add(session)
    db.session.flush()   # this is where the database rule is enforced
    return session, True