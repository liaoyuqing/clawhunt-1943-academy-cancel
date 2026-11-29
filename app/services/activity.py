"""Activity-module adapter.

SYSTEM BOUNDARY
---------------
The academy module (this service) owns enrollment records and entitlement
bookkeeping. The activity module owns the event calendar and the seat ledger.
Its cancellation endpoint is:

    POST {ACTIVITY_BASE_URL}/internal/v1/registrations/{registration_id}/cancel
    body: {"reason": "cancel", "operator": "academy", "idempotency_key": "..."}

That endpoint is NOT reachable in this delivery (dependency S3-MINI is still in
progress), so MockActivityClient is wired in by default. Replace it with
HttpActivityClient in app/main.py once the real base URL and service
credentials are provisioned; nothing else in this service changes.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Protocol

import httpx


@dataclass
class ActivityCancelResult:
    ok: bool
    registration_id: str
    released_seat: bool = True
    raw: dict = field(default_factory=dict)


class ActivityClient(Protocol):
    def cancel_registration(self, *, registration_id: str, reason: str) -> ActivityCancelResult: ...


class MockActivityClient:
    """In-process stub that records every call so tests can assert on it."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def cancel_registration(self, *, registration_id: str, reason: str) -> ActivityCancelResult:
        self.calls.append({"registration_id": registration_id, "reason": reason})
        return ActivityCancelResult(
            ok=True,
            registration_id=registration_id,
            released_seat=True,
            raw={"source": "mock", "registration_id": registration_id, "reason": reason},
        )


class HttpActivityClient:
    """Production adapter; used once the activity module is reachable."""

    def __init__(self, base_url: str, token: str, timeout: float = 5.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout

    def cancel_registration(self, *, registration_id: str, reason: str) -> ActivityCancelResult:
        body = {
            "reason": reason,
            "operator": "academy",
            "idempotency_key": "academy-cancel:" + registration_id,
        }
        response = httpx.post(
            self._base_url + "/internal/v1/registrations/" + registration_id + "/cancel",
            json=body,
            headers={"Authorization": "Bearer " + self._token},
            timeout=self._timeout,
        )
        response.raise_for_status()
        payload = response.json()
        return ActivityCancelResult(
            ok=bool(payload.get("ok", True)),
            registration_id=registration_id,
            released_seat=bool(payload.get("released_seat", True)),
            raw=payload,
        )


_shared_mock: MockActivityClient | None = None


def get_activity_client() -> ActivityClient:
    """FastAPI dependency; tests override this with a fresh MockActivityClient."""
    global _shared_mock
    base_url = os.environ.get("ACTIVITY_BASE_URL")
    token = os.environ.get("ACTIVITY_SERVICE_TOKEN")
    if base_url and token:
        return HttpActivityClient(base_url, token)
    if _shared_mock is None:
        _shared_mock = MockActivityClient()
    return _shared_mock


def enqueue_outbox(db, *, org_id, enrollment_id, action: str, payload: dict) -> None:
    """Persist the replay record next to the synchronous client call."""
    from app.models import ActivityOutbox

    db.add(
        ActivityOutbox(
            org_id=org_id,
            enrollment_id=enrollment_id,
            action=action,
            payload=json.dumps(payload, ensure_ascii=False, sort_keys=True),
            status="done",
        )
    )
