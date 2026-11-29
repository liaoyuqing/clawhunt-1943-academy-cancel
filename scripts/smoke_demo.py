"""End-to-end smoke run over the real ASGI stack.

Starts the app with a temporary SQLite file, seeds two fictional members and
three sessions (far away, close, already started), then drives the endpoint
with real HTTP requests through the ASGI transport. Writes logs/smoke-demo.txt.

Usage:  python scripts/smoke_demo.py
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("ACADEMY_TOKEN_SECRET", "smoke-run-secret-not-for-production")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.db import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import CourseSession, Enrollment, EntitlementTransaction  # noqa: E402
from app.security import issue_token  # noqa: E402
from app.services.activity import MockActivityClient, get_activity_client  # noqa: E402

ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE = uuid.UUID("33333333-3333-4333-8333-333333333333")
ALPHA = ("smoke-openid-alpha", uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"))
BETA = ("smoke-openid-beta", uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2"))

engine = create_engine(
    "sqlite+pysqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
    future=True,
)
Base.metadata.create_all(engine)
Session = sessionmaker(bind=engine, expire_on_commit=False, future=True)
activity = MockActivityClient()
now = datetime.now(tz=timezone.utc)


def db_override():
    session = Session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


app.dependency_overrides[get_db] = db_override
app.dependency_overrides[get_activity_client] = lambda: activity

session = Session()
courses = {}
for code, offset in (("SMOKE-FAR", 120), ("SMOKE-NEAR", 12), ("SMOKE-STARTED", -1)):
    start = now + timedelta(hours=offset)
    row = CourseSession(
        org_id=ORG,
        site_id=SITE,
        course_id=uuid.uuid4(),
        course_code=code,
        title="虚构课程 " + code,
        start_at=start,
        end_at=start + timedelta(hours=2),
        cancel_deadline_hours=48,
    )
    session.add(row)
    session.flush()
    courses[code] = row.id

seed: dict[str, uuid.UUID] = {}
for owner in (ALPHA, BETA):
    for code, course_id in courses.items():
        row = Enrollment(
            org_id=ORG,
            site_id=SITE,
            member_id=owner[1],
            member_openid=owner[0],
            session_id=course_id,
            status="active",
            entitlement_kind="course_seat",
            entitlement_amount_cents=120000,
            entitlement_charged=True,
            study_record_status="pending",
            activity_registration_id="act-smoke-" + uuid.uuid4().hex[:6],
        )
        session.add(row)
        session.flush()
        session.add(
            EntitlementTransaction(
                org_id=ORG,
                member_id=owner[1],
                enrollment_id=row.id,
                direction="debit",
                amount_cents=120000,
                kind="course_seat",
                reason="register",
            )
        )
        seed[owner[0] + ":" + code] = row.id
session.commit()
session.close()

client = TestClient(app)
lines: list[str] = ["academy cancellation smoke run", "seeded_sessions=" + str(len(courses))]


def token(principal):
    return issue_token(member_id=principal[1], openid=principal[0], org_id=ORG, site_id=SITE)


def call(label, enrollment_id, principal=ALPHA, expect=None):
    response = client.post(
        "/api/mini/academy/enrollments/" + str(enrollment_id) + "/cancel",
        headers={"Authorization": "Bearer " + token(principal)},
    )
    body = response.json()
    verdict = "PASS" if (expect is None or response.status_code == expect) else "FAIL"
    detail = str(body.get("entitlement_refunded", body.get("detail")))
    lines.append(
        "|".join([label, "http=" + str(response.status_code), "expect=" + str(expect), "refunded=" + detail, verdict])
    )
    return response


call("free_window_cancel", seed[ALPHA[0] + ":SMOKE-FAR"], ALPHA, 200)
call("late_cancel", seed[ALPHA[0] + ":SMOKE-NEAR"], ALPHA, 200)
call("started_session", seed[ALPHA[0] + ":SMOKE-STARTED"], ALPHA, 409)
call("other_members_id", seed[BETA[0] + ":SMOKE-FAR"], ALPHA, 404)
call("repeat_cancel", seed[ALPHA[0] + ":SMOKE-FAR"], ALPHA, 200)

lines.append("activity_module_calls=" + str(len(activity.calls)))
lines.append("verdict=" + ("PASS" if all(line.endswith("PASS") for line in lines if line.count("|") == 4) else "FAIL"))
text = "\n".join(lines) + "\n"
out = ROOT / "logs" / "smoke-demo.txt"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(text, encoding="utf-8")
print(text)
