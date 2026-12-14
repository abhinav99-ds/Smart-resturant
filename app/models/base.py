"""Shared building blocks for all models."""
from datetime import datetime, timezone

from ..extensions import db


def utcnow():
    """Current time in UTC. Used as the default for timestamp columns."""
    return datetime.now(timezone.utc)


class TimestampMixin:
    """Adds created_at and updated_at to any model that includes it."""

    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)