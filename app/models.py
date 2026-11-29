"""ORM models.

Every business table carries the platform-wide audit columns required by the
project conventions: id (UUID), org_id, site_id, created_at, created_by,
updated_at, deleted_at (soft delete). Money is stored as integer cents.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.clock import utcnow
from app.db import Base


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CourseSession(TimestampMixin, Base):
    """A calendar occurrence of a course inside an academy org."""

    __tablename__ = "academy_course_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    course_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    course_code: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Free-cancellation window, expressed in hours before start_at. 0 means the
    # entitlement stays refundable until the session actually starts.
    cancel_deadline_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=48)

    enrollments: Mapped[list[Enrollment]] = relationship(back_populates="session")


class Enrollment(TimestampMixin, Base):
    """A member registration for one course session.

    Lifecycle: active -> cancelled.  A registration that waits for an admin
    decision lives in status pending_review while its deducted entitlement is
    still held by the platform.
    """

    __tablename__ = "academy_enrollments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    member_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    # Mirrors the token subject so the ownership filter stays a single indexed
    # comparison instead of a join against the member profile table.
    member_openid: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("academy_course_sessions.id"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    seat_no: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Entitlement bookkeeping (amounts in integer cents).
    entitlement_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    entitlement_amount_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    entitlement_charged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    entitlement_refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Academy-side study record, kept in sync with the activity module.
    study_record_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    # Activity-module registration handle; the academy module never owns it.
    activity_registration_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)

    session: Mapped[CourseSession] = relationship(back_populates="enrollments")

    __table_args__ = (
        UniqueConstraint("session_id", "member_openid", "deleted_at", name="uq_enrollment_member_session"),
        Index("ix_enrollment_status_session", "status", "session_id"),
    )


class EntitlementTransaction(Base):
    """Append-only ledger row for every entitlement movement.

    One row is written per effective movement: the initial charge when the
    member registers, and the refund when a cancellation actually returns the
    entitlement. A late cancellation (after the free window) deliberately
    writes nothing here, which is the behaviour the acceptance tests pin down.
    """

    __tablename__ = "academy_entitlement_transactions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    member_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    enrollment_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    direction: Mapped[str] = mapped_column(String(10), nullable=False)  # debit | credit
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # Provenance tag: cancel / pending_review_withdraw / admin / system.
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    memo: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)

    __table_args__ = (Index("ix_entitlement_tx_enrollment_reason", "enrollment_id", "reason"),)


class ActivityOutbox(Base):
    """Outbox of calls owed to the activity module.

    The activity module is the system of record for event registrations and
    seat allocation. It is not reachable from this service yet, so every
    cancellation queues an outbox row and a worker drains the queue; see
    app/services/activity.py for the swap-in point.
    """

    __tablename__ = "academy_activity_outbox"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    enrollment_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
