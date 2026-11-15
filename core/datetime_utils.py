"""
Datetime Utilities
==================
Centralized timezone-aware UTC handling.

``utcnow()`` replaces the deprecated ``datetime.utcnow()``.

``UTCDateTime`` is the column type every model uses for timestamps. The
database column itself stays a plain ``TIMESTAMP WITHOUT TIME ZONE`` holding
UTC (so no schema change is needed), but values are always *timezone-aware*
on the Python side. That removes a whole class of bugs where a naive value
read back from the DB is compared against an aware ``utcnow()`` and raises
``TypeError``, and it makes API responses carry an explicit UTC offset so
clients do not misread them as local time.
"""

from datetime import datetime, timezone

from sqlalchemy import DateTime
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    """Return the current UTC time as a timezone-aware datetime."""
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` as an aware UTC datetime (naive values are assumed UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Stores naive UTC in the database, returns aware UTC datetimes to Python."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return ensure_utc(value).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return ensure_utc(value)
