"""Acceptance + branch coverage for the cancellation endpoint.

Six business branches are pinned down here, in the order of the product spec:
  1. before the free-cancellation deadline      -> cancel, refund, ledger row
  2. after the deadline, before the session     -> cancel, no refund, notice
  3. the session already started                -> 409
  4. the session already ended                  -> 409
  5. registration still in pending_review       -> withdraw + refund
  6. the member cancels twice                   -> 200, current state, no new row
Plus ownership (404) and token handling (401).

Timestamps are always derived from the frozen baseline clock so the tests are
deterministic; no test sleeps.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from urllib.parse import quote

import pytest
from sqlalchemy import func, select

from app.models import ActivityOutbox, Enrollment, EntitlementTransaction
from app.services.cancellation import FREE_WINDOW_CANCEL_MESSAGE, LATE_CANCEL_MESSAGE
from tests.conftest import (
    BASE_NOW,
    MEMBER_TWO_ID,
    OPENID_ONE,
    OPENID_TWO,
    ORG_B,
    auth_headers,
    make_enrollment,
    make_session,
    refund_rows,
)

ENDPOINT = "/api/mini/academy/enrollments/{enrollment_id}/cancel"


def cancel(client, enrollment_id, headers=None):
    return client.post(ENDPOINT.format(enrollment_id=enrollment_id), headers=headers or auth_headers())


# --------------------------------------------------------------------------
# AC 1: before the deadline a refund row is written; after it, none is.
# --------------------------------------------------------------------------
def test_cancel_before_deadline_refunds_and_writes_one_ledger_row(db, client, clock, activity):
    # Session starts in 5 days; the free-cancellation window is 48 hours, so
    # the deadline is 3 days from the frozen "now".
    session = make_session(db, start_at=BASE_NOW + timedelta(days=5), hours=48)
    enrollment = make_enrollment(db, session=session)
    db.commit()

    response = cancel(client, enrollment.id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "cancelled"
    assert body["entitlement_refunded"] is True
    assert body["refund_amount_cents"] == 120000
    assert body["refund_reason"] == "cancel"
    assert body["message"] == FREE_WINDOW_CANCEL_MESSAGE
    assert body["idempotent"] is False

    db.expire_all()
    rows = db.execute(
        select(EntitlementTransaction).where(EntitlementTransaction.enrollment_id == enrollment.id)
    ).scalars().all()
    credits = [r for r in rows if r.direction == "credit"]
    assert len(credits) == 1, "exactly one refund row is expected"
    assert credits[0].reason == "cancel"
    assert credits[0].amount_cents == 120000
    assert credits[0].kind == "course_seat"

    refreshed = db.get(Enrollment, enrollment.id)
    assert refreshed.status == "cancelled"
    assert refreshed.study_record_status == "cancelled"
    assert refreshed.entitlement_refunded_at is not None
    assert refreshed.cancelled_at is not None

    # Seat release is delegated to the activity module exactly once.
    assert activity.calls == [
        {"registration_id": enrollment.activity_registration_id, "reason": "cancel"}
    ]
    outbox = db.execute(select(ActivityOutbox)).scalars().all()
    assert len(outbox) == 1 and outbox[0].action == "cancel_registration"


def test_cancel_after_deadline_keeps_entitlement_and_writes_no_ledger_row(db, client, clock, activity):
    # Starts in 24 hours; the 48-hour window has already closed -> late branch.
    session = make_session(db, start_at=BASE_NOW + timedelta(hours=24), hours=48)
    enrollment = make_enrollment(db, session=session)
    db.commit()

    response = cancel(client, enrollment.id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "cancelled"
    assert body["entitlement_refunded"] is False
    assert body["refund_amount_cents"] == 0
    assert body["refund_reason"] is None
    assert body["message"] == LATE_CANCEL_MESSAGE
    assert body["message"] == "已过免费取消时间，本次权益不退回"

    db.expire_all()
    assert refund_rows(db, enrollment.id) == [], "a late cancellation must not refund"
    refunded = db.execute(
        select(EntitlementTransaction).where(
            EntitlementTransaction.enrollment_id == enrollment.id,
            EntitlementTransaction.direction == "credit",
        )
    ).scalars().all()
    assert refunded == []

    refreshed = db.get(Enrollment, enrollment.id)
    assert refreshed.status == "cancelled"
    assert refreshed.study_record_status == "cancelled"
    assert refreshed.entitlement_refunded_at is None

    # The seat is still released so another member can take the place.
    assert len(activity.calls) == 1


def test_deadline_boundary_is_exclusive_on_the_early_side(db, client, clock):
    # Exactly at the deadline: start_at - 48h == now -> late branch (no refund).
    session = make_session(db, start_at=BASE_NOW + timedelta(hours=48), hours=48)
    on_boundary = make_enrollment(db, session=session)
    # One second before the deadline -> free branch (refund).
    session_2 = make_session(db, start_at=BASE_NOW + timedelta(hours=48, seconds=1), hours=48)
    just_before = make_enrollment(db, session=session_2, openid=OPENID_TWO)
    db.commit()

    late = cancel(client, on_boundary.id)
    early = cancel(client, just_before.id, headers=auth_headers(openid=OPENID_TWO, member_id=MEMBER_TWO_ID))

    assert late.status_code == 200 and late.json()["entitlement_refunded"] is False
    assert early.status_code == 200 and early.json()["entitlement_refunded"] is True


def test_zero_window_session_refunds_until_start(db, client):
    session = make_session(db, start_at=BASE_NOW + timedelta(hours=1), hours=0)
    enrollment = make_enrollment(db, session=session)
    db.commit()

    response = cancel(client, enrollment.id)

    assert response.status_code == 200
    assert response.json()["entitlement_refunded"] is True


# --------------------------------------------------------------------------
# AC 2: another member's enrollment id is a 404, never a 403.
# --------------------------------------------------------------------------
def test_cancel_with_another_members_enrollment_returns_404(db, client):
    session = make_session(db, start_at=BASE_NOW + timedelta(days=5), hours=48)
    foreign = make_enrollment(db, session=session, openid=OPENID_TWO, member_id=MEMBER_TWO_ID)
    db.commit()

    response = cancel(client, foreign.id)  # token belongs to member one

    assert response.status_code == 404, response.text
    assert response.json()["detail"]["code"] == "enrollment_not_found"

    db.expire_all()
    assert db.get(Enrollment, foreign.id).status == "active"
    assert refund_rows(db, foreign.id) == []


def test_cancel_with_another_org_token_returns_404(db, client):
    session = make_session(db, start_at=BASE_NOW + timedelta(days=5), hours=48)
    enrollment = make_enrollment(db, session=session)
    db.commit()

    foreign_org_headers = auth_headers(org_id=ORG_B)
    response = cancel(client, enrollment.id, headers=foreign_org_headers)

    assert response.status_code == 404


def test_cancel_unknown_id_returns_404(db, client):
    response = cancel(client, uuid.uuid4())
    assert response.status_code == 404


def test_cancel_soft_deleted_enrollment_returns_404(db, client):
    session = make_session(db, start_at=BASE_NOW + timedelta(days=5), hours=48)
    enrollment = make_enrollment(db, session=session)
    enrollment.deleted_at = BASE_NOW
    db.commit()

    response = cancel(client, enrollment.id)
    assert response.status_code == 404


# --------------------------------------------------------------------------
# AC 3: a started (or finished) session is a 409.
# --------------------------------------------------------------------------
def test_cancel_after_session_started_returns_409(db, client, clock, activity):
    session = make_session(db, start_at=BASE_NOW - timedelta(minutes=5), hours=48)
    enrollment = make_enrollment(db, session=session)
    db.commit()

    response = cancel(client, enrollment.id)

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "session_started"

    db.expire_all()
    assert db.get(Enrollment, enrollment.id).status == "active"
    assert refund_rows(db, enrollment.id) == []
    assert activity.calls == [], "a rejected cancellation must not touch the activity module"


def test_cancel_after_session_ended_returns_409(db, client):
    session = make_session(
        db, start_at=BASE_NOW - timedelta(hours=5), hours=48, duration_hours=2
    )
    enrollment = make_enrollment(db, session=session)
    db.commit()

    response = cancel(client, enrollment.id)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "session_ended"


def test_cancel_returns_409_even_for_pending_review_once_session_started(db, client):
    session = make_session(db, start_at=BASE_NOW - timedelta(minutes=1), hours=48)
    enrollment = make_enrollment(db, session=session, status_value="pending_review")
    db.commit()

    response = cancel(client, enrollment.id)
    assert response.status_code == 409


# --------------------------------------------------------------------------
# Branch 5: pending_review is a withdrawal, and it refunds what was deducted.
# --------------------------------------------------------------------------
def test_cancel_pending_review_withdraws_and_refunds(db, client, activity):
    session = make_session(db, start_at=BASE_NOW + timedelta(days=5), hours=48)
    enrollment = make_enrollment(db, session=session, status_value="pending_review")
    db.commit()

    response = cancel(client, enrollment.id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "cancelled"
    assert body["entitlement_refunded"] is True
    assert body["refund_amount_cents"] == 120000
    assert body["refund_reason"] == "cancel"

    db.expire_all()
    credits = refund_rows(db, enrollment.id)
    assert len(credits) == 1
    assert db.get(Enrollment, enrollment.id).study_record_status == "cancelled"
    assert len(activity.calls) == 1


# --------------------------------------------------------------------------
# Branch 6: idempotency. The reverse case matters most: a second call must not
# produce a second refund row.
# --------------------------------------------------------------------------
def test_cancel_twice_is_idempotent_and_writes_only_one_refund_row(db, client, clock, activity):
    session = make_session(db, start_at=BASE_NOW + timedelta(days=5), hours=48)
    enrollment = make_enrollment(db, session=session)
    db.commit()

    first = cancel(client, enrollment.id)
    second = cancel(client, enrollment.id)

    assert first.status_code == 200 and first.json()["entitlement_refunded"] is True
    assert second.status_code == 200, second.text
    assert second.headers.get("X-Cancel-Idempotent-Replay") == "true"
    body = second.json()
    assert body["status"] == "cancelled"
    assert body["idempotent"] is True
    assert body["refund_amount_cents"] == 0

    db.expire_all()
    credits = refund_rows(db, enrollment.id)
    assert len(credits) == 1, "a repeated cancellation must not refund twice"
    assert credits[0].amount_cents == 120000
    # The activity module is called once only: the replay short-circuits.
    assert len(activity.calls) == 1


def test_cancel_twice_after_late_cancellation_still_reports_no_refund(db, client):
    session = make_session(db, start_at=BASE_NOW + timedelta(hours=10), hours=48)
    enrollment = make_enrollment(db, session=session)
    db.commit()

    first = cancel(client, enrollment.id)
    second = cancel(client, enrollment.id)

    assert first.status_code == 200 and first.json()["entitlement_refunded"] is False
    assert second.status_code == 200
    assert second.json()["entitlement_refunded"] is False

    db.expire_all()
    assert refund_rows(db, enrollment.id) == []


def test_cancel_already_cancelled_row_behaves_idempotently(db, client):
    session = make_session(db, start_at=BASE_NOW + timedelta(days=5), hours=48)
    enrollment = make_enrollment(
        db,
        session=session,
        status_value="cancelled",
        refunded_at=BASE_NOW,
        cancelled_at=BASE_NOW,
    )
    db.commit()

    response = cancel(client, enrollment.id)

    assert response.status_code == 200
    assert response.json()["idempotent"] is True
    # The pre-existing refund is reported truthfully, not recomputed.
    assert response.json()["entitlement_refunded"] is True


# --------------------------------------------------------------------------
# Token handling and request hygiene.
# --------------------------------------------------------------------------
def test_cancel_without_token_returns_401(db, client):
    session = make_session(db, start_at=BASE_NOW + timedelta(days=5), hours=48)
    enrollment = make_enrollment(db, session=session)
    db.commit()

    response = client.post(ENDPOINT.format(enrollment_id=enrollment.id))
    assert response.status_code == 401


def test_cancel_with_tampered_token_returns_401(db, client):
    session = make_session(db, start_at=BASE_NOW + timedelta(days=5), hours=48)
    enrollment = make_enrollment(db, session=session)
    db.commit()

    good = auth_headers()["Authorization"]
    tampered = good[:-2] + ("AA" if not good.endswith("AA") else "BB")
    response = client.post(
        ENDPOINT.format(enrollment_id=enrollment.id), headers={"Authorization": tampered}
    )
    assert response.status_code == 401


def test_cancel_accepts_optional_reason_body(db, client):
    session = make_session(db, start_at=BASE_NOW + timedelta(days=5), hours=48)
    enrollment = make_enrollment(db, session=session)
    db.commit()

    response = client.post(
        ENDPOINT.format(enrollment_id=enrollment.id),
        headers=auth_headers(),
        json={"reason": "member_click"},
    )

    assert response.status_code == 200
    db.expire_all()
    assert db.get(Enrollment, enrollment.id).cancel_reason == "member_click"


def test_cancel_rejects_non_uuid_path_parameter(client):
    response = client.post(
        ENDPOINT.format(enrollment_id=quote("not-a-uuid", safe="")), headers=auth_headers()
    )
    assert response.status_code == 422


# --------------------------------------------------------------------------
# Entitlement-free registrations: cancellation succeeds without a refund row.
# --------------------------------------------------------------------------
def test_cancel_free_registration_writes_no_refund_row(db, client):
    session = make_session(db, start_at=BASE_NOW + timedelta(days=5), hours=48)
    enrollment = make_enrollment(db, session=session, charged=False, amount_cents=0)
    db.commit()

    response = cancel(client, enrollment.id)

    assert response.status_code == 200
    assert response.json()["entitlement_refunded"] is False
    db.expire_all()
    assert db.get(Enrollment, enrollment.id).status == "cancelled"
    assert refund_rows(db, enrollment.id) == []
