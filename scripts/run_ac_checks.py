"""Machine-readable acceptance evidence for the cancellation endpoint.

Runs the endpoint against an in-memory database, exercises every branch of the
product rule, and writes docs/checks/ac-cancel-branches.log with the fixed
fields AC / branch / expected / actual / status. The numbers in the log come
from this run, not from the README.

Usage:  python scripts/run_ac_checks.py
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("ACADEMY_TOKEN_SECRET", "check-run-secret-not-for-production")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.clock import get_now  # noqa: E402
from app.db import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import CourseSession, Enrollment, EntitlementTransaction  # noqa: E402
from app.security import issue_token  # noqa: E402
from app.services.activity import MockActivityClient, get_activity_client  # noqa: E402

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=timezone.utc)
ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
OWNER = ("check-owner-openid", uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"))
OTHER = ("check-other-openid", uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2"))

engine = create_engine(
    "sqlite+pysqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
    future=True,
)
Base.metadata.create_all(engine)
SessionFactory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
activity = MockActivityClient()
clock = {"now": NOW}


def db_override():
    session = SessionFactory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


app.dependency_overrides[get_db] = db_override
app.dependency_overrides[get_now] = lambda: clock["now"]
app.dependency_overrides[get_activity_client] = lambda: activity

client = TestClient(app)


def headers(principal=OWNER):
    token = issue_token(member_id=principal[1], openid=principal[0], org_id=ORG)
    return {"Authorization": "Bearer " + token}


def seed(*, start_offset_hours: float, deadline_hours: int = 48, status_value="active", charged=True, owner=OWNER):
    session = SessionFactory()
    course = CourseSession(
        org_id=ORG,
        site_id=None,
        course_id=uuid.UUID("44444444-4444-4444-8444-444444444444"),
        course_code="CHECK-ACAD-001",
        title="虚构校验课程",
        start_at=NOW + timedelta(hours=start_offset_hours),
        end_at=NOW + timedelta(hours=start_offset_hours + 2),
        cancel_deadline_hours=deadline_hours,
    )
    session.add(course)
    session.flush()
    row = Enrollment(
        org_id=ORG,
        member_id=owner[1],
        member_openid=owner[0],
        session_id=course.id,
        status=status_value,
        entitlement_kind="course_seat",
        entitlement_amount_cents=120000 if charged else 0,
        entitlement_charged=charged,
        study_record_status="pending",
        activity_registration_id="act-check-" + uuid.uuid4().hex[:6],
    )
    session.add(row)
    session.commit()
    enrollment_id = row.id
    session.close()
    return enrollment_id


def refund_credit_rows(enrollment_id):
    session = SessionFactory()
    rows = session.execute(
        select(EntitlementTransaction).where(
            EntitlementTransaction.enrollment_id == enrollment_id,
            EntitlementTransaction.direction == "credit",
        )
    ).scalars().all()
    session.close()
    return rows


def cancel(enrollment_id, principal=OWNER):
    return client.post(f"/api/mini/academy/enrollments/{enrollment_id}/cancel", headers=headers(principal))


records: list[dict] = []


def record(ac, branch, expected, actual, ok, extra=""):
    records.append(
        {
            "ac": ac,
            "branch": branch,
            "expected": expected,
            "actual": actual,
            "status": "PASS" if ok else "FAIL",
            "extra": extra,
        }
    )


# ---- AC 1: before the deadline refunds, after it does not -----------------
activity.calls.clear()
early_id = seed(start_offset_hours=120, deadline_hours=48)
early = cancel(early_id)
early_rows = refund_credit_rows(early_id)
record(
    "AC1",
    "cancel_before_deadline",
    "http=200, entitlement_refunded=true, cancel_reason_rows=1",
    f"http={early.status_code}, entitlement_refunded={early.json()['entitlement_refunded']}, rows={len(early_rows)}",
    early.status_code == 200 and early.json()["entitlement_refunded"] is True and len(early_rows) == 1,
    early_rows[0].reason if early_rows else "",
)

late_id = seed(start_offset_hours=10, deadline_hours=48)
late = cancel(late_id)
late_rows = refund_credit_rows(late_id)
late_body = late.json()
record(
    "AC1",
    "cancel_after_deadline",
    "http=200, entitlement_refunded=false, cancel_reason_rows=0",
    f"http={late.status_code}, entitlement_refunded={late_body['entitlement_refunded']}, rows={len(late_rows)}",
    late.status_code == 200 and late_body["entitlement_refunded"] is False and len(late_rows) == 0,
    late_body["message"],
)
record(
    "AC1",
    "cancel_after_deadline_message",
    "message=已过免费取消时间，本次权益不退回",
    late_body["message"],
    late_body["message"] == "已过免费取消时间，本次权益不退回",
)

# ---- AC 2: another member's id is a 404 --------------------------------
foreign_id = seed(start_offset_hours=120, deadline_hours=48, owner=OTHER)
foreign = cancel(foreign_id)
foreign_rows = refund_credit_rows(foreign_id)
view = SessionFactory()
foreign_status = view.get(Enrollment, foreign_id).status
view.close()
record(
    "AC2",
    "cancel_foreign_enrollment",
    "http=404, other_status=active, other_refund_rows=0",
    f"http={foreign.status_code}, other_status={foreign_status}, other_refund_rows={len(foreign_rows)}",
    foreign.status_code == 404 and foreign_status == "active" and len(foreign_rows) == 0,
)

unknown = cancel(uuid.uuid4())
record(
    "AC2",
    "cancel_unknown_id",
    "http=404",
    f"http={unknown.status_code}",
    unknown.status_code == 404,
)

# ---- AC 3: a started session is a 409 ----------------------------------
started_id = seed(start_offset_hours=-0.5, deadline_hours=48)
before_calls = len(activity.calls)
started = cancel(started_id)
started_after = len(activity.calls)
view = SessionFactory()
started_status = view.get(Enrollment, started_id).status
view.close()
record(
    "AC3",
    "cancel_after_session_started",
    "http=409, status=active, activity_calls_delta=0",
    f"http={started.status_code}, status={started_status}, activity_calls_delta={started_after - before_calls}",
    started.status_code == 409 and started_status == "active" and started_after == before_calls,
    started.json().get("detail", {}).get("code", ""),
)

ended_id = seed(start_offset_hours=-5, deadline_hours=48)
ended = cancel(ended_id)
record(
    "AC3",
    "cancel_after_session_ended",
    "http=409",
    f"http={ended.status_code}",
    ended.status_code == 409,
    ended.json().get("detail", {}).get("code", ""),
)

# ---- Branch: pending_review withdraws and refunds ----------------------
pending_id = seed(start_offset_hours=120, deadline_hours=48, status_value="pending_review")
pending = cancel(pending_id)
pending_rows = refund_credit_rows(pending_id)
record(
    "RULE",
    "cancel_pending_review",
    "http=200, entitlement_refunded=true, rows=1",
    f"http={pending.status_code}, entitlement_refunded={pending.json()['entitlement_refunded']}, rows={len(pending_rows)}",
    pending.status_code == 200 and pending.json()["entitlement_refunded"] is True and len(pending_rows) == 1,
)

# ---- Branch: idempotent replay (reverse case: no second ledger row) ----
idem_id = seed(start_offset_hours=120, deadline_hours=48)
first = cancel(idem_id)
second = cancel(idem_id)
idem_rows = refund_credit_rows(idem_id)
record(
    "RULE",
    "cancel_twice_idempotent",
    "http=200 both calls, total_refund_rows=1",
    f"first={first.status_code}, second={second.status_code}, total_refund_rows={len(idem_rows)}",
    first.status_code == 200 and second.status_code == 200 and len(idem_rows) == 1,
    "idempotent_flag=" + str(second.json().get("idempotent")),
)

# ---- Branch: boundary is exclusive on the early side -----------------
boundary_id = seed(start_offset_hours=48, deadline_hours=48)
boundary = cancel(boundary_id)
record(
    "RULE",
    "deadline_boundary_exact",
    "entitlement_refunded=false at exactly start_at - hours",
    f"entitlement_refunded={boundary.json()['entitlement_refunded']}",
    boundary.json()["entitlement_refunded"] is False,
)

lines = [
    "Academy enrollment cancellation - machine-readable branch evidence",
    "generated_by=scripts/run_ac_checks.py",
    "clock_frozen_at=2026-03-02T09:00:00Z",
    "fields=AC|branch|expected|actual|status|note",
]
for item in records:
    lines.append(
        "|".join(
            [item["ac"], item["branch"], item["expected"], item["actual"], item["status"], item["extra"]]
        )
    )
failures = [r for r in records if r["status"] != "PASS"]
lines.append(f"summary=cases:{len(records)},pass:{len(records) - len(failures)},fail:{len(failures)}")

out = ROOT / "docs" / "checks" / "ac-cancel-branches.log"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text("\n".join(lines) + "\n", encoding="utf-8")
print("\n".join(lines))
sys.exit(1 if failures else 0)
