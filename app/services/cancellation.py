"""Cancellation domain service for academy enrollments.

Business rules (see README, section "Cancellation rules"):

1. A cancellation requested strictly before the free-cancellation deadline
   (session.start_at minus session.cancel_deadline_hours) cancels the
   registration, releases the seat through the activity module, refunds the
   deducted entitlement with reason "cancel" and flips the study record to
   cancelled.
2. A cancellation requested between the deadline and session.start_at is still
   honoured so the seat is released, but nothing is refunded: the response
   carries entitlement_refunded=false plus the notice text required by the
   product spec.
3. A cancellation requested at or after session.start_at is refused with 409
   (the session has started, or already ended).
4. A registration in status pending_review never received an approval, so
   cancelling it withdraws the request and returns the entitlement that was
   deducted at registration time.
5. Cancelling an already cancelled registration is a no-op that replays the
   current state with HTTP 200 and writes no second ledger row.
6. A registration owned by another member, another org, or soft-deleted is
   reported as 404 - never as 403 - so the endpoint does not confirm the
   existence of somebody else's id.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import as_utc
from app.models import CourseSession, Enrollment, EntitlementTransaction
from app.services.activity import ActivityClient, enqueue_outbox

FREE_WINDOW_CANCEL_MESSAGE = "已取消报名，权益已按原路退回"
LATE_CANCEL_MESSAGE = "已过免费取消时间，本次权益不退回"
IDEMPOTENT_MESSAGE = "报名已取消，无需重复操作"
PENDING_REVIEW_MESSAGE = "申请已撤回，已扣权益退回"

STATUS_CANCELLED = "cancelled"
STATUS_ACTIVE = "active"
STATUS_PENDING_REVIEW = "pending_review"


class EnrollmentNotFound(Exception):
    """The id does not belong to the caller (or does not exist)."""


class SessionNotCancellable(Exception):
    """The session already started or already ended."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class CancelOutcome:
    enrollment_id: uuid.UUID
    status: str
    entitlement_refunded: bool
    message: str
    cancel_deadline_at: datetime
    cancelled_at: datetime | None = None
    refund_amount_cents: int = 0
    refund_reason: str | None = None
    entitlement_transaction_id: uuid.UUID | None = None
    idempotent_replay: bool = False
    previous_status: str | None = None
    extra: dict = field(default_factory=dict)


def compute_cancel_deadline(session: CourseSession) -> datetime:
    """Free-cancellation deadline in UTC."""
    return as_utc(session.start_at) - timedelta(hours=int(session.cancel_deadline_hours or 0))


def _load_enrollment(db: Session, *, enrollment_id: uuid.UUID, principal) -> Enrollment:
    stmt = (
        select(Enrollment)
        .where(
            Enrollment.id == enrollment_id,
            Enrollment.org_id == principal.org_id,
            Enrollment.member_openid == principal.openid,
            Enrollment.deleted_at.is_(None),
        )
        # Row lock on PostgreSQL; SQLite ignores it, which is fine for the
        # single-writer test database.
        .with_for_update()
    )
    enrollment = db.execute(stmt).scalar_one_or_none()
    if enrollment is None:
        raise EnrollmentNotFound(str(enrollment_id))
    return enrollment


def _refund(
    db: Session,
    *,
    enrollment: Enrollment,
    amount_cents: int,
    memo: str,
    now: datetime,
    principal,
) -> EntitlementTransaction:
    tx = EntitlementTransaction(
        org_id=enrollment.org_id,
        member_id=enrollment.member_id,
        enrollment_id=enrollment.id,
        direction="credit",
        amount_cents=amount_cents,
        kind=enrollment.entitlement_kind or "course_seat",
        reason="cancel",
        memo=memo,
        created_at=now,
        created_by=principal.member_id,
    )
    db.add(tx)
    enrollment.entitlement_refunded_at = now
    db.flush()
    return tx


def cancel_enrollment(
    db: Session,
    *,
    enrollment_id: uuid.UUID,
    principal,
    activity: ActivityClient,
    now: datetime,
    reason: str = "cancel",
) -> CancelOutcome:
    """Cancel one enrollment owned by the principal.

    Raises EnrollmentNotFound (-> 404) or SessionNotCancellable (-> 409).
    """
    enrollment = _load_enrollment(db, enrollment_id=enrollment_id, principal=principal)
    session = db.get(CourseSession, enrollment.session_id)
    if session is None:  # pragma: no cover - FK enforced by the schema
        raise EnrollmentNotFound(str(enrollment_id))

    deadline = compute_cancel_deadline(session)
    start_at = as_utc(session.start_at)
    end_at = as_utc(session.end_at)

    # 5. Idempotent replay: the registration is already cancelled. Report the
    # current state and touch nothing, so a retried request cannot write a
    # second refund row.
    if enrollment.status == STATUS_CANCELLED:
        return CancelOutcome(
            enrollment_id=enrollment.id,
            status=enrollment.status,
            entitlement_refunded=enrollment.entitlement_refunded_at is not None,
            message=IDEMPOTENT_MESSAGE,
            cancel_deadline_at=deadline,
            cancelled_at=as_utc(enrollment.cancelled_at) if enrollment.cancelled_at else None,
            refund_amount_cents=0,
            refund_reason=None,
            entitlement_transaction_id=None,
            idempotent_replay=True,
            previous_status=enrollment.status,
        )

    # 3. The course session already started (or finished): refuse with 409.
    # This guard runs for every non-cancelled status, including
    # pending_review: once the class is under way there is nothing left to
    # withdraw, and the product spec maps "session started" to 409 without
    # exceptions.
    if now >= start_at:
        if now >= end_at:
            raise SessionNotCancellable("session_ended", "课期已结束，无法取消报名")
        raise SessionNotCancellable("session_started", "课期已开始，无法取消报名")

    previous_status = enrollment.status
    refunded = False
    amount = 0
    message = ""
    memo = "free_window"

    if enrollment.status == STATUS_PENDING_REVIEW:
        # 4. Withdraw the pending application and return the deducted amount.
        amount = int(enrollment.entitlement_amount_cents or 0) if enrollment.entitlement_charged else 0
        refunded = amount > 0
        memo = "pending_review_withdraw"
        message = PENDING_REVIEW_MESSAGE
    elif now < deadline:
        # 1. Free window: refund, release the seat, mark the study record.
        amount = int(enrollment.entitlement_amount_cents or 0) if enrollment.entitlement_charged else 0
        refunded = amount > 0
        message = FREE_WINDOW_CANCEL_MESSAGE
    else:
        # 2. Past the free window but before the session starts: release the
        # seat, keep the entitlement.
        refunded = False
        amount = 0
        message = LATE_CANCEL_MESSAGE

    activity.cancel_registration(
        registration_id=enrollment.activity_registration_id or "academy-" + str(enrollment.id),
        reason=reason if reason else "cancel",
    )
    enqueue_outbox(
        db,
        org_id=enrollment.org_id,
        enrollment_id=enrollment.id,
        action="cancel_registration",
        payload={
            "registration_id": enrollment.activity_registration_id,
            "reason": reason or "cancel",
            "branch": memo,
        },
    )

    tx: EntitlementTransaction | None = None
    if refunded:
        tx = _refund(db, enrollment=enrollment, amount_cents=amount, memo=memo, now=now, principal=principal)

    enrollment.status = STATUS_CANCELLED
    enrollment.cancelled_at = now
    enrollment.cancel_reason = reason or "cancel"
    enrollment.study_record_status = "cancelled"
    db.flush()

    return CancelOutcome(
        enrollment_id=enrollment.id,
        status=enrollment.status,
        entitlement_refunded=refunded,
        message=message,
        cancel_deadline_at=deadline,
        cancelled_at=now,
        refund_amount_cents=amount,
        refund_reason="cancel" if refunded else None,
        entitlement_transaction_id=tx.id if tx is not None else None,
        idempotent_replay=False,
        previous_status=previous_status,
    )
