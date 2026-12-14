"""Signed session token utilities for RideWise Assist authentication."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any

from src.db import AuthContext

DEFAULT_EXPIRY_SECONDS = 60 * 60 * 8  # 8 hours


def _secret_bytes() -> bytes:
    secret = os.getenv("SESSION_SECRET", "ridewise-local-dev-secret")
    return secret.encode("utf-8")


def create_session_token(auth: AuthContext, display_name: str = "") -> str:
    payload = {
        "role": auth.role,
        "customer_id": auth.normalized_customer_id(),
        "display_name": display_name,
        "exp": int(time.time()) + DEFAULT_EXPIRY_SECONDS,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii")
    sig = hmac.new(_secret_bytes(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_session_token(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    b64, sig = token.split(".", 1)
    expected = hmac.new(_secret_bytes(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
    except Exception:
        return None
    if payload.get("exp", 0) < int(time.time()):
        return None
    if payload.get("role") not in ("customer", "support_agent"):
        return None
    return payload
