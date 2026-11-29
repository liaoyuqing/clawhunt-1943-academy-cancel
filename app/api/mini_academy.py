"""HTTP layer for POST /api/mini/academy/enrollments/{id}/cancel."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.clock import as_utc, get_now
from app.db import get_db
from app.security import MiniPrincipal, TokenError, decode_token
from app.services.activity import ActivityClient, get_activity_client
from app.services.cancellation import (
    EnrollmentNotFound,
    SessionNotCancellable,
    cancel_enrollment,
)

router = APIRouter(prefix="/api/mini/academy", tags=["mini-academy"])


class CancelRequest(BaseModel):
    reason: str | None = Field(default="cancel", max_length=32)


class CancelResponse(BaseModel):
    id: uuid.UUID
    status: str
    entitlement_refunded: bool
    message: str
    cancel_deadline_at: datetime
    cancelled_at: datetime | None = None
    refund_amount_cents: int = 0
    refund_reason: str | None = None
    idempotent: bool = False


def mini_principal(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> MiniPrincipal:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "token_missing", "message": "missing mini-program token"},
        )
    try:
        return decode_token(authorization.split(" ", 1)[1].strip())
    except TokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "token_invalid", "message": str(exc)},
        ) from exc


@router.post(
    "/enrollments/{enrollment_id}/cancel",
    response_model=CancelResponse,
    status_code=status.HTTP_200_OK,
    responses={
        401: {"description": "Missing or invalid mini-program token"},
        404: {"description": "Enrollment not found for this member"},
        409: {"description": "The course session already started or ended"},
    },
)
def cancel_enrollment_endpoint(
    enrollment_id: uuid.UUID,
    payload: CancelRequest | None = None,
    response: Response = None,
    db: Session = Depends(get_db),
    principal: MiniPrincipal = Depends(mini_principal),
    activity: ActivityClient = Depends(get_activity_client),
    now: datetime = Depends(get_now),
) -> CancelResponse:
    # The mini-program sends no body for a plain cancel; a bare JSON object
    # merely carries an optional reason such as "member_click".
    reason = (payload.reason if payload and payload.reason else "cancel")
    try:
        outcome = cancel_enrollment(
            db,
            enrollment_id=enrollment_id,
            principal=principal,
            activity=activity,
            now=now,
            reason=reason,
        )
    except EnrollmentNotFound:
        # 404 rather than 403: never confirm that another member's id exists.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "enrollment_not_found", "message": "报名不存在"},
        ) from None
    except SessionNotCancellable as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": exc.code, "message": exc.message},
        ) from exc

    db.commit()
    if outcome.idempotent_replay:
        response.headers["X-Cancel-Idempotent-Replay"] = "true"
    return CancelResponse(
        id=outcome.enrollment_id,
        status=outcome.status,
        entitlement_refunded=outcome.entitlement_refunded,
        message=outcome.message,
        cancel_deadline_at=as_utc(outcome.cancel_deadline_at),
        cancelled_at=as_utc(outcome.cancelled_at) if outcome.cancelled_at else None,
        refund_amount_cents=outcome.refund_amount_cents,
        refund_reason=outcome.refund_reason,
        idempotent=outcome.idempotent_replay,
    )


@router.get("/enrollments/{enrollment_id}", tags=["mini-academy"])
def read_enrollment(
    enrollment_id: uuid.UUID,
    db: Session = Depends(get_db),
    principal: MiniPrincipal = Depends(mini_principal),
) -> dict:
    """Read back one of the caller's enrollments (verification helper)."""
    from sqlalchemy import select

    from app.models import Enrollment

    row = db.execute(
        select(Enrollment).where(
            Enrollment.id == enrollment_id,
            Enrollment.org_id == principal.org_id,
            Enrollment.member_openid == principal.openid,
            Enrollment.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "enrollment_not_found", "message": "报名不存在"},
        )
    return {
        "id": str(row.id),
        "status": row.status,
        "study_record_status": row.study_record_status,
        "entitlement_charged": row.entitlement_charged,
        "entitlement_amount_cents": row.entitlement_amount_cents,
        "entitlement_refunded_at": as_utc(row.entitlement_refunded_at) if row.entitlement_refunded_at else None,
        "cancelled_at": as_utc(row.cancelled_at) if row.cancelled_at else None,
        "session_id": str(row.session_id),
    }
