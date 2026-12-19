"""Structured logging and API Gateway HTTP API v2 helpers."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any

from config import get_log_level

_STANDARD_RECORD_ATTRS = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys())
_SECRET_QUERY_RE = re.compile(r"([?&](?:key|api_key)=)[^&\s'\"]+", re.IGNORECASE)
_GOOGLE_KEY_RE = re.compile(r"AIza[0-9A-Za-z_-]{20,}")


def redact_sensitive_text(text: Any) -> str:
    """Redact API keys and query credentials from error messages and logs."""
    raw = str(text or "")
    redacted = _SECRET_QUERY_RE.sub(r"\1[REDACTED]", raw)
    return _GOOGLE_KEY_RE.sub("[REDACTED]", redacted)


class JsonFormatter(logging.Formatter):
    """Format log records as single-line JSON for CloudWatch Logs."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_"):
                payload[key] = redact_sensitive_text(value) if isinstance(value, str) else value
        if record.exc_info:
            payload["exception"] = redact_sensitive_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def get_logger(name: str) -> logging.Logger:
    """Return a logger configured with structured JSON output."""
    logger = logging.getLogger(name)
    logger.setLevel(get_log_level())
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    logger.propagate = False
    return logger


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format ending in Z."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def extract_user_id(event: dict[str, Any]) -> str | None:
    """
    Extract the Cognito user subject (`sub`) from API Gateway HTTP API v2 JWT claims.
    Never reads userId from the request body.
    """
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    if not isinstance(claims, dict):
        return None
    sub = claims.get("sub")
    if isinstance(sub, str) and sub.strip():
        return sub.strip()
    return None


def extract_user_email(event: dict[str, Any]) -> str | None:
    """Extract authenticated user's email from Cognito JWT claims when present."""
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    if not isinstance(claims, dict):
        return None
    email = claims.get("email")
    if isinstance(email, str) and email.strip():
        return email.strip()
    return None


def extract_request_id(event: dict[str, Any]) -> str | None:
    """Return the API Gateway request ID if present."""
    request_id = event.get("requestContext", {}).get("requestId")
    return request_id if isinstance(request_id, str) else None


def parse_json_body(event: dict[str, Any]) -> dict[str, Any]:
    """Decode and parse a JSON object body from an API Gateway event."""
    raw_body = event.get("body")
    if raw_body is None or raw_body == "":
        raise ValueError("Request body is required.")
    if event.get("isBase64Encoded"):
        raw_body = base64.b64decode(raw_body).decode("utf-8")
    try:
        parsed = json.loads(raw_body)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError("Request body must be valid JSON.") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Request body must be a JSON object.")
    return parsed


def json_response(status_code: int, body: dict[str, Any]) -> dict[str, Any]:
    """Build an API Gateway HTTP API JSON response."""
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
        },
        "body": json.dumps(body),
    }


def error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    retryable: bool | None = None,
) -> dict[str, Any]:
    """Build a consistent JSON error response."""
    err_obj: dict[str, Any] = {
        "code": code,
        "message": message,
    }
    if retryable is not None:
        err_obj["retryable"] = bool(retryable)
    return json_response(status_code, {"error": err_obj})


def is_account_deleting(user_id: str) -> bool:
    """Return True when `user_id` has an active deletionInProgress lock in UserPrefs."""
    table_name = os.environ.get("USER_PREFS_TABLE", "").strip()
    if not table_name or not user_id:
        return False
    from db import is_user_deletion_in_progress

    return is_user_deletion_in_progress(table_name, user_id)


def guard_not_deleting(
    user_id: str,
    *,
    method: str | None = None,
) -> dict[str, Any] | None:
    """
    Shared request wrapper rejecting write operations with HTTP 423 ACCOUNT_DELETING
    while account deletion is in progress. If `method` is provided, only POST/PUT/PATCH/DELETE are checked.
    """
    if method is not None and method.strip().upper() in ("GET", "HEAD", "OPTIONS"):
        return None
    if is_account_deleting(user_id):
        return error_response(
            423,
            "ACCOUNT_DELETING",
            "Account deletion is in progress. Write operations are disabled.",
        )
    return None
