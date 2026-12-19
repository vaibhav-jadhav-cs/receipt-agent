"""Lambda handler for GET/PUT /me/prefs and POST /me/prefs/test-email."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

from analytics import ist_today
from config import (
    DIGEST_ALERT_TYPES,
    TEST_EMAIL_RATE_LIMIT_PER_DAY,
    get_frontend_base_url,
    get_sender_email,
    get_ses_region,
    get_user_prefs_table_name,
)
from db import (
    ensure_user_prefs,
    increment_daily_test_email_counter,
    record_user_email_status,
    update_user_prefs,
)
from notify import send_ses_email_safe
from utils import (
    error_response,
    extract_request_id,
    extract_user_email,
    extract_user_id,
    get_logger,
    guard_not_deleting,
    json_response,
    parse_json_body,
    utc_now_iso,
)

logger = get_logger(__name__)


def _email_config_payload(prefs: dict[str, Any]) -> dict[str, Any]:
    sender = get_sender_email()
    return {
        "configured": bool(sender),
        "sesRegion": get_ses_region(),
        "hasVerifiedUserEmail": bool(prefs.get("email")),
    }


def _handle_test_email(
    user_id: str,
    email: str | None,
    request_id: str | None,
    *,
    ses_client: Any | None = None,
) -> dict[str, Any]:
    table_name = get_user_prefs_table_name()
    now = utc_now_iso()
    prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)

    sender = get_sender_email()
    if not sender:
        return error_response(
            400,
            "EMAIL_NOT_CONFIGURED",
            "Email sending is not enabled on this deployment (SenderEmail parameter is empty).",
        )

    recipient = str(prefs.get("email") or "").strip()
    if not recipient:
        return error_response(
            400,
            "NO_USER_EMAIL",
            "No verified email claim was found in your Cognito session.",
        )

    counters_table = os.environ.get("USAGE_COUNTERS_TABLE", "").strip()
    if counters_table:
        ttl = int((datetime.now(timezone.utc) + timedelta(days=2)).timestamp())
        allowed = increment_daily_test_email_counter(
            counters_table,
            user_id,
            ist_today().isoformat(),
            max_per_day=TEST_EMAIL_RATE_LIMIT_PER_DAY,
            ttl_epoch=ttl,
        )
        if not allowed:
            return error_response(
                429,
                "RATE_LIMIT_EXCEEDED",
                f"Test email limit reached ({TEST_EMAIL_RATE_LIMIT_PER_DAY} per day).",
            )

    settings_url = f"{get_frontend_base_url()}/?page=settings"
    status = send_ses_email_safe(
        sender=sender,
        recipient=recipient,
        subject="Receipt Agent notification test",
        body_text=(
            "This is a test notification from Receipt Agent.\n\n"
            f"Manage preferences in Settings: {settings_url}"
        ),
        body_html=(
            "<html><body style='font-family:Arial,sans-serif;color:#111827;'>"
            "<p>This is a test notification from <strong>Receipt Agent</strong>.</p>"
            "<p style='font-size:12px;color:#6b7280;'>You requested this test email from Settings. "
            f"<a href='{settings_url}'>Manage preferences</a>.</p>"
            "</body></html>"
        ),
        ses_client=ses_client,
    )
    record_user_email_status(table_name, user_id, status=status, sent_at=now)
    updated_prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)

    logger.info(
        "Sent notification test email attempt",
        extra={"requestId": request_id, "userId": user_id, "emailStatus": status},
    )
    return json_response(
        200,
        {
            "emailStatus": status,
            "prefs": updated_prefs,
            "emailConfig": _email_config_payload(updated_prefs),
        },
    )


def lambda_handler(
    event: dict[str, Any],
    _context: Any,
    *,
    ses_client: Any | None = None,
) -> dict[str, Any]:
    """Handle GET /me/prefs, PUT /me/prefs, and POST /me/prefs/test-email."""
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

    http_ctx = (event.get("requestContext") or {}).get("http") or {}
    http_method = (http_ctx.get("method") or event.get("httpMethod") or "").upper()
    blocked = guard_not_deleting(user_id, method=http_method)
    if blocked:
        return blocked
    path = (event.get("rawPath") or http_ctx.get("path") or event.get("path") or "").rstrip("/")

    if http_method == "POST" and path == "/me/prefs/test-email":
        return _handle_test_email(user_id, email, request_id, ses_client=ses_client)

    if http_method == "GET" and path == "/me/prefs":
        prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)
        logger.info(
            "Fetched user preferences",
            extra={
                "requestId": request_id,
                "userId": user_id,
                "monthlySummaryOptIn": prefs.get("monthlySummaryOptIn"),
                "alertDigestOptIn": prefs.get("alertDigestOptIn"),
            },
        )
        return json_response(200, {"prefs": prefs, "emailConfig": _email_config_payload(prefs)})

    if http_method == "PUT" and path == "/me/prefs":
        try:
            body = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))

        if "email" in body or "recipient" in body or "to" in body:
            return error_response(
                400,
                "FORBIDDEN_FIELD",
                "Email address cannot be supplied directly; only your verified Cognito email is used.",
            )

        reminder_opt_in = body.get("reminderOptIn")
        monthly_opt_in = body.get("monthlySummaryOptIn")
        digest_opt_in = body.get("alertDigestOptIn")
        raw_alert_types = body.get("alertTypes")

        if (
            reminder_opt_in is None
            and monthly_opt_in is None
            and digest_opt_in is None
            and raw_alert_types is None
        ):
            return error_response(400, "INVALID_PREFS", "No recognised preference fields provided.")

        for field_name, val in (
            ("reminderOptIn", reminder_opt_in),
            ("monthlySummaryOptIn", monthly_opt_in),
            ("alertDigestOptIn", digest_opt_in),
        ):
            if val is not None and not isinstance(val, bool):
                return error_response(400, "INVALID_PREFS", f"{field_name} must be a boolean.")

        parsed_alert_types: dict[str, bool] | None = None
        if raw_alert_types is not None:
            if not isinstance(raw_alert_types, dict):
                return error_response(400, "INVALID_PREFS", "alertTypes must be an object.")
            invalid_keys = [k for k in raw_alert_types if k not in DIGEST_ALERT_TYPES]
            if invalid_keys:
                return error_response(
                    400,
                    "INVALID_PREFS",
                    f"Unsupported alertTypes keys: {', '.join(invalid_keys)}.",
                )
            for k, v in raw_alert_types.items():
                if not isinstance(v, bool):
                    return error_response(400, "INVALID_PREFS", f"alertTypes.{k} must be a boolean.")
            current_prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)
            parsed_alert_types = {
                **dict(current_prefs.get("alertTypes") or {}),
                **{k: v for k, v in raw_alert_types.items()},
            }

        prefs = update_user_prefs(
            table_name,
            user_id,
            reminder_opt_in=reminder_opt_in,
            monthly_summary_opt_in=monthly_opt_in,
            alert_digest_opt_in=digest_opt_in,
            alert_types=parsed_alert_types,
            email=email,
            now_iso=now,
        )
        logger.info(
            "Updated user preferences",
            extra={
                "requestId": request_id,
                "userId": user_id,
                "monthlySummaryOptIn": prefs.get("monthlySummaryOptIn"),
                "alertDigestOptIn": prefs.get("alertDigestOptIn"),
            },
        )
        return json_response(200, {"prefs": prefs, "emailConfig": _email_config_payload(prefs)})

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported route or HTTP method.")
