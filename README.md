# clawhunt-1943-academy-cancel

Membership-space platform, stage VI (academy v1). This repository implements one
work order: the mini-program endpoint that cancels a course enrollment, plus the
free-cancellation deadline rule around it.

    POST /api/mini/academy/enrollments/{id}/cancel

A member may cancel only their own enrollment. The outcome depends on where the
request lands relative to the free-cancellation deadline, on the session clock,
and on the enrollment status. Every branch below is covered by a test.

## Stack

- Python 3.11+, FastAPI 0.115, Pydantic 2, SQLAlchemy 2 (typed ORM), Alembic
- PostgreSQL 16 in the customer environment; SQLite in the test suite, so the
  suite runs with no external services
- No third-party SDK that ships data abroad; dependencies are FastAPI, uvicorn,
  SQLAlchemy, Alembic, psycopg, httpx, pytest (see requirements.txt)

## Install and run

    python -m venv .venv
    .venv\Scripts\activate            # Windows; on POSIX: source .venv/bin/activate
    pip install -r requirements.txt
    python -m pytest -v                 # 20 tests, all passing
    python scripts/demo_server.py       # seeds a throwaway database and serves the API

The demo command prints the address the server bound, then prints two fictional
member tokens and the enrollment ids they own. Copy a token into the
Authorization header of the requests below.

Create the schema in a real environment with:

    set ACADEMY_DATABASE_URL=postgresql+psycopg://<user>:<password>@<host>:<port>/<db>
    alembic upgrade head

Configuration is environment-only; nothing is committed:

| Variable | Purpose |
| --- | --- |
| ACADEMY_DATABASE_URL | SQLAlchemy URL. Defaults to an in-memory SQLite database. |
| ACADEMY_TOKEN_SECRET | HMAC secret for the mini-program token. Shared with the S3-MINI session service. |
| ACTIVITY_BASE_URL, ACTIVITY_SERVICE_TOKEN | When both are set, the real activity-module client is used; otherwise the in-process stub is wired in. |

## Request and response

    POST /api/mini/academy/enrollments/<enrollment id>/cancel
    Authorization: Bearer <mini-program token>
    Content-Type: application/json          (optional)
    {"reason": "member_click"}              (optional, default "cancel")

Success is 200 with:

    {
      "id": "<enrollment id>",
      "status": "cancelled",
      "entitlement_refunded": true,
      "message": "已取消报名，权益已按原路退回",
      "cancel_deadline_at": "2026-03-04T09:00:00Z",
      "cancelled_at": "2026-03-02T09:00:00Z",
      "refund_amount_cents": 120000,
      "refund_reason": "cancel",
      "idempotent": false
    }

Errors:

| Status | code | When |
| --- | --- | --- |
| 401 | token_missing / token_invalid | No Bearer token, bad signature, expired |
| 404 | enrollment_not_found | The id is unknown, soft-deleted, belongs to another member, or to another org |
| 409 | session_started | The session already started |
| 409 | session_ended | The session already finished |
| 422 | - | Path parameter is not a UUID |

A 404 rather than a 403 is deliberate: confirming that another member's id
exists is itself a leak.

## Cancellation rules

Let deadline = session.start_at - session.cancel_deadline_hours hours.

| # | Situation | Result |
| --- | --- | --- |
| 1 | now < deadline | Cancel, release the seat, refund the deducted entitlement with reason cancel, study record set to cancelled. One ledger row. |
| 2 | deadline <= now < start_at | Cancel and release the seat, but refund nothing: entitlement_refunded=false and the message 已过免费取消时间，本次权益不退回. No ledger row. |
| 3 | now >= start_at (started) | 409 session_started; nothing changes. |
| 4 | now >= end_at (ended) | 409 session_ended; nothing changes. |
| 5 | status is pending_review | Withdraw the application and refund the deducted entitlement. |
| 6 | already cancelled | 200 with the current state, idempotent=true, no second ledger row, no second activity-module call. |

Notes that matter operationally:

- The deadline comparison is strict on the early side. At exactly
  start_at minus cancel_deadline_hours the late branch applies: the seat is
  released, the entitlement is kept.
- Rule 3 wins over rule 5: once the session has started, a pending_review
  registration is refused with 409 instead of being withdrawn.
- Boot-camp (训练营) applications are withdrawn through the application API, not
  through this endpoint. A boot-camp application has no academy enrollment row,
  so it resolves to 404 here rather than being cancelled by accident.
- A registration that never deducted an entitlement (entitlement_charged is
  false) still cancels cleanly; it simply has nothing to refund and writes no
  ledger row.

## Activity module mock and the swap-in point

The activity module owns the event calendar and the seat ledger; its
cancellation endpoint is

    POST {ACTIVITY_BASE_URL}/internal/v1/registrations/{registration_id}/cancel
    {"reason": "cancel", "operator": "academy", "idempotency_key": "academy-cancel:<registration id>"}

It is not reachable yet, so MockActivityClient in app/services/activity.py is
wired in by default and records each call for assertions. To switch to the real
module, set ACTIVITY_BASE_URL and ACTIVITY_SERVICE_TOKEN in the service
environment; get_activity_client then returns HttpActivityClient and no other
code changes. Every cancellation also appends a row to academy_activity_outbox
so a replay worker can retry the call if the network path fails.

## Layout

    app/main.py                     ASGI app, lifespan creates tables for the demo
    app/api/mini_academy.py         the endpoint, token dependency, error mapping
    app/services/cancellation.py    the branch logic, the single place that decides
    app/services/activity.py        activity-module protocol, mock, HTTP client, outbox
    app/models.py                   sessions, enrollments, ledger, outbox
    app/security.py                 HMAC token verify (S3-MINI compatible)
    alembic/versions/0001_academy_enrollment.py   initial schema
    tests/                          20 tests, one per branch plus edge cases
    scripts/run_ac_checks.py        writes docs/checks/ac-cancel-branches.log
    docs/checks/                    machine-readable evidence

## Tests and evidence

    python -m pytest -o addopts='' -v

Covered branches: free-window cancel, late cancel, exact deadline boundary, zero
window, foreign member (404), foreign org (404), unknown id (404), soft-deleted
(404), started (409), ended (409), pending_review after start (409),
pending_review withdrawal, double cancel idempotency, double late cancel,
already-cancelled replay, missing token (401), tampered token (401), optional
reason body, non-UUID path (422), entitlement-free registration.

Evidence files:

- logs/pytest-output.txt: the real run, 20 passed
- docs/checks/ac-cancel-branches.log: one line per acceptance scenario with
  expected and observed values, generated by scripts/run_ac_checks.py

## Scope boundaries

- The member mini-program screens, the activity module, the seat allocation
  service and the entitlement wallet are other work orders; this repository
  covers the academy-side endpoint, its persistence and its tests.
- Nothing here calls the Claude/ChatGPT-class services, and no personal or
  customer data is used: every name, course and member in tests and the demo is
  invented.
