"""Lambda handler for GET/PUT /me/prefs (user notification & email preferences)."""

from __future__ import annotations

from typing import Any

from config import get_user_prefs_table_name
from db import ensure_user_prefs, update_user_prefs
from utils import (
    error_response,
    extract_request_id,
    extract_user_email,
    extract_user_id,
    get_logger,
    json_response,
    parse_json_body,
    utc_now_iso,
)

logger = get_logger(__name__)


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Handle GET /me/prefs and PUT /me/prefs."""
    request_id = extract_request_id(event)
    try:
        user_id = extract_user_id(event)
    except ValueError as exc:
        return error_response(401, "UNAUTHORIZED", str(exc))
    if not user_id:
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user subject.")

    email = extract_user_email(event)
    table_name = get_user_prefs_table_name()
    now = utc_now_iso()

    http_method = (
        (event.get("requestContext") or {}).get("http", {}).get("method")
        or event.get("httpMethod")
        or ""
    ).upper()

    if http_method == "GET":
        prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)
        logger.info(
            "Fetched user preferences",
            extra={"requestId": request_id, "userId": user_id, "reminderOptIn": prefs.get("reminderOptIn")},
        )
        return json_response(200, {"prefs": prefs})

    if http_method == "PUT":
        try:
            body = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))

        if "reminderOptIn" not in body or not isinstance(body["reminderOptIn"], bool):
            return error_response(400, "INVALID_PREFS", "reminderOptIn must be a boolean.")

        prefs = update_user_prefs(
            table_name,
            user_id,
            reminder_opt_in=body["reminderOptIn"],
            email=email,
            now_iso=now,
        )
        logger.info(
            "Updated user preferences",
            extra={"requestId": request_id, "userId": user_id, "reminderOptIn": prefs.get("reminderOptIn")},
        )
        return json_response(200, {"prefs": prefs})

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported HTTP method.")
