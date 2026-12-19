"""Lambda handler for daily 09:00 IST scheduled job (warranty expiry & overdue refund reminders)."""

from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Any

import boto3
from botocore.exceptions import ClientError

from analytics import ist_today
from config import (
    get_expenses_table_name,
    get_insights_table_name,
    get_sender_email,
    get_ses_region,
    get_user_prefs_table_name,
    get_warranty_items_table_name,
    get_warranty_reminder_days,
)
from db import (
    get_user_prefs,
    query_expenses_by_date_range,
    query_warranty_items_by_expiry,
    record_warranty_reminder_sent,
    scan_distinct_expense_users,
    transition_warranty_expired,
    upsert_insight_preserving_dismissed,
)
from insights_engine import _detect_overdue_refunds
from utils import get_logger, utc_now_iso

logger = get_logger(__name__)


def _get_ses_client(region: str) -> Any:
    return boto3.client("ses", region_name=region)


def _send_ses_email_safe(
    *,
    sender: str,
    recipient: str,
    subject: str,
    body_text: str,
    ses_region: str,
    ses_client: Any | None = None,
) -> str:
    """
    Send a plain-text reminder email via SES, returning an audit status string.
    Handles SES sandbox/unverified MessageRejected gracefully without raising.
    """
    client = ses_client or _get_ses_client(ses_region)
    try:
        client.send_email(
            Source=sender,
            Destination={"ToAddresses": [recipient]},
            Message={
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {"Text": {"Data": body_text, "Charset": "UTF-8"}},
            },
        )
        return "SENT"
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code") or "")
        if code == "MessageRejected":
            return "SES_REJECTED"
        return f"SES_ERROR:{code or 'UNKNOWN'}"
    except Exception:
        return "SES_ERROR"


def _stage_for_days_left(days_left: int, window_days: int) -> str | None:
    if days_left < 0:
        return None
    if days_left <= 7:
        return "URGENT_7D"
    if days_left <= window_days:
        return f"NOTICE_{window_days}D"
    return None


def _process_warranty_reminders(
    today_ist: date,
    now_iso: str,
    *,
    ses_client: Any | None = None,
) -> dict[str, int]:
    warranty_table = get_warranty_items_table_name()
    insights_table = get_insights_table_name()
    prefs_table = os.environ.get("USER_PREFS_TABLE", "").strip()
    window_days = get_warranty_reminder_days()
    cutoff = (today_ist + timedelta(days=window_days)).isoformat()

    candidates = query_warranty_items_by_expiry(
        warranty_table,
        max_expires_on=cutoff,
        status="ACTIVE",
    )

    sender = get_sender_email()
    ses_region = get_ses_region()

    expired_count = 0
    reminded_count = 0
    emailed_count = 0
    error_count = 0
    prefs_cache: dict[str, dict[str, Any] | None] = {}

    for item in candidates:
        user_id = str(item.get("userId") or "")
        warranty_id = str(item.get("warrantyId") or "")
        expires_on_str = str(item.get("expiresOn") or "")[:10]
        if not user_id or not warranty_id or not expires_on_str:
            continue

        try:
            exp_date = date.fromisoformat(expires_on_str)
            days_left = (exp_date - today_ist).days

            if days_left < 0:
                if transition_warranty_expired(warranty_table, user_id, warranty_id, now_iso):
                    expired_count += 1
                continue

            stage = _stage_for_days_left(days_left, window_days)
            if not stage:
                continue

            reminders_sent = item.get("remindersSent") or {}
            if isinstance(reminders_sent, dict) and stage in reminders_sent:
                continue

            item_desc = str(item.get("itemDescription") or "Warranty item")
            vendor = str(item.get("vendorName") or "Unknown vendor")
            severity = "WARNING" if days_left <= 7 else "INFO"
            insight_id = f"WARRANTY_EXPIRING#{warranty_id}#{stage}"

            upsert_insight_preserving_dismissed(
                insights_table,
                user_id,
                insight_id,
                insight_type="WARRANTY_EXPIRING",
                severity=severity,
                data={
                    "title": f"Warranty expiring soon: {item_desc}",
                    "message": (
                        f"Warranty for {item_desc} from {vendor} expires on {expires_on_str} "
                        f"({days_left} day{'s' if days_left != 1 else ''} remaining)."
                    ),
                    "warrantyId": warranty_id,
                    "expenseId": item.get("expenseId"),
                    "expiresOn": expires_on_str,
                    "daysLeft": days_left,
                    "stage": stage,
                    "warrantySource": item.get("warrantySource"),
                },
                created_at=now_iso,
            )

            email_status = "EMAIL_DISABLED"
            if sender and prefs_table:
                if user_id not in prefs_cache:
                    prefs_cache[user_id] = get_user_prefs(prefs_table, user_id)
                prefs = prefs_cache[user_id]
                if not prefs or not bool(prefs.get("reminderOptIn", True)):
                    email_status = "OPTED_OUT"
                elif not prefs.get("email"):
                    email_status = "NO_EMAIL"
                else:
                    email_status = _send_ses_email_safe(
                        sender=sender,
                        recipient=str(prefs["email"]),
                        subject=f"Warranty expiring in {days_left} day(s): {item_desc}",
                        body_text=(
                            f"Your warranty for {item_desc} (vendor: {vendor}) expires on {expires_on_str}.\n"
                            f"Log in to Receipt Agent to view or download your proof."
                        ),
                        ses_region=ses_region,
                        ses_client=ses_client,
                    )
                    if email_status == "SENT":
                        emailed_count += 1

            record_warranty_reminder_sent(
                warranty_table,
                user_id,
                warranty_id,
                stage,
                now_iso,
                email_status=email_status,
            )
            reminded_count += 1
        except Exception as exc:
            error_count += 1
            logger.warning(
                "Error processing warranty reminder item",
                extra={"userId": user_id, "warrantyId": warranty_id, "errorType": type(exc).__name__},
            )

    return {
        "scanned": len(candidates),
        "expired": expired_count,
        "reminded": reminded_count,
        "emailed": emailed_count,
        "errors": error_count,
    }


def _process_overdue_refunds(today_ist: date, now_iso: str, *, ses_client: Any | None = None) -> dict[str, int]:
    """Create weekly REFUND_OVERDUE insights for pending refunds past refundExpectedBy and optionally email."""
    expenses_table = os.environ.get("EXPENSES_TABLE", "").strip()
    insights_table = get_insights_table_name()
    prefs_table = os.environ.get("USER_PREFS_TABLE", "").strip()
    if not expenses_table:
        return {"checkedUsers": 0, "overdueInsights": 0, "emailed": 0}

    sender = get_sender_email()
    ses_region = get_ses_region()
    users = scan_distinct_expense_users(expenses_table)
    overdue_insights = 0
    emailed = 0

    for uid in users:
        try:
            expenses = query_expenses_by_date_range(expenses_table, uid, raw=True)
            overdue_list = _detect_overdue_refunds(expenses, reference_date=today_ist)
            if not overdue_list:
                continue

            for ins in overdue_list:
                upsert_insight_preserving_dismissed(
                    insights_table,
                    uid,
                    ins["insightId"],
                    insight_type=ins["type"],
                    severity=ins["severity"],
                    data=ins["data"],
                    created_at=now_iso,
                )
                overdue_insights += 1

            if sender and prefs_table:
                prefs = get_user_prefs(prefs_table, uid)
                if prefs and bool(prefs.get("reminderOptIn", True)) and prefs.get("email"):
                    summary_lines = [
                        f"- {ins['data']['vendorName']}: {ins['data']['currency']} {ins['data']['amount']} (expected {ins['data']['expectedBy']})"
                        for ins in overdue_list[:10]
                    ]
                    status = _send_ses_email_safe(
                        sender=sender,
                        recipient=str(prefs["email"]),
                        subject=f"Overdue refund reminder: {len(overdue_list)} pending refund(s)",
                        body_text="You have overdue pending refunds:\n\n" + "\n".join(summary_lines),
                        ses_region=ses_region,
                        ses_client=ses_client,
                    )
                    if status == "SENT":
                        emailed += 1
        except Exception as exc:
            logger.warning(
                "Error checking overdue refunds for user",
                extra={"userId": uid, "errorType": type(exc).__name__},
            )

    return {"checkedUsers": len(users), "overdueInsights": overdue_insights, "emailed": emailed}


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Run daily reminder sweep at 09:00 Asia/Kolkata."""
    del event
    today_ist = ist_today()
    now_iso = utc_now_iso()

    warranty_stats = _process_warranty_reminders(today_ist, now_iso)
    refund_stats = _process_overdue_refunds(today_ist, now_iso)

    summary = {
        "dateIST": today_ist.isoformat(),
        "warranty": warranty_stats,
        "refunds": refund_stats,
    }
    logger.info("Completed daily reminders run", extra=summary)
    return summary
