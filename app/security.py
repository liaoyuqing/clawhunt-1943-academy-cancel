"""Mini-program token verification.

The member mini-program authenticates with a Bearer token issued by the
S3-MINI session service: an HMAC-SHA256 signed, compact three-part token whose
payload carries the member identity and org scope. This module only verifies
signatures and claims; it never mints production tokens.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import uuid
from dataclasses import dataclass

TOKEN_TTL_SECONDS = 2 * 60 * 60


class TokenError(Exception):
    """Raised when a token is missing, malformed, expired or badly signed."""


@dataclass(frozen=True)
class MiniPrincipal:
    member_id: uuid.UUID
    openid: str
    org_id: uuid.UUID
    site_id: uuid.UUID | None = None


def _secret() -> bytes:
    secret = os.environ.get("ACADEMY_TOKEN_SECRET")
    if not secret:
        raise TokenError("token secret is not configured")
    return secret.encode("utf-8")


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _sign(payload_b64: str) -> str:
    digest = hmac.new(_secret(), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return _b64e(digest)


def issue_token(
    *,
    member_id: uuid.UUID | str,
    openid: str,
    org_id: uuid.UUID | str,
    site_id: uuid.UUID | str | None = None,
    ttl_seconds: int = TOKEN_TTL_SECONDS,
    now: int | None = None,
) -> str:
    """Mint a token. Used by the test helpers and the demo seeding script."""
    issued = int(time.time()) if now is None else now
    payload = {
        "sub": str(member_id),
        "openid": openid,
        "org_id": str(org_id),
        "site_id": None if site_id is None else str(site_id),
        "iat": issued,
        "exp": issued + ttl_seconds,
    }
    payload_b64 = _b64e(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    return "v1." + payload_b64 + "." + _sign(payload_b64)


def decode_token(token: str, *, now: int | None = None) -> MiniPrincipal:
    try:
        version, payload_b64, signature = token.split(".")
    except ValueError as exc:
        raise TokenError("malformed token") from exc
    if version != "v1":
        raise TokenError("unsupported token version")
    if not hmac.compare_digest(signature, _sign(payload_b64)):
        raise TokenError("bad signature")
    try:
        payload = json.loads(_b64d(payload_b64))
    except (ValueError, json.JSONDecodeError) as exc:
        raise TokenError("malformed payload") from exc
    stamp = int(time.time()) if now is None else now
    if int(payload.get("exp", 0)) <= stamp:
        raise TokenError("token expired")
    try:
        return MiniPrincipal(
            member_id=uuid.UUID(payload["sub"]),
            openid=str(payload["openid"]),
            org_id=uuid.UUID(payload["org_id"]),
            site_id=uuid.UUID(payload["site_id"]) if payload.get("site_id") else None,
        )
    except (KeyError, ValueError) as exc:
        raise TokenError("missing claims") from exc
