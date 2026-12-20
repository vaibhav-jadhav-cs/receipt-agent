"""Lambda handler for daily 09:00 IST scheduled job (insights + unified alert digest email)."""

from __future__ import annotations

import json
import os
import urllib.request
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import boto3
from boto3.dynamodb.conditions import Key

from analytics import ist_today
from config import (
    get_alert_price_increase_min_inr,
    get_expenses_table_name,
    get_insights_table_name,
    get_sender_email,
    get_ses_region,
    get_warranty_items_table_name,
    get_warranty_reminder_days,
)
from db import (
    get_dynamodb_resource,
    query_expenses_by_date_range,
    query_warranty_items_by_expiry,
    record_warranty_reminder_sent,
    scan_all_user_prefs,
    scan_distinct_expense_users,
    transition_warranty_expired,
    upsert_insight_preserving_dismissed,
)
from guidance_engine import compose_guidance_message, compute_guidance_facts
from insights_engine import _detect_overdue_refunds
from notify import send_daily_alert_digest_for_user, send_ses_email_safe
from utils import get_logger, utc_now_iso

logger = get_logger(__name__)


def _send_ses_email_safe(**kwargs: Any) -> str:
    """Backward-compatible alias delegating to notify.send_ses_email_safe."""
    return send_ses_email_safe(**kwargs)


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
) -> dict[str, int]:
    """
    Create in-app WARRANTY_EXPIRING insights and mark expired warranties.
    Email delivery is consolidated into the unified daily alert digest for <=7d urgent items.
    """
    warranty_table = get_warranty_items_table_name()
    insights_table = get_insights_table_name()
    window_days = get_warranty_reminder_days()
    cutoff = (today_ist + timedelta(days=window_days)).isoformat()

    candidates = query_warranty_items_by_expiry(
        warranty_table,
        max_expires_on=cutoff,
        status="ACTIVE",
    )

    sender = get_sender_email()
    expired_count = 0
    reminded_count = 0
    error_count = 0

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

            email_status = "EMAIL_DISABLED" if not sender else ("QUEUED_FOR_DIGEST" if days_left <= 7 else "IN_APP_ONLY")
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
        "emailed": 0,
        "errors": error_count,
    }


def _process_overdue_refunds(today_ist: date, now_iso: str) -> dict[str, int]:
    """Create weekly REFUND_OVERDUE in-app insights; digest delivery happens in _process_daily_digests."""
    expenses_table = os.environ.get("EXPENSES_TABLE", "").strip()
    insights_table = get_insights_table_name()
    if not expenses_table:
        return {"checkedUsers": 0, "overdueInsights": 0}

    users = scan_distinct_expense_users(expenses_table)
    overdue_insights = 0

    for uid in users:
        try:
            expenses = query_expenses_by_date_range(expenses_table, uid, raw=True)
            overdue_list = _detect_overdue_refunds(expenses, reference_date=today_ist)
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
        except Exception as exc:
            logger.warning(
                "Error checking overdue refunds for user",
                extra={"userId": uid, "errorType": type(exc).__name__},
            )

    return {"checkedUsers": len(users), "overdueInsights": overdue_insights}


def _process_daily_digests(
    now_iso: str,
    *,
    ses_client: Any | None = None,
) -> dict[str, int]:
    """Send at most one consolidated alert digest email per opted-in user with unnotified alerts."""
    prefs_table = os.environ.get("USER_PREFS_TABLE", "").strip()
    insights_table = get_insights_table_name()
    counters_table = os.environ.get("USAGE_COUNTERS_TABLE", "").strip()
    sender = get_sender_email()
    if not prefs_table or not sender:
        return {"usersChecked": 0, "digestsSent": 0, "errors": 0}

    all_prefs = scan_all_user_prefs(prefs_table)
    digests_sent = 0
    errors = 0
    min_price_inr = get_alert_price_increase_min_inr()
    ses_region = get_ses_region()

    for pref in all_prefs:
        uid = str(pref.get("userId") or "").strip()
        if not uid:
            continue
        try:
            res = send_daily_alert_digest_for_user(
                uid,
                now_iso=now_iso,
                insights_table=insights_table,
                prefs_table=prefs_table,
                usage_counters_table=counters_table,
                sender_email=sender,
                ses_region=ses_region,
                ses_client=ses_client,
                price_increase_min_inr=min_price_inr,
            )
            if res.get("status") == "SENT":
                digests_sent += 1
        except Exception as exc:
            errors += 1
            logger.warning(
                "Error delivering daily alert digest",
                extra={"userId": uid, "errorType": type(exc).__name__},
            )

    return {"usersChecked": len(all_prefs), "digestsSent": digests_sent, "errors": errors}


_DAY_CODES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _process_weekly_guidance_digests(
    today_ist: date,
    now_iso: str,
    *,
    ses_client: Any | None = None,
    ddb_resource: Any | None = None,
    ssm_client: Any | None = None,
    urlopen_fn: Any | None = None,
    force_run: bool = False,
) -> dict[str, int]:
    """
    Send idempotent weekly Adaptive Guidance digest per user (default Sunday 09:00 IST).
    Channel priority: Telegram (if linked & EnableTelegram=true) -> SES email -> in-app insight.
    Skips users with no new bills in the last 7 days or already sent this ISO week.
    """
    prefs_table = os.environ.get("USER_PREFS_TABLE", "").strip()
    expenses_table = os.environ.get("EXPENSES_TABLE", "").strip()
    insights_table = get_insights_table_name()
    if not prefs_table or not expenses_table:
        return {"usersChecked": 0, "sent": 0, "skipped": 0}

    ddb = ddb_resource or get_dynamodb_resource()
    all_prefs = scan_all_user_prefs(prefs_table)
    today_day = _DAY_CODES[today_ist.weekday()]
    iso_yr, iso_wk, _ = today_ist.isocalendar()
    week_key = f"{iso_yr}-W{iso_wk:02d}"
    seven_days_ago = (today_ist - timedelta(days=7)).isoformat()
    from_date = (today_ist - timedelta(days=400)).isoformat()

    tg_enabled = os.environ.get("ENABLE_TELEGRAM", "false").strip().lower() in ("true", "1", "yes")
    tg_links_table = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
    tg_token_param = os.environ.get("TELEGRAM_BOT_TOKEN_PARAM", "").strip()
    sender_email = get_sender_email()
    ses_region = get_ses_region()

    bot_token = ""
    if tg_enabled and tg_token_param:
        try:
            ssm = ssm_client or boto3.client("ssm")
            bot_token = str((ssm.get_parameter(Name=tg_token_param, WithDecryption=True).get("Parameter") or {}).get("Value") or "").strip()
        except Exception:
            bot_token = ""

    sent = 0
    skipped = 0

    for pref in all_prefs:
        uid = str(pref.get("userId") or "").strip()
        if not uid:
            continue
        if pref.get("guidanceEnabled", True) is False:
            skipped += 1
            continue
        pref_day = str(pref.get("guidanceDay") or "sun").lower()
        if not force_run and pref_day != today_day:
            skipped += 1
            continue
        if pref.get("lastGuidanceDigestWeek") == week_key:
            skipped += 1
            continue

        items = query_expenses_by_date_range(expenses_table, uid, from_date, today_ist.isoformat(), raw=True)
        has_recent_bill = any(str(it.get("invoiceDate") or "")[:10] >= seven_days_ago for it in items)
        if not has_recent_bill:
            skipped += 1
            continue

        lang = str(pref.get("guidanceLanguage") or "en")
        snoozed = list(pref.get("guidanceSnoozedCategories") or [])
        facts = compute_guidance_facts(items, today_ist, snoozed_categories=snoozed)
        message, _ = compose_guidance_message(facts, language=lang)

        channel = str(pref.get("guidanceChannel") or "auto").lower()
        delivered = False

        # Append weekly Autopilot summary when configured and user opted in
        audit_tbl_name = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
        ap_settings = pref.get("autopilotSettings") or {}
        if audit_tbl_name and ap_settings.get("optedIn"):
            from autopilot_policy import compute_autopilot_metrics

            audits = ddb.Table(audit_tbl_name).query(
                KeyConditionExpression=Key("userId").eq(uid),
                ScanIndexForward=False,
                Limit=100,
            ).get("Items") or []
            ap_metrics = compute_autopilot_metrics(audits, len(items), 0)
            message = f"{message}\n{ap_metrics['summaryText']}"

        # 1. Telegram
        if channel in ("auto", "telegram") and tg_enabled and tg_links_table and bot_token:
            links = ddb.Table(tg_links_table).query(
                IndexName="ByUserId",
                KeyConditionExpression=Key("userId").eq(uid),
            ).get("Items") or []
            if links:
                chat_id = links[0].get("chatId")
                buttons = [[{"text": "Why? (3 bills)", "callback_data": "guidance:why"}]]
                if facts.get("items") and facts["items"][0].get("category"):
                    cat = str(facts["items"][0]["category"])[:40]
                    buttons[0].append({"text": "Don't show this again", "callback_data": f"guidance:snooze:{cat}"})
                payload = json.dumps({"chat_id": chat_id, "text": message, "reply_markup": {"inline_keyboard": buttons}}).encode("utf-8")
                req = urllib.request.Request(
                    f"https://api.telegram.org/bot{bot_token}/sendMessage",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                opener = urlopen_fn or urllib.request.urlopen
                try:
                    with opener(req, timeout=8):
                        delivered = True
                except Exception:
                    delivered = False

        # 2. Email fallback
        if not delivered and channel in ("auto", "email") and sender_email and pref.get("email"):
            status = send_ses_email_safe(
                sender_email=sender_email,
                recipient_email=str(pref["email"]),
                subject="Your Weekly Spending Guidance — Receipt Agent",
                text_body=message,
                html_body=f"<p>{message}</p>",
                ses_region=ses_region,
                ses_client=ses_client,
            )
            delivered = status == "SENT"

        # 3. Always record in-app insight
        if insights_table:
            upsert_insight_preserving_dismissed(
                insights_table,
                uid,
                f"GUIDANCE#{week_key}",
                insight_type="WEEKLY_GUIDANCE",
                severity="INFO" if facts["headline_status"] == "NORMAL" else "WARNING",
                data={
                    "title": "Weekly Spending Guidance",
                    "message": message,
                },
                created_at=now_iso,
            )

        ddb.Table(prefs_table).update_item(
            Key={"userId": uid},
            UpdateExpression="SET lastGuidanceDigestWeek = :wk, updatedAt = :now",
            ExpressionAttributeValues={":wk": week_key, ":now": now_iso},
        )
        sent += 1

    return {"usersChecked": len(all_prefs), "sent": sent, "skipped": skipped}


def lambda_handler(
    event: dict[str, Any],
    _context: Any,
    *,
    ses_client: Any | None = None,
) -> dict[str, Any]:
    """Run daily 09:00 Asia/Kolkata in-app insight generation and consolidated alert digest."""
    del event
    today_ist = ist_today()
    now_iso = utc_now_iso()

    warranty_stats = _process_warranty_reminders(today_ist, now_iso)
    refund_stats = _process_overdue_refunds(today_ist, now_iso)
    digest_stats = _process_daily_digests(now_iso, ses_client=ses_client)
    guidance_stats = _process_weekly_guidance_digests(today_ist, now_iso, ses_client=ses_client)

    summary = {
        "dateIST": today_ist.isoformat(),
        "warranty": warranty_stats,
        "refunds": refund_stats,
        "digest": digest_stats,
        "guidance": guidance_stats,
    }
    logger.info("Completed daily reminders & digest run", extra=summary)
    return summary
