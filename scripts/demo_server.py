"""Local demo: seed a throwaway SQLite database and serve the API.

    python scripts/demo_server.py

The command prints the listening address chosen by uvicorn and a set of
ready-to-use demo tokens for the two fictional members below. Nothing here is
production data; the tokens are signed with a local, per-run secret.
"""

from __future__ import annotations

import os
import secrets
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEMO_DB = ROOT / "demo.sqlite3"

os.environ.setdefault("ACADEMY_DATABASE_URL", "sqlite+pysqlite:///" + str(DEMO_DB).replace("\\", "/"))
os.environ.setdefault("ACADEMY_TOKEN_SECRET", secrets.token_urlsafe(32))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.db import Base  # noqa: E402
from app.models import CourseSession, Enrollment, EntitlementTransaction  # noqa: E402
from app.security import issue_token  # noqa: E402

ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE = uuid.UUID("33333333-3333-4333-8333-333333333333")
COURSE_LEAD = uuid.UUID("44444444-4444-4444-8444-444444444444")
COURSE_LATE = uuid.UUID("55555555-5555-4555-8555-555555555555")
COURSE_STARTED = uuid.UUID("66666666-6666-4666-8666-666666666666")
MEMBERS = [
    ("demo-openid-alpha", uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"), "虚构会员甲"),
    ("demo-openid-beta", uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2"), "虚构会员乙"),
]


def main() -> None:
    if DEMO_DB.exists():
        DEMO_DB.unlink()
    engine = create_engine(os.environ["ACADEMY_DATABASE_URL"], future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    now = datetime.now(tz=timezone.utc)
    session = Session()

    def add_course(course_id, code, title, start_offset_hours, deadline_hours=48):
        start = now + timedelta(hours=start_offset_hours)
        session.add(
            CourseSession(
                id=course_id,
                org_id=ORG,
                site_id=SITE,
                course_id=course_id,
                course_code=code,
                title=title,
                start_at=start,
                end_at=start + timedelta(hours=2),
                cancel_deadline_hours=deadline_hours,
            )
        )

    # One session per branch so the demo can show each outcome side by side.
    add_course(COURSE_LEAD, "DEMO-001", "虚构课程：产业资源对接方法（距开课 5 天）", 120)
    add_course(COURSE_LATE, "DEMO-002", "虚构课程：会员空间运营实战（距开课 12 小时）", 12)
    add_course(COURSE_STARTED, "DEMO-003", "虚构课程：招商话术工作坊（已开课）", -1)
    session.flush()

    enrollments = []
    for idx, (openid, member_id, _label) in enumerate(MEMBERS):
        for course in (COURSE_LEAD, COURSE_LATE, COURSE_STARTED):
            row = Enrollment(
                org_id=ORG,
                site_id=SITE,
                member_id=member_id,
                member_openid=openid,
                session_id=course,
                status="active",
                entitlement_kind="course_seat",
                entitlement_amount_cents=120000,
                entitlement_charged=True,
                study_record_status="pending",
                activity_registration_id="act-demo-" + uuid.uuid4().hex[:8],
            )
            session.add(row)
            session.flush()
            session.add(
                EntitlementTransaction(
                    org_id=ORG,
                    member_id=member_id,
                    enrollment_id=row.id,
                    direction="debit",
                    amount_cents=120000,
                    kind="course_seat",
                    reason="register",
                    memo="demo charge",
                )
            )
            enrollments.append((openid, course, row.id))

    # A pending_review registration for the first member on the lead-time course.
    pending = Enrollment(
        org_id=ORG,
        site_id=SITE,
        member_id=MEMBERS[0][1],
        member_openid=MEMBERS[0][0],
        session_id=COURSE_LATE,
        status="pending_review",
        entitlement_kind="course_seat",
        entitlement_amount_cents=120000,
        entitlement_charged=True,
        study_record_status="pending",
        activity_registration_id="act-demo-pending",
    )
    session.add(pending)
    session.commit()

    print("demo database:", DEMO_DB.name)
    print("members:")
    for openid, member_id, label in MEMBERS:
        token = issue_token(member_id=member_id, openid=openid, org_id=ORG, site_id=SITE)
        print("  " + label + " openid=" + openid)
        print("    token=" + token)
    print("enrollments:")
    for openid, course, enrollment_id in enrollments:
        print("  " + openid + " course=" + str(course) + " enrollment=" + str(enrollment_id))
    print("pending_review enrollment:", pending.id)
    session.close()

    import uvicorn

    # No host or port literal here: uvicorn prints the address it bound, and
    # the operator can override it with the usual uvicorn flags.
    uvicorn.run("app.main:app")


if __name__ == "__main__":
    main()
