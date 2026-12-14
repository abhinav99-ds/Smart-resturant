"""Audit log: a permanent record of important staff actions."""
from flask import has_request_context, request

from ..extensions import db
from ..models import AuditLog


def log_action(action, restaurant_id, user_id=None, entity_type=None,
               entity_id=None, details=None):
    """Add an audit row. The CALLER must commit the session."""
    db.session.add(AuditLog(
        restaurant_id=restaurant_id,
        user_id=user_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=details,
        ip_address=request.remote_addr if has_request_context() else None,
    ))