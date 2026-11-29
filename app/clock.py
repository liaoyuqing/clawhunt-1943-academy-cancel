"""Injectable clock so deadline behaviour is testable without sleeping."""

from __future__ import annotations

from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)


def get_now() -> datetime:
    """FastAPI dependency; override it in tests."""
    return utcnow()


def as_utc(value: datetime) -> datetime:
    """Normalise datetimes read back from engines that drop tzinfo (SQLite)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
