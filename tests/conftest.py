"""Test harness: isolated database, frozen clock, mock activity module."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

# The token secret is read from the environment by design; the test suite sets
# a throwaway value so no production secret is ever needed.
os.environ.setdefault("ACADEMY_TOKEN_SECRET", "test-only-secret-not-for-production")

from app.clock import get_now  # noqa: E402
from app.db import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import CourseSession, Enrollment, EntitlementTransaction  # noqa: E402
from app.security import issue_token  # noqa: E402
from app.services.activity import MockActivityClient, get_activity_client  # noqa: E402

ORG_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
ORG_B = uuid.UUID("22222222-2222-4222-8222-222222222222")
SITE_A = uuid.UUID("33333333-3333-4333-8333-333333333333")
COURSE_A = uuid.UUID("44444444-4444-4444-8444-444444444444")

MEMBER_ONE_ID = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1")
MEMBER_TWO_ID = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2")
OPENID_ONE = "test-openid-member-one"
OPENID_TWO = "test-openid-member-two"

BASE_NOW = datetime(2026, 3, 2, 9, 0, tzinfo=timezone.utc)  # a Monday, fixed for determinism


class Clock:
    """Mutable clock injected through the get_now dependency."""

    def __init__(self, start: datetime) -> None:
        self.now = start

    def advance(self, **kwargs) -> None:
        self.now = self.now + timedelta(**kwargs)

    def set(self, value: datetime) -> None:
        self.now = value


@pytest.fixture()
def engine():
    # StaticPool keeps a single in-memory connection alive for every session,
    # so the API and the assertions see the same database.
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


@pytest.fixture()
def db(session_factory) -> Session:
    sess = session_factory()
    yield sess
    sess.close()


@pytest.fixture()
def clock() -> Clock:
    return Clock(BASE_NOW)


@pytest.fixture()
def activity() -> MockActivityClient:
    return MockActivityClient()


@pytest.fixture()
def client(session_factory, clock, activity):
    def override_get_db():
        session = session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def override_now():
        return clock.now

    def override_activity():
        return activity

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_now] = override_now
    app.dependency_overrides[get_activity_client] = override_activity
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def token_for(openid: str = OPENID_ONE, member_id: uuid.UUID = MEMBER_ONE_ID, org_id: uuid.UUID = ORG_A) -> str:
    return issue_token(member_id=member_id, openid=openid, org_id=org_id, site_id=SITE_A)


def auth_headers(openid: str = OPENID_ONE, member_id: uuid.UUID = MEMBER_ONE_ID, org_id: uuid.UUID = ORG_A) -> dict:
    return {"Authorization": "Bearer " + token_for(openid, member_id, org_id)}


def make_session(
    db: Session,
    *,
    start_at: datetime,
    hours: int = 48,
    duration_hours: int = 2,
    org_id: uuid.UUID = ORG_A,
    title: str = "虚构课程：产业资源对接方法",
) -> CourseSession:
    row = CourseSession(
        org_id=org_id,
        site_id=SITE_A,
        course_id=COURSE_A,
        course_code="FAKE-ACAD-001",
        title=title,
        start_at=start_at,
        end_at=start_at + timedelta(hours=duration_hours),
        cancel_deadline_hours=hours,
    )
    db.add(row)
    db.flush()
    return row


def make_enrollment(
    db: Session,
    *,
    session: CourseSession,
    status_value: str = "active",
    charged: bool = True,
    amount_cents: int = 120000,
    openid: str = OPENID_ONE,
    member_id: uuid.UUID = MEMBER_ONE_ID,
    refunded_at: datetime | None = None,
    cancelled_at: datetime | None = None,
    activity_registration_id: str | None = None,
    org_id: uuid.UUID | None = None,
) -> Enrollment:
    row = Enrollment(
        org_id=org_id or session.org_id,
        site_id=SITE_A,
        member_id=member_id,
        member_openid=openid,
        session_id=session.id,
        status=status_value,
        entitlement_kind="course_seat",
        entitlement_amount_cents=amount_cents,
        entitlement_charged=charged,
        entitlement_refunded_at=refunded_at,
        study_record_status="cancelled" if status_value == "cancelled" else "pending",
        activity_registration_id=activity_registration_id or "act-reg-" + uuid.uuid4().hex[:8],
        cancelled_at=cancelled_at,
        cancel_reason="cancel" if status_value == "cancelled" else None,
    )
    db.add(row)
    db.flush()
    if charged:
        db.add(
            EntitlementTransaction(
                org_id=row.org_id,
                member_id=row.member_id,
                enrollment_id=row.id,
                direction="debit",
                amount_cents=amount_cents,
                kind="course_seat",
                reason="register",
                memo="initial charge",
            )
        )
        db.flush()
    return row


def refund_rows(db: Session, enrollment_id: uuid.UUID) -> list[EntitlementTransaction]:
    """All credit rows with reason cancel for one enrollment."""
    from sqlalchemy import select

    stmt = select(EntitlementTransaction).where(
        EntitlementTransaction.enrollment_id == enrollment_id,
        EntitlementTransaction.direction == "credit",
        EntitlementTransaction.reason == "cancel",
    )
    return list(db.execute(stmt).scalars().all())
