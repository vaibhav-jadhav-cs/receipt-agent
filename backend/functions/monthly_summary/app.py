"""Lambda handler for monthly summary generation, scheduler run (1st 09:00 IST), and /reports/monthly API."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

from analytics import ist_today
from config import (
    MONTHLY_SEND_RATE_LIMIT_PER_DAY,
    get_expenses_table_name,
    get_monthly_summaries_table_name,
    get_sender_email,
    get_ses_region,
    get_usage_counters_table_name,
    get_user_prefs_table_name,
)
from db import (
    claim_monthly_summary_email_send,
    ensure_user_prefs,
    get_monthly_summary,
    get_user_prefs,
    increment_daily_monthly_send_counter,
    put_monthly_summary_if_not_exists,
    query_monthly_summaries_by_user,
    record_monthly_summary_email_outcome,
    record_user_email_status,
    scan_all_user_prefs,
    scan_distinct_expense_users,
    upsert_monthly_summary,
)
from monthly_reports import load_and_build_monthly_summary, resolve_target_month
from notify import render_monthly_summary_email, send_ses_email_safe
from utils import (
    error_response,
    extract_request_id,
    extract_user_email,
    extract_user_id,
    get_logger,
    guard_not_deleting,
    json_response,
    utc_now_iso,
)

logger = get_logger(__name__)


def run_scheduled_monthly_summaries(
    *,
    month: str | None = None,
    ses_client: Any | None = None,
) -> dict[str, Any]:
    """
    Generate monthly summaries for all opted-in users with >=1 expense in the target month,
    sending at most ONE email per (userId, month) via conditional `emailSentAt` claim.
    One user's failure never halts other users.
    """
    target_month = resolve_target_month(month)
    now = utc_now_iso()
    expenses_tbl = get_expenses_table_name()
    summaries_tbl = get_monthly_summaries_table_name()
    prefs_tbl = get_user_prefs_table_name()
    budgets_tbl = os.environ.get("BUDGETS_TABLE", "").strip()
    warranty_tbl = os.environ.get("WARRANTY_ITEMS_TABLE", "").strip()
    price_items_tbl = os.environ.get("PRICE_ITEMS_TABLE", "").strip()
    price_obs_tbl = os.environ.get("PRICE_OBSERVATIONS_TABLE", "").strip()
    insights_tbl = os.environ.get("INSIGHTS_TABLE", "").strip()

    sender = get_sender_email()
    ses_region = get_ses_region()

    # Combine users from both Expenses and UserPrefs (paginated helpers)
    user_ids = sorted(
        set(scan_distinct_expense_users(expenses_tbl))
        | {str(p.get("userId") or "") for p in scan_all_user_prefs(prefs_tbl) if p.get("userId")}
    )

    generated = 0
    emailed = 0
    skipped_empty = 0
    skipped_opted_out = 0
    skipped_already_sent = 0
    errors = 0

    for uid in user_ids:
        try:
            prefs = get_user_prefs(prefs_tbl, uid)
            if prefs and not bool(prefs.get("monthlySummaryOptIn", True)):
                skipped_opted_out += 1
                continue

            existing = get_monthly_summary(summaries_tbl, uid, target_month)
            if existing is None:
                report = load_and_build_monthly_summary(
                    uid,
                    target_month,
                    expenses_table=expenses_tbl,
                    budgets_table=budgets_tbl,
                    warranty_table=warranty_tbl,
                    price_items_table=price_items_tbl,
                    price_obs_table=price_obs_tbl,
                    insights_table=insights_tbl,
                    use_ai_narrative=True,
                )
                if int(report.get("expenseCount") or 0) == 0:
                    skipped_empty += 1
                    continue
                report["generatedAt"] = now
                report["updatedAt"] = now
                created = put_monthly_summary_if_not_exists(summaries_tbl, report)
                if created:
                    generated += 1
                stored = get_monthly_summary(summaries_tbl, uid, target_month) or report
            else:
                stored = existing
                if int(stored.get("expenseCount") or 0) == 0:
                    skipped_empty += 1
                    continue

            if not sender:
                continue
            recipient = str((prefs or {}).get("email") or "").strip()
            if not recipient:
                continue

            if not claim_monthly_summary_email_send(summaries_tbl, uid, target_month, now):
                skipped_already_sent += 1
                continue

            subject, body_text, body_html = render_monthly_summary_email(stored)
            status = send_ses_email_safe(
                sender=sender,
                recipient=recipient,
                subject=subject,
                body_text=body_text,
                body_html=body_html,
                ses_region=ses_region,
                ses_client=ses_client,
            )
            record_monthly_summary_email_outcome(
                summaries_tbl,
                uid,
                target_month,
                email_status=status,
                sent_at=now,
            )
            record_user_email_status(prefs_tbl, uid, status=status, sent_at=now)
            if status == "SENT":
                emailed += 1
        except Exception as exc:
            errors += 1
            logger.warning(
                "Error generating monthly summary for user",
                extra={"userId": uid, "month": target_month, "errorType": type(exc).__name__},
            )

    summary_stats = {
        "month": target_month,
        "usersScanned": len(user_ids),
        "generated": generated,
        "emailed": emailed,
        "skippedEmpty": skipped_empty,
        "skippedOptedOut": skipped_opted_out,
        "skippedAlreadySent": skipped_already_sent,
        "errors": errors,
    }
    logger.info("Completed monthly summary run", extra=summary_stats)
    return summary_stats


def _handle_get_reports(
    user_id: str,
    params: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    summaries_tbl = get_monthly_summaries_table_name()
    sender_configured = bool(get_sender_email())
    raw_month = str(params.get("month") or "").strip()

    if not raw_month:
        items = query_monthly_summaries_by_user(summaries_tbl, user_id)
        months = [
            {
                "month": it.get("month"),
                "expenseCount": it.get("expenseCount", 0),
                "currencies": it.get("currencies") or [],
                "narrativeSource": it.get("narrativeSource", "TEMPLATE"),
                "emailSentAt": it.get("emailSentAt"),
                "emailStatus": it.get("emailStatus"),
                "generatedAt": it.get("generatedAt"),
            }
            for it in items
        ]
        logger.info(
            "Listed monthly reports",
            extra={"requestId": request_id, "userId": user_id, "count": len(months)},
        )
        return json_response(200, {"months": months, "emailConfigured": sender_configured})

    try:
        target_month = resolve_target_month(raw_month)
    except ValueError as exc:
        return error_response(400, "INVALID_MONTH", str(exc))

    report = get_monthly_summary(summaries_tbl, user_id, target_month)
    if not report:
        return error_response(404, "NOT_FOUND", f"No monthly summary stored for {target_month}.")

    logger.info(
        "Fetched monthly summary report",
        extra={"requestId": request_id, "userId": user_id, "month": target_month},
    )
    return json_response(200, {"report": report, "emailConfigured": sender_configured})


def _handle_send_monthly_report(
    user_id: str,
    email: str | None,
    params: dict[str, Any],
    request_id: str | None,
    *,
    ses_client: Any | None = None,
) -> dict[str, Any]:
    raw_month = str(params.get("month") or "").strip()
    try:
        target_month = resolve_target_month(raw_month or None)
    except ValueError as exc:
        return error_response(400, "INVALID_MONTH", str(exc))

    now = utc_now_iso()
    summaries_tbl = get_monthly_summaries_table_name()
    prefs_tbl = get_user_prefs_table_name()
    counters_tbl = get_usage_counters_table_name()

    utc_now = datetime.now(timezone.utc)
    ttl = int((utc_now + timedelta(days=2)).timestamp())
    if not increment_daily_monthly_send_counter(
        counters_tbl,
        user_id,
        ist_today().isoformat(),
        max_per_day=MONTHLY_SEND_RATE_LIMIT_PER_DAY,
        ttl_epoch=ttl,
    ):
        return error_response(
            429,
            "RATE_LIMIT_EXCEEDED",
            f"Monthly report email limit reached ({MONTHLY_SEND_RATE_LIMIT_PER_DAY} per day).",
        )

    prefs = ensure_user_prefs(prefs_tbl, user_id, email=email, now_iso=now)
    report = get_monthly_summary(summaries_tbl, user_id, target_month)
    if report is None:
        report = load_and_build_monthly_summary(
            user_id,
            target_month,
            expenses_table=get_expenses_table_name(),
            budgets_table=os.environ.get("BUDGETS_TABLE", "").strip(),
            warranty_table=os.environ.get("WARRANTY_ITEMS_TABLE", "").strip(),
            price_items_table=os.environ.get("PRICE_ITEMS_TABLE", "").strip(),
            price_obs_table=os.environ.get("PRICE_OBSERVATIONS_TABLE", "").strip(),
            insights_table=os.environ.get("INSIGHTS_TABLE", "").strip(),
            use_ai_narrative=True,
        )
        report["generatedAt"] = now
        report["updatedAt"] = now
        upsert_monthly_summary(summaries_tbl, report)
        report = get_monthly_summary(summaries_tbl, user_id, target_month) or report

    sender = get_sender_email()
    if not sender:
        return json_response(
            200,
            {
                "report": report,
                "emailStatus": "EMAIL_DISABLED",
                "emailConfigured": False,
                "message": "Report generated, but SES SenderEmail is not configured on this deployment.",
            },
        )

    recipient = str(prefs.get("email") or "").strip()
    if not recipient:
        return error_response(
            400,
            "NO_USER_EMAIL",
            "No verified email address found in your profile.",
        )

    subject, body_text, body_html = render_monthly_summary_email(report)
    status = send_ses_email_safe(
        sender=sender,
        recipient=recipient,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        ses_client=ses_client,
    )
    record_monthly_summary_email_outcome(
        summaries_tbl,
        user_id,
        target_month,
        email_status=status,
        sent_at=now,
    )
    record_user_email_status(prefs_tbl, user_id, status=status, sent_at=now)
    updated_report = get_monthly_summary(summaries_tbl, user_id, target_month) or report

    logger.info(
        "Processed on-demand monthly report send",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "month": target_month,
            "emailStatus": status,
            "narrativeSource": updated_report.get("narrativeSource"),
        },
    )
    return json_response(
        200,
        {
            "report": updated_report,
            "emailStatus": status,
            "emailConfigured": True,
        },
    )


def lambda_handler(
    event: dict[str, Any],
    _context: Any,
    *,
    ses_client: Any | None = None,
) -> dict[str, Any]:
    """Handle EventBridge scheduled runs AND JWT-authorised /reports/monthly HTTP endpoints."""
    http_ctx = (event.get("requestContext") or {}).get("http")
    is_http = bool(http_ctx or event.get("httpMethod") or event.get("rawPath"))
    if not is_http:
        return run_scheduled_monthly_summaries(
            month=event.get("month") if isinstance(event, dict) else None,
            ses_client=ses_client,
        )

    request_id = extract_request_id(event)
    try:
        user_id = extract_user_id(event)
    except ValueError as exc:
        return error_response(401, "UNAUTHORIZED", str(exc))
    if not user_id:
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user subject.")

    email = extract_user_email(event)
    method = ((http_ctx or {}).get("method") or event.get("httpMethod") or "").upper()
    blocked = guard_not_deleting(user_id, method=method)
    if blocked:
        return blocked
    path = (event.get("rawPath") or (http_ctx or {}).get("path") or event.get("path") or "").rstrip("/")
    params = event.get("queryStringParameters") or {}

    if method == "GET" and path == "/reports/monthly":
        return _handle_get_reports(user_id, params, request_id)
    if method == "POST" and path == "/reports/monthly/send":
        return _handle_send_monthly_report(user_id, email, params, request_id, ses_client=ses_client)
    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported HTTP method.")
