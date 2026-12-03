"""One-line JSON logging for the control service.

Every record is a single JSON object on stdout, suitable for ``docker logs`` and
Loki. Request bodies, prompts and secrets are never logged: secret-looking field
names and ``key=value`` fragments in text are redacted.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

REDACTED = "[REDACTED]"

_WRITE_LOCK = threading.Lock()

SECRET_KEYS = {
    "authorization",
    "api_key",
    "apikey",
    "api-key",
    "token",
    "access_token",
    "refresh_token",
    "password",
    "secret",
}

# "Authorization: Bearer x", "api_key=x", "token: x" inside free-form text.
_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(authorization)\s*[:=]\s*(?:bearer\s+)?\S+"),
    re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret)"
        r"\s*[:=]\s*\S+"
    ),
)

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def utc_now() -> str:
    """UTC timestamp in the form ``2026-12-03T12:00:00Z``."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact_text(value: Any) -> str:
    text = str(value)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda match: f"{match.group(1)}={REDACTED}", text)
    return text


def _is_secret(key: str) -> bool:
    return key.strip().lower().replace("-", "_") in SECRET_KEYS


def _redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        return redact_fields(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_fields(fields: dict[str, Any]) -> dict[str, Any]:
    redacted: dict[str, Any] = {}
    for key, value in fields.items():
        if _is_secret(key):
            redacted[key] = REDACTED
        else:
            redacted[key] = _redact_value(value)
    return redacted


def log_event(
    level: str,
    component: str,
    op: str,
    message: str | None = None,
    **fields: Any,
) -> None:
    """Write one JSON log record to stdout."""
    record: dict[str, Any] = {
        "ts": utc_now(),
        "level": level,
        "component": component,
        "op": op,
    }
    if message:
        record["message"] = redact_text(message)
    reserved = {"ts", "level", "component", "op", "message"}
    extra = {key: value for key, value in fields.items() if key not in reserved}
    record.update(redact_fields(extra))
    line = json.dumps(record, ensure_ascii=False, default=str)
    # One write per record under a lock: thread interleaving cannot split a
    # record across lines and break the one-line-one-JSON invariant.
    with _WRITE_LOCK:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def new_request_id() -> str:
    return uuid.uuid4().hex


def clean_request_id(value: str | None) -> str:
    """Accept a caller-supplied request ID or generate one.

    Anything outside ``[A-Za-z0-9._:-]`` is rejected, so a header cannot inject
    newlines or unbounded text into the logs.
    """
    if value and _REQUEST_ID_PATTERN.match(value):
        return value
    return new_request_id()
