"""Telegram bot webhook handler for Receipt Agent."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from analytics import ist_today
from autopilot_policy import format_inr_indian
from config import ALLOWED_CONTENT_TYPES, EXT_TO_CONTENT_TYPE, MAX_UPLOAD_SIZE_BYTES, ReceiptStatus
from db import sanitize_for_dynamodb
from guidance_engine import compose_deterministic_message, compute_guidance_facts
from llm_provider import transcribe_audio
from models import ReceiptRecord, build_receipt_s3_key
from one_tap_outputs import should_auto_close_batch, summarize_batch_progress
from telegram_cards import (
    DEFAULT_QUICK_CATEGORIES,
    escape_telegram_html,
    format_line_items_details,
    validate_receipt_file_bytes,
)
from telegram_commands import (
    build_help_text,
    build_menu_keyboard,
    create_manual_draft_item,
    is_feature_enabled,
    is_write_intent_text,
    parse_manual_bill_text,
    query_budget_summary,
    query_due_summary,
    query_gst_summary,
    query_recent_bills,
    undo_latest_autopilot,
)
from utils import error_response, get_logger, json_response, safe_log, utc_now_iso

logger = get_logger(__name__)

_SECRET_CACHE: dict[str, str] = {}


def reset_secret_cache() -> None:
    """Clear cached SSM secrets (intended for unit tests)."""
    _SECRET_CACHE.clear()


def _get_ssm_secret(param_env_var: str, *, ssm_client: Any | None = None) -> str:
    """Fetch and cache a SecureString parameter from SSM Parameter Store."""
    param_name = os.environ.get(param_env_var, "").strip()
    if not param_name:
        raise RuntimeError(f"Missing required environment variable: {param_env_var}")
    if param_name in _SECRET_CACHE:
        return _SECRET_CACHE[param_name]

    client = ssm_client or boto3.client("ssm")
    resp = client.get_parameter(Name=param_name, WithDecryption=True)
    value = str((resp.get("Parameter") or {}).get("Value") or "").strip()
    if not value:
        raise RuntimeError(f"SSM parameter is empty: {param_name}")
    _SECRET_CACHE[param_name] = value
    return value


def _extract_header_case_insensitive(headers: dict[str, Any] | None, target: str) -> str:
    if not isinstance(headers, dict):
        return ""
    target_lower = target.lower()
    for key, val in headers.items():
        if str(key).lower() == target_lower:
            return str(val or "").strip()
    return ""


def _bot_username() -> str:
    return os.environ.get("TELEGRAM_BOT_USERNAME", "ReceiptAgentBot").strip().lstrip("@") or "ReceiptAgentBot"


def _telegram_api_post(
    method: str,
    body: dict[str, Any],
    bot_token: str,
    *,
    urlopen_fn: Any | None = None,
) -> dict[str, Any] | None:
    """POST to Telegram Bot API without ever logging token or payload text."""
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urlopen_fn or urllib.request.urlopen
    try:
        with opener(req, timeout=8) as resp:
            status = getattr(resp, "status", 200)
            if not (200 <= int(status) < 300):
                return None
            raw = resp.read().decode("utf-8") if hasattr(resp, "read") else "{}"
            return json.loads(raw) if raw.strip() else {"ok": True}
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError):
        safe_log(logger, "WARNING", "telegram_send_failed", extra={"method": method})
        return None


def _send_telegram_message(
    chat_id: int | str,
    text: str,
    bot_token: str,
    *,
    reply_markup: dict[str, Any] | None = None,
    parse_mode: str | None = None,
    urlopen_fn: Any | None = None,
) -> bool:
    """Send a reply via Telegram Bot sendMessage API without ever logging token or text."""
    body: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if reply_markup:
        body["reply_markup"] = reply_markup
    if parse_mode:
        body["parse_mode"] = parse_mode
    res = _telegram_api_post("sendMessage", body, bot_token, urlopen_fn=urlopen_fn)
    return bool(res)


def _send_telegram_message_with_id(
    chat_id: int | str,
    text: str,
    bot_token: str,
    *,
    reply_markup: dict[str, Any] | None = None,
    parse_mode: str | None = None,
    urlopen_fn: Any | None = None,
) -> str | None:
    """Send a message and return its Telegram message_id as a string if available."""
    body: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if reply_markup:
        body["reply_markup"] = reply_markup
    if parse_mode:
        body["parse_mode"] = parse_mode
    res = _telegram_api_post("sendMessage", body, bot_token, urlopen_fn=urlopen_fn)
    if isinstance(res, dict):
        msg_id = (res.get("result") or {}).get("message_id")
        if msg_id is not None:
            return str(msg_id)
    return None


def _edit_telegram_message(
    chat_id: int | str,
    message_id: str | int,
    text: str,
    bot_token: str,
    *,
    reply_markup: dict[str, Any] | None = None,
    parse_mode: str | None = None,
    urlopen_fn: Any | None = None,
) -> bool:
    try:
        mid: int | str = int(message_id)
    except (TypeError, ValueError):
        mid = message_id
    body: dict[str, Any] = {"chat_id": chat_id, "message_id": mid, "text": text}
    if reply_markup:
        body["reply_markup"] = reply_markup
    if parse_mode:
        body["parse_mode"] = parse_mode
    res = _telegram_api_post("editMessageText", body, bot_token, urlopen_fn=urlopen_fn)
    return bool(res)


def _answer_callback_query(
    callback_query_id: str | None,
    bot_token: str,
    *,
    text: str | None = None,
    urlopen_fn: Any | None = None,
) -> None:
    if not callback_query_id:
        return
    body: dict[str, Any] = {"callback_query_id": callback_query_id}
    if text:
        body["text"] = text[:180]
    _telegram_api_post("answerCallbackQuery", body, bot_token, urlopen_fn=urlopen_fn)


def _claim_telegram_update(update_id: Any, *, ddb_resource: Any | None = None) -> bool:
    """Atomically claim update_id in TelegramLinkCodesTable (TTL 24h) so retries never duplicate."""
    if update_id is None:
        return True
    codes_table_name = os.environ.get("TELEGRAM_LINK_CODES_TABLE", "").strip()
    if not codes_table_name:
        return True
    ddb = ddb_resource or boto3.resource("dynamodb")
    now_epoch = int(time.time())
    try:
        ddb.Table(codes_table_name).put_item(
            Item={
                "code": f"UPD#{update_id}",
                "ttl": now_epoch + 86400,
                "createdAt": utc_now_iso(),
            },
            ConditionExpression="attribute_not_exists(code)",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        return True


def _get_linked_user_id(chat_id: str, *, ddb_resource: Any | None = None) -> str | None:
    table_name = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
    if not table_name:
        return None
    ddb = ddb_resource or boto3.resource("dynamodb")
    resp = ddb.Table(table_name).get_item(Key={"chatId": chat_id})
    item = resp.get("Item")
    if not item:
        return None
    user_id = str(item.get("userId") or "").strip()
    return user_id or None


def _unlink_chat(chat_id: str, *, ddb_resource: Any | None = None) -> bool:
    table_name = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
    if not table_name:
        return False
    ddb = ddb_resource or boto3.resource("dynamodb")
    table = ddb.Table(table_name)
    existing = table.get_item(Key={"chatId": chat_id}).get("Item")
    if not existing:
        return False
    table.delete_item(Key={"chatId": chat_id})
    return True


def _query_month_summary(user_id: str, *, ddb_resource: Any | None = None) -> str:
    table_name = os.environ.get("EXPENSES_TABLE", "").strip()
    if not table_name:
        return "Summary is currently unavailable."
    today = ist_today()
    month_start = f"{today.year:04d}-{today.month:02d}-01"
    month_end = f"{today.year:04d}-{today.month:02d}-31"
    ddb = ddb_resource or boto3.resource("dynamodb")
    table = ddb.Table(table_name)

    totals: dict[str, Decimal] = {}
    count = 0
    kwargs: dict[str, Any] = {
        "IndexName": "ByDate",
        "KeyConditionExpression": Key("userId").eq(user_id) & Key("invoiceDate").between(month_start, month_end),
    }
    while True:
        resp = table.query(**kwargs)
        for item in resp.get("Items") or []:
            if item.get("status") not in ("VALIDATED", "CONFIRMED"):
                continue
            count += 1
            cur = str(item.get("currency") or "INR")
            amt = Decimal(str(item.get("total") or "0"))
            totals[cur] = totals.get(cur, Decimal("0")) + amt
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key

    if count == 0:
        return f"This month ({today.year:04d}-{today.month:02d}): 0 confirmed/validated expenses."
    formatted = ", ".join(f"{cur} {amt:.2f}" for cur, amt in sorted(totals.items()))
    return f"This month ({today.year:04d}-{today.month:02d}): {count} expense(s), total {formatted}."


def _query_subscriptions_summary(user_id: str, *, ddb_resource: Any | None = None) -> str:
    table_name = os.environ.get("SUBSCRIPTIONS_TABLE", "").strip()
    if not table_name:
        return "Subscriptions lookup is currently unavailable."
    ddb = ddb_resource or boto3.resource("dynamodb")
    resp = ddb.Table(table_name).query(KeyConditionExpression=Key("userId").eq(user_id))
    active = [it for it in (resp.get("Items") or []) if it.get("status") == "ACTIVE"]
    return f"Active subscriptions: {len(active)}."


def _query_warranties_summary(user_id: str, *, ddb_resource: Any | None = None) -> str:
    table_name = os.environ.get("WARRANTY_ITEMS_TABLE", "").strip()
    if not table_name:
        return "Warranty vault lookup is currently unavailable."
    ddb = ddb_resource or boto3.resource("dynamodb")
    resp = ddb.Table(table_name).query(KeyConditionExpression=Key("userId").eq(user_id))
    active = [it for it in (resp.get("Items") or []) if it.get("status") == "ACTIVE"]
    return f"Active warranties tracked: {len(active)}."


def _not_linked_message(bot_username: str) -> str:
    return (
        f"Your Telegram chat is not linked to a Receipt Agent account yet.\n"
        f"Open Settings in the Receipt Agent web app to link @{bot_username}, "
        "then try this command again."
    )


def _redeem_link_code(
    code: str,
    chat_id: str,
    *,
    ddb_resource: Any | None = None,
) -> tuple[bool, str]:
    """Validate and atomically consume a single-use link code, saving chatId -> userId."""
    codes_table_name = os.environ.get("TELEGRAM_LINK_CODES_TABLE", "").strip()
    links_table_name = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
    if not codes_table_name or not links_table_name:
        return False, "Account linking is not configured on this deployment."

    clean_code = code.strip().upper()
    if not clean_code or not clean_code.isalnum() or len(clean_code) > 16:
        return False, "This link code is invalid or has expired. Generate a new code in Settings."

    ddb = ddb_resource or boto3.resource("dynamodb")
    codes_table = ddb.Table(codes_table_name)
    item = codes_table.get_item(Key={"code": clean_code}).get("Item")
    if not item:
        return False, "This link code is invalid or has expired. Generate a new code in Settings."

    now_epoch = int(time.time())
    ttl_val = int(item.get("ttl") or 0)
    if item.get("used") or ttl_val <= now_epoch:
        return False, "This link code is invalid or has expired. Generate a new code in Settings."

    user_id = str(item.get("userId") or "").strip()
    if not user_id:
        return False, "This link code is invalid or has expired. Generate a new code in Settings."

    try:
        codes_table.update_item(
            Key={"code": clean_code},
            UpdateExpression="SET #u = :t, usedAt = :now",
            ConditionExpression="attribute_exists(code) AND (attribute_not_exists(#u) OR #u = :f)",
            ExpressionAttributeNames={"#u": "used"},
            ExpressionAttributeValues={":t": True, ":f": False, ":now": utc_now_iso()},
        )
    except ClientError:
        return False, "This link code has already been used. Generate a new code in Settings."

    ddb.Table(links_table_name).put_item(
        Item={
            "chatId": chat_id,
            "userId": user_id,
            "linkedAt": utc_now_iso(),
        }
    )
    safe_log(logger, "INFO", "telegram_chat_linked", extra={"userId": user_id})
    return True, (
        "Your Telegram chat is now linked to your Receipt Agent account!\n"
        "Try /summary, /subscriptions, /warranties, or /help."
    )


def _build_guidance_for_user(user_id: str, *, ddb_resource: Any | None = None) -> tuple[str, dict[str, Any]]:
    ddb = ddb_resource or boto3.resource("dynamodb")
    today = ist_today()
    from_date = (today - timedelta(days=400)).isoformat()
    to_date = today.isoformat()

    prefs_table = os.environ.get("USER_PREFS_TABLE", "").strip()
    lang = "en"
    snoozed: list[str] = []
    if prefs_table:
        pref = ddb.Table(prefs_table).get_item(Key={"userId": user_id}).get("Item") or {}
        lang = str(pref.get("guidanceLanguage") or "en")
        snoozed = list(pref.get("guidanceSnoozedCategories") or [])

    exp_table = os.environ.get("EXPENSES_TABLE", "").strip()
    items: list[dict[str, Any]] = []
    if exp_table:
        kwargs: dict[str, Any] = {
            "IndexName": "ByDate",
            "KeyConditionExpression": Key("userId").eq(user_id) & Key("invoiceDate").between(from_date, to_date),
        }
        while True:
            resp = ddb.Table(exp_table).query(**kwargs)
            items.extend(resp.get("Items") or [])
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key

    facts = compute_guidance_facts(items, today, snoozed_categories=snoozed)
    msg = compose_deterministic_message(facts, language=lang)
    return msg, facts


def _handle_guidance_callback(
    callback_query: dict[str, Any],
    bot_token: str,
    *,
    ddb_resource: Any | None = None,
    urlopen_fn: Any | None = None,
) -> None:
    data = str(callback_query.get("data") or "")
    msg_obj = callback_query.get("message") or {}
    chat_id = (msg_obj.get("chat") or {}).get("id")
    if chat_id is None:
        return
    user_id = _get_linked_user_id(str(chat_id), ddb_resource=ddb_resource)
    if not user_id:
        _send_telegram_message(chat_id, _not_linked_message(_bot_username()), bot_token, urlopen_fn=urlopen_fn)
        return

    if data == "guidance:why":
        _msg, facts = _build_guidance_for_user(user_id, ddb_resource=ddb_resource)
        bills = (facts.get("why_bills") or [])[:3]
        if not bills:
            reply = "No recent bills found for this week."
        else:
            lines = ["Top bills behind this week's guidance:"]
            for b in bills:
                lines.append(f"- {b['vendorName']}: {b['amountFormatted']} ({b['category']}, {b['invoiceDate']})")
            reply = "\n".join(lines)
        _send_telegram_message(chat_id, reply, bot_token, urlopen_fn=urlopen_fn)




def _format_autopilot_telegram_reply(
    vendor_name: str,
    total_inr: str,
    category: str,
    approved: bool,
    audit_id: str | None = None,
    expense_id: str | None = None,
    reasons: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Format single-message Autopilot result with [Undo] and [Edit] inline buttons."""
    status_line = "✅ Auto-approved" if approved else "⚠️ Needs your decision"
    text = f"Saved: {vendor_name} ₹{total_inr} ({category}). {status_line}"
    if not approved and reasons:
        bullets = [
            f"• {str(r.get('humanSentence') or r.get('code') or '').strip()}"
            for r in reasons
            if isinstance(r, dict) and (r.get("humanSentence") or r.get("code"))
        ]
        if bullets:
            text += "\nHeld back because:\n" + "\n".join(bullets)
    buttons: list[dict[str, str]] = []
    if approved and audit_id:
        buttons.append({"text": "Undo", "callback_data": f"autopilot:undo:{audit_id}"})
    if expense_id:
        buttons.append({"text": "Edit", "callback_data": f"autopilot:edit:{expense_id}"})
    markup = {"inline_keyboard": [buttons]} if buttons else None
    return text, markup


def _handle_autopilot_callback(
    callback_query: dict[str, Any],
    bot_token: str,
    *,
    ddb_resource: Any | None = None,
    urlopen_fn: Any | None = None,
) -> None:
    data = str(callback_query.get("data") or "")
    msg_obj = callback_query.get("message") or {}
    chat_id = (msg_obj.get("chat") or {}).get("id")
    if chat_id is None:
        return
    user_id = _get_linked_user_id(str(chat_id), ddb_resource=ddb_resource)
    if not user_id:
        _send_telegram_message(chat_id, _not_linked_message(_bot_username()), bot_token, urlopen_fn=urlopen_fn)
        return

    ddb = ddb_resource or boto3.resource("dynamodb")
    if data.startswith("autopilot:undo:"):
        audit_id = data.split("autopilot:undo:", 1)[1].strip()
        audit_tbl = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
        if not audit_tbl or not audit_id:
            _send_telegram_message(chat_id, "Could not undo this action.", bot_token, urlopen_fn=urlopen_fn)
            return
        rec = ddb.Table(audit_tbl).get_item(Key={"userId": user_id, "auditId": audit_id}).get("Item")
        if not rec or rec.get("undone"):
            _send_telegram_message(chat_id, "Action not found or already undone.", bot_token, urlopen_fn=urlopen_fn)
            return
        target_table = str(rec.get("targetTable") or "")
        target_key = rec.get("targetKey") or {}
        before = rec.get("before") or {}
        if target_table and target_key and str(target_key.get("userId") or "") == user_id and before:
            expr_parts: list[str] = []
            names: dict[str, str] = {}
            values: dict[str, Any] = {}
            for idx, (k, v) in enumerate(before.items()):
                if k in target_key:
                    continue
                names[f"#k{idx}"] = k
                values[f":v{idx}"] = sanitize_for_dynamodb(v)
                expr_parts.append(f"#k{idx} = :v{idx}")
            if expr_parts:
                ddb.Table(target_table).update_item(
                    Key=target_key,
                    UpdateExpression="SET " + ", ".join(expr_parts),
                    ExpressionAttributeNames=names,
                    ExpressionAttributeValues=values,
                )
        ddb.Table(audit_tbl).update_item(
            Key={"userId": user_id, "auditId": audit_id},
            UpdateExpression="SET undone = :u, undoneAt = :now",
            ExpressionAttributeValues={":u": True, ":now": utc_now_iso()},
        )
        _send_telegram_message(chat_id, "Undone! Restored the previous state.", bot_token, urlopen_fn=urlopen_fn)
        return

    if data.startswith("autopilot:edit:"):
        eid = data.split("autopilot:edit:", 1)[1].strip()
        _send_telegram_message(
            chat_id,
            f"Open Review Queue in Receipt Agent to edit expense {eid[:8]}.",
            bot_token,
            urlopen_fn=urlopen_fn,
        )
        return

    if data.startswith("guidance:snooze:"):
        cat = data.split("guidance:snooze:", 1)[1].strip()
        prefs_table = os.environ.get("USER_PREFS_TABLE", "").strip()
        if prefs_table and cat:
            ddb = ddb_resource or boto3.resource("dynamodb")
            pref = ddb.Table(prefs_table).get_item(Key={"userId": user_id}).get("Item") or {}
            existing = [c for c in (pref.get("guidanceSnoozedCategories") or []) if str(c).lower() != cat.lower()]
            existing.append(cat)
            ddb.Table(prefs_table).update_item(
                Key={"userId": user_id},
                UpdateExpression="SET guidanceSnoozedCategories = :s, updatedAt = :now",
                ExpressionAttributeValues={":s": existing, ":now": utc_now_iso()},
            )
            _send_telegram_message(
                chat_id,
                f"Got it — snoozed '{cat}' guidance alerts.",
                bot_token,
                urlopen_fn=urlopen_fn,
            )


def _handle_batch_callback(
    callback_query: dict[str, Any],
    bot_token: str,
    *,
    ddb_resource: Any | None = None,
    urlopen_fn: Any | None = None,
) -> None:
    data = str(callback_query.get("data") or "")
    msg_obj = callback_query.get("message") or {}
    chat_id = (msg_obj.get("chat") or {}).get("id")
    if chat_id is None:
        return
    user_id = _get_linked_user_id(str(chat_id), ddb_resource=ddb_resource)
    if not user_id:
        _send_telegram_message(chat_id, _not_linked_message(_bot_username()), bot_token, urlopen_fn=urlopen_fn)
        return

    parts = data.split(":", 2)
    action = parts[1] if len(parts) > 1 else ""
    batch_id = parts[2] if len(parts) > 2 else ""
    if not batch_id:
        _send_telegram_message(chat_id, "Batch not found.", bot_token, urlopen_fn=urlopen_fn)
        return

    if action == "fix":
        reply = (
            f"Batch {batch_id[:8]}: Open the Review Queue in the Receipt Agent web app "
            "to fix low-confidence or flagged bills."
        )
    elif action == "pack":
        reply = (
            f"Batch {batch_id[:8]}: Open Batches in the Receipt Agent web app and tap "
            "'CA GST Pack' to generate and download your accountant ZIP."
        )
    elif action == "split":
        reply = (
            f"Batch {batch_id[:8]}: Open Batches -> Split in the Receipt Agent web app, "
            "enter participants (e.g. 'split with Rahul and Priya'), and confirm."
        )
    elif action == "reimburse":
        reply = (
            f"Batch {batch_id[:8]}: Open Batches -> Reimbursement in the Receipt Agent web app "
            "to confirm trip details and download the XLSX claim sheet."
        )
    else:
        reply = "Unsupported batch action."

    _send_telegram_message(chat_id, reply, bot_token, urlopen_fn=urlopen_fn)


def _validate_owned_expense(
    user_id: str,
    expense_id: str,
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any] | None:
    exp_tbl = os.environ.get("EXPENSES_TABLE", "").strip()
    if not exp_tbl or not expense_id or len(expense_id) > 64:
        return None
    ddb = ddb_resource or boto3.resource("dynamodb")
    item = ddb.Table(exp_tbl).get_item(Key={"userId": user_id, "expenseId": expense_id}).get("Item")
    if not item or str(item.get("userId") or "") != user_id:
        return None
    return item


def _handle_card_callback(
    callback_query: dict[str, Any],
    bot_token: str,
    *,
    ddb_resource: Any | None = None,
    urlopen_fn: Any | None = None,
) -> None:
    cb_id = callback_query.get("id")
    data = str(callback_query.get("data") or "")
    msg_obj = callback_query.get("message") or {}
    chat_id = (msg_obj.get("chat") or {}).get("id")
    if chat_id is None:
        return
    user_id = _get_linked_user_id(str(chat_id), ddb_resource=ddb_resource)
    if not user_id:
        _answer_callback_query(cb_id, bot_token, text="Account not linked.", urlopen_fn=urlopen_fn)
        _send_telegram_message(chat_id, _not_linked_message(_bot_username()), bot_token, urlopen_fn=urlopen_fn)
        return

    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    ddb = ddb_resource or boto3.resource("dynamodb")
    exp_tbl_name = os.environ.get("EXPENSES_TABLE", "").strip()
    links_tbl_name = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
    now_iso = utc_now_iso()

    # Formats: c:<action>:<expenseId> or c:sc:<idx>:<expenseId> or c:sp:<P|C>:<expenseId>
    if action in ("sc", "sp") and len(parts) == 4:
        sub_val = parts[2]
        expense_id = parts[3].strip()
    elif len(parts) == 3:
        sub_val = ""
        expense_id = parts[2].strip()
    else:
        _answer_callback_query(cb_id, bot_token, text="Invalid action.", urlopen_fn=urlopen_fn)
        return

    expense = _validate_owned_expense(user_id, expense_id, ddb_resource=ddb)
    if not expense:
        _answer_callback_query(cb_id, bot_token, text="Bill not found.", urlopen_fn=urlopen_fn)
        _send_telegram_message(chat_id, "Bill not found or you don't have access.", bot_token, urlopen_fn=urlopen_fn)
        return

    vendor_safe = escape_telegram_html(expense.get("vendorName") or "Bill", max_len=50)

    if action == "ok":
        ddb.Table(exp_tbl_name).update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression="SET #s = :c, needsReview = :f, confirmedAt = :now, confirmedBy = :by, updatedAt = :now",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":c": "CONFIRMED", ":f": False, ":now": now_iso, ":by": "telegram"},
        )
        _answer_callback_query(cb_id, bot_token, text="Confirmed!", urlopen_fn=urlopen_fn)
        _send_telegram_message(chat_id, f"✅ Confirmed: <b>{vendor_safe}</b>", bot_token, parse_mode="HTML", urlopen_fn=urlopen_fn)
        return

    if action == "un":
        audit_tbl_name = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
        audit_id = f"AUTO_APPROVE#{expense_id}"
        if audit_tbl_name:
            rec = ddb.Table(audit_tbl_name).get_item(Key={"userId": user_id, "auditId": audit_id}).get("Item")
            if rec and not rec.get("undone"):
                ddb.Table(audit_tbl_name).update_item(
                    Key={"userId": user_id, "auditId": audit_id},
                    UpdateExpression="SET undone = :u, undoneAt = :now",
                    ExpressionAttributeValues={":u": True, ":now": now_iso},
                )
        ddb.Table(exp_tbl_name).update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression="SET #s = :nr, needsReview = :t, autopilotApproved = :f, updatedAt = :now",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":nr": "NEEDS_REVIEW", ":t": True, ":f": False, ":now": now_iso},
        )
        _answer_callback_query(cb_id, bot_token, text="Undone.", urlopen_fn=urlopen_fn)
        _send_telegram_message(chat_id, f"↩️ Moved <b>{vendor_safe}</b> back to Needs Review.", bot_token, parse_mode="HTML", urlopen_fn=urlopen_fn)
        return

    if action == "cat":
        _answer_callback_query(cb_id, bot_token, urlopen_fn=urlopen_fn)
        rows = []
        row: list[dict[str, str]] = []
        for idx, cat in enumerate(DEFAULT_QUICK_CATEGORIES):
            row.append({"text": cat, "callback_data": f"c:sc:{idx}:{expense_id}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        _send_telegram_message(
            chat_id,
            f"Pick a category for <b>{vendor_safe}</b>:",
            bot_token,
            parse_mode="HTML",
            reply_markup={"inline_keyboard": rows},
            urlopen_fn=urlopen_fn,
        )
        return

    if action == "sc":
        try:
            idx = int(sub_val)
            chosen_cat = DEFAULT_QUICK_CATEGORIES[idx]
        except (ValueError, IndexError):
            _answer_callback_query(cb_id, bot_token, text="Invalid category.", urlopen_fn=urlopen_fn)
            return
        ddb.Table(exp_tbl_name).update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression="SET category = :cat, categorySource = :src, categoryConfidence = :conf, updatedAt = :now",
            ExpressionAttributeValues={":cat": chosen_cat, ":src": "USER", ":conf": Decimal("1.0"), ":now": now_iso},
        )
        _answer_callback_query(cb_id, bot_token, text=f"Category: {chosen_cat}", urlopen_fn=urlopen_fn)
        _send_telegram_message(
            chat_id,
            f"Category for <b>{vendor_safe}</b> set to <b>{escape_telegram_html(chosen_cat)}</b>.",
            bot_token,
            parse_mode="HTML",
            urlopen_fn=urlopen_fn,
        )
        return

    if action == "tot":
        if links_tbl_name:
            ddb.Table(links_tbl_name).update_item(
                Key={"chatId": str(chat_id)},
                UpdateExpression="SET pendingAction = :a, pendingExpenseId = :e, pendingExpiresAt = :exp",
                ExpressionAttributeValues={":a": "edit_total", ":e": expense_id, ":exp": int(time.time()) + 600},
            )
        _answer_callback_query(cb_id, bot_token, urlopen_fn=urlopen_fn)
        _send_telegram_message(
            chat_id,
            f"Reply with the new total amount for <b>{vendor_safe}</b> (e.g. 15312.00):",
            bot_token,
            parse_mode="HTML",
            urlopen_fn=urlopen_fn,
        )
        return

    if action == "pay":
        _answer_callback_query(cb_id, bot_token, urlopen_fn=urlopen_fn)
        markup = {
            "inline_keyboard": [
                [
                    {"text": "Mark Paid", "callback_data": f"c:sp:P:{expense_id}"},
                    {"text": "Mark On credit", "callback_data": f"c:sp:C:{expense_id}"},
                ]
            ]
        }
        _send_telegram_message(
            chat_id,
            f"Payment status for <b>{vendor_safe}</b>:",
            bot_token,
            parse_mode="HTML",
            reply_markup=markup,
            urlopen_fn=urlopen_fn,
        )
        return

    if action == "sp":
        total_dec = Decimal(str(expense.get("total") or "0"))
        if sub_val == "P":
            new_status, paid_amt, bal_amt = "PAID", total_dec, Decimal("0")
            label = "Paid"
        elif sub_val == "C":
            new_status, paid_amt, bal_amt = "UNPAID", Decimal("0"), total_dec
            label = "On credit"
        else:
            _answer_callback_query(cb_id, bot_token, text="Invalid option.", urlopen_fn=urlopen_fn)
            return
        ddb.Table(exp_tbl_name).update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression="SET paymentStatus = :ps, amountPaid = :ap, balanceDue = :bd, updatedAt = :now",
            ExpressionAttributeValues={
                ":ps": new_status,
                ":ap": sanitize_for_dynamodb(paid_amt),
                ":bd": sanitize_for_dynamodb(bal_amt),
                ":now": now_iso,
            },
        )
        _answer_callback_query(cb_id, bot_token, text=label, urlopen_fn=urlopen_fn)
        _send_telegram_message(
            chat_id,
            f"Updated <b>{vendor_safe}</b> to <b>{label}</b>.",
            bot_token,
            parse_mode="HTML",
            urlopen_fn=urlopen_fn,
        )
        return

    if action == "det":
        _answer_callback_query(cb_id, bot_token, urlopen_fn=urlopen_fn)
        _send_telegram_message(
            chat_id,
            format_line_items_details(expense),
            bot_token,
            parse_mode="HTML",
            urlopen_fn=urlopen_fn,
        )
        return

    if action == "app":
        _answer_callback_query(cb_id, bot_token, urlopen_fn=urlopen_fn)
        base = os.environ.get("FRONTEND_BASE_URL", "http://localhost:5173").strip().rstrip("/")
        _send_telegram_message(
            chat_id,
            f"Open in Receipt Agent: {base}/?page=expenses&expenseId={expense_id}",
            bot_token,
            urlopen_fn=urlopen_fn,
        )
        return

    if action == "fix":
        _answer_callback_query(cb_id, bot_token, urlopen_fn=urlopen_fn)
        markup = {
            "inline_keyboard": [
                [
                    {"text": "Confirm category", "callback_data": f"c:fc:{expense_id}"},
                    {"text": "Confirm total", "callback_data": f"c:ft:{expense_id}"},
                ],
                [
                    {"text": "Mark as verified", "callback_data": f"c:fv:{expense_id}"},
                ],
            ]
        }
        _send_telegram_message(
            chat_id,
            f"Fix <b>{vendor_safe}</b> — choose what to confirm:",
            bot_token,
            parse_mode="HTML",
            reply_markup=markup,
            urlopen_fn=urlopen_fn,
        )
        return

    if action == "fc":
        ddb.Table(exp_tbl_name).update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression="SET categorySource = :s, updatedAt = :now",
            ExpressionAttributeValues={":s": "USER", ":now": now_iso},
        )
        _answer_callback_query(cb_id, bot_token, text="Category confirmed!", urlopen_fn=urlopen_fn)
        _send_telegram_message(chat_id, f"✅ Category confirmed for <b>{vendor_safe}</b>.", bot_token, parse_mode="HTML", urlopen_fn=urlopen_fn)
        return

    if action == "ft":
        ddb.Table(exp_tbl_name).update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression="SET totalConfirmed = :t, updatedAt = :now",
            ExpressionAttributeValues={":t": True, ":now": now_iso},
        )
        _answer_callback_query(cb_id, bot_token, text="Total confirmed!", urlopen_fn=urlopen_fn)
        _send_telegram_message(chat_id, f"✅ Total confirmed for <b>{vendor_safe}</b>.", bot_token, parse_mode="HTML", urlopen_fn=urlopen_fn)
        return

    if action == "fv":
        ddb.Table(exp_tbl_name).update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression="SET #s = :c, needsReview = :f, gstinVerified = :t, updatedAt = :now REMOVE gstinWarning",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":c": "CONFIRMED", ":f": False, ":t": True, ":now": now_iso},
        )
        _answer_callback_query(cb_id, bot_token, text="Verified & confirmed!", urlopen_fn=urlopen_fn)
        _send_telegram_message(chat_id, f"✅ Marked <b>{vendor_safe}</b> as verified & confirmed.", bot_token, parse_mode="HTML", urlopen_fn=urlopen_fn)
        return

    if action == "ref":
        cands = expense.get("refundMatchCandidates") or []
        linked_id = str((cands[0] or {}).get("expenseId") or "") if cands and isinstance(cands[0], dict) else ""
        ddb.Table(exp_tbl_name).update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression="SET refundLinked = :t, linkedRefundExpenseId = :lid, updatedAt = :now",
            ExpressionAttributeValues={":t": True, ":lid": linked_id, ":now": now_iso},
        )
        _answer_callback_query(cb_id, bot_token, text="Refund linked!", urlopen_fn=urlopen_fn)
        _send_telegram_message(chat_id, f"🔗 Linked refund for <b>{vendor_safe}</b>.", bot_token, parse_mode="HTML", urlopen_fn=urlopen_fn)
        return

    _answer_callback_query(cb_id, bot_token, text="Unsupported action.", urlopen_fn=urlopen_fn)


def _try_handle_pending_edit_total(
    chat_id: str,
    text: str,
    bot_token: str,
    *,
    ddb_resource: Any | None = None,
    urlopen_fn: Any | None = None,
) -> bool:
    links_tbl_name = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
    exp_tbl_name = os.environ.get("EXPENSES_TABLE", "").strip()
    if not links_tbl_name or not exp_tbl_name:
        return False
    ddb = ddb_resource or boto3.resource("dynamodb")
    link = ddb.Table(links_tbl_name).get_item(Key={"chatId": chat_id}).get("Item") or {}
    if link.get("pendingAction") != "edit_total":
        return False
    if int(link.get("pendingExpiresAt") or 0) < int(time.time()):
        return False
    user_id = str(link.get("userId") or "").strip()
    expense_id = str(link.get("pendingExpenseId") or "").strip()
    if not user_id or not expense_id:
        return False

    raw = text.strip().replace(",", "").lstrip("₹").strip()
    try:
        new_total = Decimal(raw)
        if not new_total.is_finite() or new_total <= 0 or new_total > Decimal("100000000"):
            raise ValueError("out of range")
    except Exception:
        _send_telegram_message(chat_id, "Please send a valid positive number (e.g. 15312.00).", bot_token, urlopen_fn=urlopen_fn)
        return True

    expense = _validate_owned_expense(user_id, expense_id, ddb_resource=ddb)
    if not expense:
        _send_telegram_message(chat_id, "Bill not found or access denied.", bot_token, urlopen_fn=urlopen_fn)
        return True

    ddb.Table(exp_tbl_name).update_item(
        Key={"userId": user_id, "expenseId": expense_id},
        UpdateExpression="SET #t = :tot, updatedAt = :now",
        ExpressionAttributeNames={"#t": "total"},
        ExpressionAttributeValues={":tot": sanitize_for_dynamodb(new_total), ":now": utc_now_iso()},
    )
    ddb.Table(links_tbl_name).update_item(
        Key={"chatId": chat_id},
        UpdateExpression="REMOVE pendingAction, pendingExpenseId, pendingExpiresAt",
    )
    vendor_safe = escape_telegram_html(expense.get("vendorName") or "Bill", max_len=50)
    _send_telegram_message(
        chat_id,
        f"✅ Updated total for <b>{vendor_safe}</b> to <b>{format_inr_indian(new_total)}</b>.",
        bot_token,
        parse_mode="HTML",
        urlopen_fn=urlopen_fn,
    )
    return True


def _get_user_prefs(user_id: str, *, ddb_resource: Any | None = None) -> dict[str, Any]:
    prefs_tbl = os.environ.get("USER_PREFS_TABLE", "").strip()
    if not prefs_tbl:
        return {}
    ddb = ddb_resource or boto3.resource("dynamodb")
    return ddb.Table(prefs_tbl).get_item(Key={"userId": user_id}).get("Item") or {}


def _check_and_increment_daily_cap(
    chat_id: str,
    kind: str,
    cap: int,
    *,
    ddb_resource: Any | None = None,
) -> tuple[bool, int]:
    """Enforce per-user daily cap on 'qa' or 'voice' calls using TelegramLinksTable."""
    links_tbl = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
    if not links_tbl:
        return True, 1
    ddb = ddb_resource or boto3.resource("dynamodb")
    tbl = ddb.Table(links_tbl)
    today_str = ist_today().isoformat()
    date_attr = f"{kind}CapDate"
    cnt_attr = f"{kind}CapCount"
    item = tbl.get_item(Key={"chatId": chat_id}).get("Item") or {}
    cur_count = int(item.get(cnt_attr) or 0) if item.get(date_attr) == today_str else 0
    if cur_count >= cap:
        return False, cur_count
    new_count = cur_count + 1
    tbl.update_item(
        Key={"chatId": chat_id},
        UpdateExpression=f"SET {date_attr} = :d, {cnt_attr} = :c",
        ExpressionAttributeValues={":d": today_str, ":c": new_count},
    )
    return True, new_count


_URL_GUARD_RE = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)
_EMAIL_GUARD_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_HANDLE_GUARD_RE = re.compile(r"(?<![A-Za-z0-9._%+-])@[A-Za-z0-9_]{3,}\b")


def _sanitize_qa_reply(text: str) -> str:
    """Fail-closed guard against invented @handles, URLs, and emails in Q&A replies."""
    if not text:
        return text
    cleaned = _URL_GUARD_RE.sub("[removed]", text)
    cleaned = _EMAIL_GUARD_RE.sub("[removed]", cleaned)
    cleaned = _HANDLE_GUARD_RE.sub("[removed]", cleaned)
    return cleaned


def _resolve_recent_bill_context(
    user_id: str,
    chat_id: str,
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any] | None:
    """Resolve 'this bill' / 'last bill' from TelegramLinks.lastExpenseId or newest Expense."""
    ddb = ddb_resource or boto3.resource("dynamodb")
    links_tbl = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
    exp_tbl = os.environ.get("EXPENSES_TABLE", "").strip()
    if not exp_tbl:
        return None
    if links_tbl:
        link = ddb.Table(links_tbl).get_item(Key={"chatId": chat_id}).get("Item") or {}
        last_eid = str(link.get("lastExpenseId") or "").strip()
        if last_eid:
            it = ddb.Table(exp_tbl).get_item(Key={"userId": user_id, "expenseId": last_eid}).get("Item")
            if it:
                return it
    items = ddb.Table(exp_tbl).query(KeyConditionExpression=Key("userId").eq(user_id)).get("Items") or []
    items = [it for it in items if not it.get("hidden")]
    items.sort(key=lambda x: (str(x.get("invoiceDate") or ""), str(x.get("createdAt") or "")), reverse=True)
    return items[0] if items else None


def _answer_plain_question(
    user_id: str,
    chat_id: str,
    question: str,
    *,
    ddb_resource: Any | None = None,
    chat_invoker: Any | None = None,
) -> str:
    """Route natural-language questions to chat_agent with session + 'this bill' context and daily cap."""
    cap = int(os.environ.get("TELEGRAM_QA_DAILY_CAP", "50"))
    allowed, _ = _check_and_increment_daily_cap(chat_id, "qa", cap, ddb_resource=ddb_resource)
    if not allowed:
        return (
            f"You've reached today's {cap}-question limit for AI answers. "
            "You can still use instant commands: /summary, /gst, /recent, /due, /warranty, /budget, and /help."
        )

    ddb = ddb_resource or boto3.resource("dynamodb")
    pref = _get_user_prefs(user_id, ddb_resource=ddb)
    lang = str(pref.get("guidanceLanguage") or "en")

    links_tbl = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
    link = ddb.Table(links_tbl).get_item(Key={"chatId": chat_id}).get("Item") or {} if links_tbl else {}
    history = list(link.get("chatHistory") or [])[-6:]

    prompt_q = question.strip()
    if any(kw in prompt_q.lower() for kw in ("this bill", "last bill", "latest bill", "is bill", "yeh bill")):
        recent = _resolve_recent_bill_context(user_id, chat_id, ddb_resource=ddb)
        if recent:
            prompt_q = (
                f"{prompt_q}\n[Context: recent bill expenseId={recent.get('expenseId')}, "
                f"vendor={recent.get('vendorName')}, date={recent.get('invoiceDate')}, "
                f"total={recent.get('total')}]"
            )

    payload = {
        "requestContext": {"authorizer": {"jwt": {"claims": {"sub": user_id}}}},
        "body": json.dumps({"question": prompt_q, "history": history, "language": lang}),
    }

    answer = ""
    if chat_invoker is not None:
        resp = chat_invoker(user_id, prompt_q, history=history, language=lang)
        if isinstance(resp, dict):
            answer = str(resp.get("answer") or resp.get("reply") or "")
        else:
            answer = str(resp or "")
    else:
        fn_name = os.environ.get("CHAT_AGENT_FUNCTION_NAME", "").strip()
        if not fn_name:
            return "Ask-anything is not configured yet. Try /summary, /gst, /recent, or /help."
        lam = boto3.client("lambda")
        res = lam.invoke(
            FunctionName=fn_name,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload).encode("utf-8"),
        )
        raw = json.loads(res["Payload"].read().decode("utf-8"))
        body = json.loads(raw.get("body") or "{}") if isinstance(raw.get("body"), str) else (raw.get("body") or {})
        answer = str(body.get("answer") or body.get("message") or "I couldn't answer that right now.")

    answer = _sanitize_qa_reply(answer.strip() or "I couldn't answer that right now.")
    if links_tbl:
        new_hist = (history + [{"role": "user", "content": question[:300]}, {"role": "assistant", "content": answer[:500]}])[-6:]
        ddb.Table(links_tbl).update_item(
            Key={"chatId": chat_id},
            UpdateExpression="SET chatHistory = :h",
            ExpressionAttributeValues={":h": sanitize_for_dynamodb(new_hist)},
        )
    return answer


def _handle_command_with_markup(
    command: str,
    chat_id: str,
    *,
    arg: str = "",
    ddb_resource: Any | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    bot = _bot_username()
    if command == "/start":
        if arg:
            ok, msg = _redeem_link_code(arg, chat_id, ddb_resource=ddb_resource)
            if ok:
                uid = _get_linked_user_id(chat_id, ddb_resource=ddb_resource)
                pref = _get_user_prefs(uid, ddb_resource=ddb_resource) if uid else {}
                return msg, build_menu_keyboard(str(pref.get("accountType") or "PERSONAL"))
            return msg, None
        return (
            f"Welcome to @{bot} (Receipt Agent)!\n"
            "Send a photo or PDF of any bill for an instant breakdown, or ask questions in plain English/Hindi/Hinglish.\n"
            "Open Settings in the Receipt Agent web app to link your account.",
            None,
        )

    if command == "/help":
        uid = _get_linked_user_id(chat_id, ddb_resource=ddb_resource)
        pref = _get_user_prefs(uid, ddb_resource=ddb_resource) if uid else {}
        return build_help_text(bot, pref), None

    user_id = _get_linked_user_id(chat_id, ddb_resource=ddb_resource)
    if not user_id:
        return _not_linked_message(bot), None

    ddb = ddb_resource or boto3.resource("dynamodb")
    pref = _get_user_prefs(user_id, ddb_resource=ddb)

    if command == "/menu":
        return "Quick menu:", build_menu_keyboard(str(pref.get("accountType") or "PERSONAL"))
    if command == "/unlink":
        return (
            "Are you sure you want to unlink this Telegram chat from Receipt Agent?",
            {
                "inline_keyboard": [
                    [
                        {"text": "Confirm unlink", "callback_data": "u:yes"},
                        {"text": "Cancel", "callback_data": "u:no"},
                    ]
                ]
            },
        )
    if command == "/summary":
        return _query_month_summary(user_id, ddb_resource=ddb), None
    if command == "/gst":
        if not is_feature_enabled(pref, "gst"):
            return "GST reports are turned off in My Setup. Enable GST in Settings to use /gst.", None
        return query_gst_summary(user_id, ddb), None
    if command == "/recent":
        return query_recent_bills(user_id, ddb, page=0)
    if command == "/due":
        return query_due_summary(user_id, pref, ddb), None
    if command in ("/warranty", "/warranties"):
        return _query_warranties_summary(user_id, ddb_resource=ddb), None
    if command in ("/budget", "/budgets"):
        return query_budget_summary(user_id, ddb), None
    if command == "/subscriptions":
        return _query_subscriptions_summary(user_id, ddb_resource=ddb), None
    if command == "/pack":
        if not is_feature_enabled(pref, "pack"):
            return "CA GST Pack is turned off in My Setup. Turn on 'Do you share bills with a CA/accountant?' in Settings.", None
        base = os.environ.get("FRONTEND_BASE_URL", "http://localhost:5173").strip().rstrip("/")
        return f"Your monthly CA GST Pack is ready to generate in Reports -> CA Pack: {base}/?page=reports&tab=export", None
    if command == "/undo":
        return undo_latest_autopilot(user_id, ddb), None
    if command == "/status":
        q_url = os.environ.get("TELEGRAM_DELAY_QUEUE_URL", "").strip()
        q_depth = "0"
        if q_url:
            try:
                attrs = boto3.client("sqs").get_queue_attributes(
                    QueueUrl=q_url,
                    AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesDelayed"],
                ).get("Attributes") or {}
                q_depth = str(int(attrs.get("ApproximateNumberOfMessages", 0)) + int(attrs.get("ApproximateNumberOfMessagesDelayed", 0)))
            except Exception:
                q_depth = "unavailable"
        exp_tbl = os.environ.get("EXPENSES_TABLE", "").strip()
        last_res = "none"
        if exp_tbl:
            items = ddb.Table(exp_tbl).query(KeyConditionExpression=Key("userId").eq(user_id)).get("Items") or []
            items.sort(key=lambda x: str(x.get("createdAt") or ""), reverse=True)
            if items:
                last_res = str(items[0].get("createdAt") or "unknown")[:19]
        return (
            f"Bot status: OK\n"
            f"Last bill time: {last_res}\n"
            f"Pending delay queue: {q_depth}",
            None,
        )
    if command == "/settings":
        from setup_presets import build_setup_summary

        s = build_setup_summary(pref)
        ap_line = f"ON (limit ₹{s['safetyLimitInr']})" if s["autopilotEnabled"] else "Paused"
        lines = [
            f"My Setup ({'Shop / Business' if s['accountType'] == 'BUSINESS' else 'Personal'}):",
            f"• Autopilot: {ap_line}",
            f"• Language: {'Hinglish' if s['language'] == 'hinglish' else 'English'}",
            f"• Channels: {', '.join(s['channels'])}",
            f"Manage in web app: {os.environ.get('FRONTEND_BASE_URL', 'http://localhost:5173').rstrip('/')}/?page=settings",
        ]
        return "\n".join(lines), None
    if command == "/insight":
        return None, None  # handled with inline keyboard below

    return f"Unknown command {command}.\n\n" + build_help_text(bot, pref), None


def _handle_command(
    command: str,
    chat_id: str,
    *,
    arg: str = "",
    ddb_resource: Any | None = None,
) -> str | None:
    """Backwards-compatible command handler returning text only."""
    txt, _ = _handle_command_with_markup(command, chat_id, arg=arg, ddb_resource=ddb_resource)
    return txt


def _download_telegram_file(
    file_id: str,
    bot_token: str,
    *,
    urlopen_fn: Any | None = None,
) -> bytes | None:
    """Resolve file_path via Telegram getFile and download bytes without logging token or content."""
    opener = urlopen_fn or urllib.request.urlopen
    qs = urllib.parse.urlencode({"file_id": file_id})
    meta_req = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/getFile?{qs}",
        method="GET",
    )
    try:
        with opener(meta_req, timeout=10) as resp:
            meta = json.loads(resp.read().decode("utf-8"))
        file_path = str((meta.get("result") or {}).get("file_path") or "").strip().lstrip("/")
        if not file_path:
            return None
        file_req = urllib.request.Request(
            f"https://api.telegram.org/file/bot{bot_token}/{file_path}",
            method="GET",
        )
        with opener(file_req, timeout=15) as f_resp:
            data = f_resp.read()
        return data if isinstance(data, (bytes, bytearray)) and len(data) > 0 else None
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError):
        safe_log(logger, "WARNING", "telegram_file_download_failed")
        return None


def _resolve_upload_candidate(message: dict[str, Any]) -> tuple[str, str, str, int | None] | None:
    """
    Extract (file_id, content_type, file_name, declared_size) from message.photo or message.document.
    Returns None if the message has neither photo nor document.
    """
    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        largest = max(
            (p for p in photos if isinstance(p, dict) and p.get("file_id")),
            key=lambda p: int(p.get("file_size") or 0),
            default=None,
        )
        if largest:
            size = int(largest["file_size"]) if largest.get("file_size") is not None else None
            return str(largest["file_id"]), "image/jpeg", "telegram-photo.jpg", size

    doc = message.get("document")
    if isinstance(doc, dict) and doc.get("file_id"):
        raw_mime = str(doc.get("mime_type") or "").strip().lower()
        if raw_mime == "image/jpg":
            raw_mime = "image/jpeg"
        file_name = str(doc.get("file_name") or "telegram-document").strip() or "telegram-document"
        if raw_mime not in ALLOWED_CONTENT_TYPES:
            ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
            raw_mime = EXT_TO_CONTENT_TYPE.get(ext, raw_mime)
        size = int(doc["file_size"]) if doc.get("file_size") is not None else None
        return str(doc["file_id"]), raw_mime, file_name, size

    return None


def _get_or_open_batch(
    user_id: str,
    *,
    force_new: bool = False,
    ddb_resource: Any | None = None,
) -> dict[str, Any] | None:
    batches_tbl = os.environ.get("BATCHES_TABLE", "").strip()
    if not batches_tbl:
        return None
    ddb = ddb_resource or boto3.resource("dynamodb")
    tbl = ddb.Table(batches_tbl)
    now_epoch = int(time.time())
    quiet_sec = int(os.environ.get("BATCH_QUIET_SECONDS", "90"))

    if not force_new:
        existing = tbl.query(KeyConditionExpression=Key("userId").eq(user_id)).get("Items") or []
        open_batches = [b for b in existing if b.get("status") == "OPEN"]
        open_batches.sort(key=lambda b: str(b.get("createdAt") or ""), reverse=True)
        if open_batches:
            latest = open_batches[0]
            if not should_auto_close_batch(int(latest.get("lastActivityEpoch") or 0), now_epoch, quiet_sec):
                return latest

    batch_id = str(uuid.uuid4())
    now = utc_now_iso()
    item = sanitize_for_dynamodb(
        {
            "userId": user_id,
            "batchId": batch_id,
            "title": f"Telegram Batch {ist_today().isoformat()}",
            "status": "OPEN",
            "source": "telegram",
            "itemCount": 0,
            "outputs": [],
            "createdAt": now,
            "updatedAt": now,
            "lastActivityEpoch": now_epoch,
        }
    )
    tbl.put_item(Item=item)
    return item


def _attach_receipt_to_batch(
    user_id: str,
    receipt_id: str,
    content_hash: str,
    *,
    media_group_id: str | None = None,
    ddb_resource: Any | None = None,
) -> str:
    """Attach a Telegram-uploaded receipt to the user's open batch with file-hash dedup."""
    batches_tbl = os.environ.get("BATCHES_TABLE", "").strip()
    items_tbl = os.environ.get("BATCH_ITEMS_TABLE", "").strip()
    if not batches_tbl or not items_tbl:
        return "Receipt received! Processing your upload..."

    ddb = ddb_resource or boto3.resource("dynamodb")
    batch = _get_or_open_batch(user_id, ddb_resource=ddb)
    if not batch:
        return "Receipt received! Processing your upload..."

    batch_id = str(batch["batchId"])
    existing = ddb.Table(items_tbl).query(
        KeyConditionExpression=Key("userId").eq(user_id) & Key("itemSk").begins_with(f"{batch_id}#")
    ).get("Items") or []

    max_items = int(os.environ.get("BATCH_MAX_ITEMS", "100"))
    if len(existing) >= max_items:
        return f"Batch limit ({max_items} bills) reached. Send /done to generate outputs."

    if any(it.get("fileHash") == content_hash for it in existing if it.get("fileHash")):
        return "Duplicate file skipped (already in your current batch). Send /done when finished."

    now = utc_now_iso()
    ddb.Table(items_tbl).put_item(
        Item=sanitize_for_dynamodb(
            {
                "userId": user_id,
                "itemSk": f"{batch_id}#{receipt_id}",
                "batchId": batch_id,
                "receiptId": receipt_id,
                "fileHash": content_hash,
                "mediaGroupId": media_group_id,
                "status": "UPLOADED",
                "createdAt": now,
            }
        )
    )
    ddb.Table(batches_tbl).update_item(
        Key={"userId": user_id, "batchId": batch_id},
        UpdateExpression="SET itemCount = :c, updatedAt = :now, lastActivityEpoch = :ep",
        ExpressionAttributeValues={
            ":c": len(existing) + 1,
            ":now": now,
            ":ep": int(time.time()),
        },
    )
    return f"Added to batch ({len(existing) + 1} bill(s)). Send more or tap /done when ready."


def _close_latest_batch_summary(
    user_id: str,
    *,
    ddb_resource: Any | None = None,
) -> tuple[str, dict[str, Any] | None]:
    batches_tbl = os.environ.get("BATCHES_TABLE", "").strip()
    items_tbl = os.environ.get("BATCH_ITEMS_TABLE", "").strip()
    if not batches_tbl or not items_tbl:
        return "Batch mode is not configured.", None

    ddb = ddb_resource or boto3.resource("dynamodb")
    all_b = ddb.Table(batches_tbl).query(KeyConditionExpression=Key("userId").eq(user_id)).get("Items") or []
    open_b = [b for b in all_b if b.get("status") == "OPEN"]
    open_b.sort(key=lambda b: str(b.get("createdAt") or ""), reverse=True)
    target = open_b[0] if open_b else (sorted(all_b, key=lambda b: str(b.get("createdAt") or ""), reverse=True)[0] if all_b else None)
    if not target:
        return "No active batch found. Send /batch or forward photos to start one.", None

    batch_id = str(target["batchId"])
    ddb.Table(batches_tbl).update_item(
        Key={"userId": user_id, "batchId": batch_id},
        UpdateExpression="SET #s = :c, updatedAt = :now",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":c": "CLOSED", ":now": utc_now_iso()},
    )
    raw_items = ddb.Table(items_tbl).query(
        KeyConditionExpression=Key("userId").eq(user_id) & Key("itemSk").begins_with(f"{batch_id}#")
    ).get("Items") or []
    progress = summarize_batch_progress(raw_items)
    buttons = []
    if progress["needsLook"] > 0:
        buttons.append({"text": f"Fix the {progress['needsLook']}", "callback_data": f"batch:fix:{batch_id}"})
    buttons.extend(
        [
            {"text": "Make pack", "callback_data": f"batch:pack:{batch_id}"},
            {"text": "Split", "callback_data": f"batch:split:{batch_id}"},
            {"text": "Reimburse", "callback_data": f"batch:reimburse:{batch_id}"},
        ]
    )
    return f"Batch ready: {progress['summaryText']}", {"inline_keyboard": [buttons]}


def _has_open_batch(user_id: str, *, ddb_resource: Any | None = None) -> dict[str, Any] | None:
    batches_tbl = os.environ.get("BATCHES_TABLE", "").strip()
    if not batches_tbl:
        return None
    ddb = ddb_resource or boto3.resource("dynamodb")
    now_epoch = int(time.time())
    quiet_sec = int(os.environ.get("BATCH_QUIET_SECONDS", "90"))
    existing = ddb.Table(batches_tbl).query(KeyConditionExpression=Key("userId").eq(user_id)).get("Items") or []
    open_batches = [b for b in existing if b.get("status") == "OPEN"]
    open_batches.sort(key=lambda b: str(b.get("createdAt") or ""), reverse=True)
    if open_batches:
        latest = open_batches[0]
        if not should_auto_close_batch(int(latest.get("lastActivityEpoch") or 0), now_epoch, quiet_sec):
            return latest
    return None


def _record_recent_single_upload(
    chat_id: str,
    receipt_id: str,
    content_hash: str,
    *,
    ddb_resource: Any | None = None,
) -> list[dict[str, Any]]:
    """Track recent single uploads (30s window) on TelegramLinks; returns recent list including this one."""
    links_tbl = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
    now_ep = int(time.time())
    entry = {"ts": now_ep, "receiptId": receipt_id, "hash": content_hash}
    if not links_tbl:
        return [entry]
    ddb = ddb_resource or boto3.resource("dynamodb")
    tbl = ddb.Table(links_tbl)
    item = tbl.get_item(Key={"chatId": chat_id}).get("Item") or {}
    recent = [
        r for r in (item.get("recentUploads") or [])
        if isinstance(r, dict) and now_ep - int(r.get("ts") or 0) <= 30
    ]
    recent.append(entry)
    recent = recent[-5:]
    tbl.update_item(
        Key={"chatId": chat_id},
        UpdateExpression="SET recentUploads = :r",
        ExpressionAttributeValues={":r": sanitize_for_dynamodb(recent)},
    )
    return recent


def _enqueue_delay_check(
    user_id: str,
    receipt_id: str,
    chat_id: str,
    message_id: str | None,
    *,
    sqs_client: Any | None = None,
) -> None:
    queue_url = os.environ.get("TELEGRAM_DELAY_QUEUE_URL", "").strip()
    if not queue_url or not message_id:
        return
    try:
        client = sqs_client or boto3.client("sqs")
        client.send_message(
            QueueUrl=queue_url,
            DelaySeconds=90,
            MessageBody=json.dumps(
                {
                    "kind": "STILL_READING",
                    "userId": user_id,
                    "receiptId": receipt_id,
                    "chatId": chat_id,
                    "messageId": message_id,
                }
            ),
        )
    except Exception:
        safe_log(logger, "WARNING", "telegram_delay_enqueue_failed")


def _handle_file_upload(
    message: dict[str, Any],
    chat_id: int | str,
    bot_token: str,
    *,
    ddb_resource: Any | None = None,
    s3_client: Any | None = None,
    sqs_client: Any | None = None,
    urlopen_fn: Any | None = None,
) -> str | None:
    """Validate linked user, pre-check file, send instant reply, save ReceiptRecord and S3 object."""
    bot = _bot_username()
    user_id = _get_linked_user_id(str(chat_id), ddb_resource=ddb_resource)
    if not user_id:
        return _not_linked_message(bot)

    candidate = _resolve_upload_candidate(message)
    if not candidate:
        return "I couldn't read that file — please send a clearer photo.\nTip: lay it flat, good light."

    file_id, content_type, file_name, declared_size = candidate
    if content_type not in ALLOWED_CONTENT_TYPES:
        return "Unsupported file type. Please send a JPG, PNG, or PDF bill.\nTip: lay it flat, good light."

    if declared_size is not None and declared_size > MAX_UPLOAD_SIZE_BYTES:
        return "File exceeds the 10 MB limit. Please send a smaller or clearer photo.\nTip: lay it flat, good light."

    bucket = os.environ.get("RECEIPTS_BUCKET", "").strip()
    receipts_table = os.environ.get("RECEIPTS_TABLE", "").strip()
    if not bucket or not receipts_table:
        safe_log(logger, "ERROR", "telegram_upload_missing_storage_config")
        return "Receipt upload is currently unavailable."

    file_bytes = _download_telegram_file(file_id, bot_token, urlopen_fn=urlopen_fn)
    if not file_bytes:
        return "I couldn't download that file — please send a clearer photo.\nTip: lay it flat, good light."

    ok_file, precheck_err = validate_receipt_file_bytes(file_bytes, content_type)
    if not ok_file:
        return precheck_err

    media_group_id = str(message.get("media_group_id") or "").strip() or None
    open_batch = _has_open_batch(user_id, ddb_resource=ddb_resource)
    receipt_id = str(uuid.uuid4())
    s3_key = build_receipt_s3_key(user_id, receipt_id, content_type)
    created_at = utc_now_iso()
    content_hash = hashlib.sha256(file_bytes).hexdigest()

    recent_list = (
        []
        if (media_group_id or open_batch)
        else _record_recent_single_upload(str(chat_id), receipt_id, content_hash, ddb_resource=ddb_resource)
    )
    is_batch_mode = bool(media_group_id or open_batch or len(recent_list) >= 3)

    tg_msg_id: str | None = None
    if not is_batch_mode:
        # Instant <2s acknowledgment; edited into the Bill Card once pipeline finishes.
        tg_msg_id = _send_telegram_message_with_id(
            chat_id,
            "Reading your bill...",
            bot_token,
            urlopen_fn=urlopen_fn,
        )

    record = ReceiptRecord(
        user_id=user_id,
        receipt_id=receipt_id,
        status=ReceiptStatus.UPLOADING.value,
        created_at=created_at,
        content_type=content_type,
        s3_key=s3_key,
        file_size=len(file_bytes),
        file_name=file_name,
        content_hash=content_hash,
        source="telegram",
        telegram_chat_id=str(chat_id),
        telegram_message_id=tg_msg_id,
    )

    ddb = ddb_resource or boto3.resource("dynamodb")
    ddb.Table(receipts_table).put_item(
        Item=record.to_dynamodb_item(),
        ConditionExpression="attribute_not_exists(userId) AND attribute_not_exists(receiptId)",
    )

    s3 = s3_client or boto3.client("s3")
    s3.put_object(
        Bucket=bucket,
        Key=s3_key,
        Body=bytes(file_bytes),
        ContentType=content_type,
        Metadata={"userid": user_id, "receiptid": receipt_id},
    )

    safe_log(
        logger,
        "INFO",
        "telegram_receipt_uploaded",
        extra={"userId": user_id, "receiptId": receipt_id, "contentType": content_type},
    )

    if not is_batch_mode:
        _enqueue_delay_check(
            user_id,
            receipt_id,
            str(chat_id),
            tg_msg_id,
            sqs_client=sqs_client,
        )
        return None

    # Batch mode: attach any recent rapid-fire items first if we just crossed 3 files
    if not open_batch and not media_group_id and len(recent_list) >= 3:
        for prev in recent_list[:-1]:
            _attach_receipt_to_batch(
                user_id,
                str(prev["receiptId"]),
                str(prev["hash"]),
                ddb_resource=ddb_resource,
            )

    batch_reply = _attach_receipt_to_batch(
        user_id,
        receipt_id,
        content_hash,
        media_group_id=media_group_id,
        ddb_resource=ddb_resource,
    )

    # For media groups, keep ONE batch message by sending on the 1st item and editing on subsequent items
    if media_group_id:
        batches_tbl = os.environ.get("BATCHES_TABLE", "").strip()
        batch = _has_open_batch(user_id, ddb_resource=ddb_resource)
        if batches_tbl and batch:
            bid = str(batch["batchId"])
            existing_mid = str(batch.get("mediaGroupMessageId") or "").strip()
            count = int(batch.get("itemCount") or 1)
            text_mg = f"Reading batch ({count} bill(s))... Send /done when ready."
            if existing_mid:
                _edit_telegram_message(chat_id, existing_mid, text_mg, bot_token, urlopen_fn=urlopen_fn)
                return None
            new_mid = _send_telegram_message_with_id(chat_id, text_mg, bot_token, urlopen_fn=urlopen_fn)
            if new_mid:
                ddb.Table(batches_tbl).update_item(
                    Key={"userId": user_id, "batchId": bid},
                    UpdateExpression="SET mediaGroupMessageId = :m",
                    ExpressionAttributeValues={":m": new_mid},
                )
            return None

    return batch_reply


def _handle_stage2_callback(
    callback_query: dict[str, Any],
    bot_token: str,
    *,
    ddb_resource: Any | None = None,
    chat_invoker: Any | None = None,
    urlopen_fn: Any | None = None,
) -> None:
    cb_id = callback_query.get("id")
    data = str(callback_query.get("data") or "")
    msg_obj = callback_query.get("message") or {}
    chat_id = (msg_obj.get("chat") or {}).get("id")
    message_id = msg_obj.get("message_id")
    if chat_id is None:
        return
    chat_str = str(chat_id)
    ddb = ddb_resource or boto3.resource("dynamodb")

    if data == "u:yes":
        removed = _unlink_chat(chat_str, ddb_resource=ddb)
        _answer_callback_query(cb_id, bot_token, text="Unlinked.", urlopen_fn=urlopen_fn)
        _send_telegram_message(
            chat_id,
            "Your Telegram chat has been unlinked from Receipt Agent." if removed else "No account was linked.",
            bot_token,
            urlopen_fn=urlopen_fn,
        )
        return
    if data == "u:no":
        _answer_callback_query(cb_id, bot_token, text="Cancelled.", urlopen_fn=urlopen_fn)
        _send_telegram_message(chat_id, "Kept your Telegram link active.", bot_token, urlopen_fn=urlopen_fn)
        return

    user_id = _get_linked_user_id(chat_str, ddb_resource=ddb)
    if not user_id:
        _answer_callback_query(cb_id, bot_token, text="Account not linked.", urlopen_fn=urlopen_fn)
        _send_telegram_message(chat_id, _not_linked_message(_bot_username()), bot_token, urlopen_fn=urlopen_fn)
        return

    if data.startswith("p:snz:") or data.startswith("p:mute:"):
        prefs_tbl = os.environ.get("USER_PREFS_TABLE", "").strip()
        kind = data.split(":", 2)[2].strip() if len(data.split(":", 2)) == 3 else "digest"
        if prefs_tbl and kind:
            pref = ddb.Table(prefs_tbl).get_item(Key={"userId": user_id}).get("Item") or {}
            if data.startswith("p:snz:"):
                snoozed = dict(pref.get("snoozedReminders") or {})
                snoozed[kind] = (ist_today() + timedelta(days=1)).isoformat()
                ddb.Table(prefs_tbl).update_item(
                    Key={"userId": user_id},
                    UpdateExpression="SET snoozedReminders = :s, updatedAt = :now",
                    ExpressionAttributeValues={":s": snoozed, ":now": utc_now_iso()},
                )
                _answer_callback_query(cb_id, bot_token, text="Snoozed 1 day.", urlopen_fn=urlopen_fn)
                _send_telegram_message(chat_id, f"Snoozed '{kind}' reminders for 1 day.", bot_token, urlopen_fn=urlopen_fn)
            else:
                muted = [str(m) for m in (pref.get("mutedReminders") or []) if str(m).lower() != kind.lower()]
                muted.append(kind)
                ddb.Table(prefs_tbl).update_item(
                    Key={"userId": user_id},
                    UpdateExpression="SET mutedReminders = :m, updatedAt = :now",
                    ExpressionAttributeValues={":m": muted, ":now": utc_now_iso()},
                )
                _answer_callback_query(cb_id, bot_token, text="Muted.", urlopen_fn=urlopen_fn)
                _send_telegram_message(chat_id, f"Got it — I won't remind you about '{kind}' anymore.", bot_token, urlopen_fn=urlopen_fn)
        return

    if data.startswith("p:rec:"):
        try:
            page = int(data.split("p:rec:", 1)[1])
        except ValueError:
            page = 0
        txt, markup = query_recent_bills(user_id, ddb, page=page)
        _answer_callback_query(cb_id, bot_token, urlopen_fn=urlopen_fn)
        if message_id is not None:
            _edit_telegram_message(chat_id, message_id, txt, bot_token, parse_mode="HTML", reply_markup=markup, urlopen_fn=urlopen_fn)
        else:
            _send_telegram_message(chat_id, txt, bot_token, parse_mode="HTML", reply_markup=markup, urlopen_fn=urlopen_fn)
        return

    if data.startswith("m:"):
        action = data.split("m:", 1)[1]
        _answer_callback_query(cb_id, bot_token, urlopen_fn=urlopen_fn)
        cmd_map = {
            "due": "/due",
            "gst": "/gst",
            "pack": "/pack",
            "sum": "/summary",
            "war": "/warranty",
            "bud": "/budget",
            "sub": "/subscriptions",
            "menu": "/menu",
        }
        if action == "add":
            _send_telegram_message(chat_id, "Send a photo or PDF of your bill, or type e.g. 'Paid ₹500 to Sharma Tea Stall for tea'.", bot_token, urlopen_fn=urlopen_fn)
            return
        if action == "ask":
            _send_telegram_message(chat_id, "Type or send a voice note with any question — e.g. 'GST this month' or 'total of this bill'.", bot_token, urlopen_fn=urlopen_fn)
            return
        if action in cmd_map:
            reply_txt, reply_mk = _handle_command_with_markup(cmd_map[action], chat_str, ddb_resource=ddb)
            if reply_txt:
                _send_telegram_message(chat_id, reply_txt, bot_token, reply_markup=reply_mk, urlopen_fn=urlopen_fn)
        return

    if data.startswith("d:"):
        parts = data.split(":", 2)
        act = parts[1] if len(parts) > 1 else ""
        draft_id = parts[2] if len(parts) > 2 else ""
        drafts_tbl = os.environ.get("DRAFT_EXPENSES_TABLE", "").strip()
        exp_tbl = os.environ.get("EXPENSES_TABLE", "").strip()
        if not drafts_tbl or not draft_id:
            _answer_callback_query(cb_id, bot_token, text="Draft not found.", urlopen_fn=urlopen_fn)
            return
        draft = ddb.Table(drafts_tbl).get_item(Key={"userId": user_id, "draftId": draft_id}).get("Item")
        if not draft or str(draft.get("userId") or "") != user_id:
            _answer_callback_query(cb_id, bot_token, text="Draft not found.", urlopen_fn=urlopen_fn)
            return
        if act == "no":
            ddb.Table(drafts_tbl).update_item(
                Key={"userId": user_id, "draftId": draft_id},
                UpdateExpression="SET #s = :c, updatedAt = :now",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":c": "CANCELLED", ":now": utc_now_iso()},
            )
            _answer_callback_query(cb_id, bot_token, text="Cancelled.", urlopen_fn=urlopen_fn)
            _send_telegram_message(chat_id, "Cancelled draft expense.", bot_token, urlopen_fn=urlopen_fn)
            return
        if act == "ok" and exp_tbl:
            if draft.get("status") == "CONFIRMED":
                _answer_callback_query(cb_id, bot_token, text="Already saved.", urlopen_fn=urlopen_fn)
                return
            now = utc_now_iso()
            eid = str(uuid.uuid4())
            ddb.Table(exp_tbl).put_item(
                Item=sanitize_for_dynamodb({
                    "userId": user_id,
                    "expenseId": eid,
                    "vendorName": draft.get("vendorName") or "Manual expense",
                    "total": draft.get("total") or Decimal("0"),
                    "category": draft.get("category") or "Other",
                    "categorySource": "USER",
                    "invoiceDate": draft.get("invoiceDate") or ist_today().isoformat(),
                    "notes": draft.get("notes") or "",
                    "status": "CONFIRMED",
                    "source": "telegram_manual",
                    "createdAt": now,
                    "updatedAt": now,
                })
            )
            ddb.Table(drafts_tbl).update_item(
                Key={"userId": user_id, "draftId": draft_id},
                UpdateExpression="SET #s = :c, expenseId = :e, updatedAt = :now",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":c": "CONFIRMED", ":e": eid, ":now": now},
            )
            _answer_callback_query(cb_id, bot_token, text="Saved!", urlopen_fn=urlopen_fn)
            _send_telegram_message(
                chat_id,
                f"✅ Saved: <b>{escape_telegram_html(draft.get('vendorName'))}</b> — {format_inr_indian(draft.get('total'))} ({escape_telegram_html(draft.get('category'))}).",
                bot_token,
                parse_mode="HTML",
                urlopen_fn=urlopen_fn,
            )
        return

    if data.startswith("v:"):
        links_tbl = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
        link = ddb.Table(links_tbl).get_item(Key={"chatId": chat_str}).get("Item") or {} if links_tbl else {}
        pending_txt = str(link.get("pendingVoiceText") or "").strip()
        if data == "v:ed:1":
            _answer_callback_query(cb_id, bot_token, urlopen_fn=urlopen_fn)
            _send_telegram_message(chat_id, "Okay — please type what you'd like to do instead.", bot_token, urlopen_fn=urlopen_fn)
            return
        if data == "v:ok:1":
            _answer_callback_query(cb_id, bot_token, urlopen_fn=urlopen_fn)
            if not pending_txt:
                _send_telegram_message(chat_id, "Voice prompt expired. Please send it again.", bot_token, urlopen_fn=urlopen_fn)
                return
            if links_tbl:
                ddb.Table(links_tbl).update_item(Key={"chatId": chat_str}, UpdateExpression="REMOVE pendingVoiceText")
            _handle_plain_text_qa_or_draft(
                user_id,
                chat_str,
                pending_txt,
                bot_token,
                ddb_resource=ddb,
                chat_invoker=chat_invoker,
                urlopen_fn=urlopen_fn,
            )
            return


def _handle_plain_text_qa_or_draft(
    user_id: str,
    chat_id: str,
    text: str,
    bot_token: str,
    *,
    ddb_resource: Any | None = None,
    chat_invoker: Any | None = None,
    urlopen_fn: Any | None = None,
) -> None:
    ddb = ddb_resource or boto3.resource("dynamodb")
    parsed_manual = parse_manual_bill_text(text)
    if parsed_manual:
        draft_id = create_manual_draft_item(user_id, parsed_manual, ddb)
        if draft_id:
            v_safe = escape_telegram_html(parsed_manual["vendorName"], max_len=60)
            c_safe = escape_telegram_html(parsed_manual["category"], max_len=30)
            amt_str = format_inr_indian(parsed_manual["total"])
            markup = {
                "inline_keyboard": [
                    [
                        {"text": "Confirm", "callback_data": f"d:ok:{draft_id}"},
                        {"text": "Cancel", "callback_data": f"d:no:{draft_id}"},
                    ]
                ]
            }
            _send_telegram_message(
                chat_id,
                f"Draft expense: <b>{v_safe}</b> — {amt_str} ({c_safe}). Save it?",
                bot_token,
                parse_mode="HTML",
                reply_markup=markup,
                urlopen_fn=urlopen_fn,
            )
            return

    answer = _answer_plain_question(
        user_id,
        chat_id,
        text,
        ddb_resource=ddb,
        chat_invoker=chat_invoker,
    )
    _send_telegram_message(chat_id, answer, bot_token, urlopen_fn=urlopen_fn)


def _handle_voice_message(
    message: dict[str, Any],
    chat_id: str,
    bot_token: str,
    *,
    ddb_resource: Any | None = None,
    transcriber_fn: Any | None = None,
    chat_invoker: Any | None = None,
    urlopen_fn: Any | None = None,
) -> None:
    ddb = ddb_resource or boto3.resource("dynamodb")
    user_id = _get_linked_user_id(chat_id, ddb_resource=ddb)
    if not user_id:
        _send_telegram_message(chat_id, _not_linked_message(_bot_username()), bot_token, urlopen_fn=urlopen_fn)
        return

    voice = message.get("voice") or message.get("audio") or {}
    file_id = str(voice.get("file_id") or "").strip()
    duration = int(voice.get("duration") or 0)
    file_size = int(voice.get("file_size") or 0)
    mime_type = str(voice.get("mime_type") or "audio/ogg").strip()

    max_sec = int(os.environ.get("TELEGRAM_VOICE_MAX_SECONDS", "60"))
    max_bytes = int(os.environ.get("TELEGRAM_VOICE_MAX_BYTES", str(5 * 1024 * 1024)))
    if not file_id or duration > max_sec or file_size > max_bytes:
        _send_telegram_message(
            chat_id,
            f"Voice note is too long or large (max {max_sec}s / 5 MB). Please send a shorter voice note or type your question.",
            bot_token,
            urlopen_fn=urlopen_fn,
        )
        return

    cap = int(os.environ.get("TELEGRAM_VOICE_DAILY_CAP", "20"))
    allowed, _ = _check_and_increment_daily_cap(chat_id, "voice", cap, ddb_resource=ddb)
    if not allowed:
        _send_telegram_message(
            chat_id,
            f"You've reached today's {cap}-voice-note limit. You can still type questions or use /summary, /gst, /recent.",
            bot_token,
            urlopen_fn=urlopen_fn,
        )
        return

    audio_bytes = _download_telegram_file(file_id, bot_token, urlopen_fn=urlopen_fn)
    if not audio_bytes:
        _send_telegram_message(chat_id, "Couldn't download that voice note. Please try again.", bot_token, urlopen_fn=urlopen_fn)
        return

    pref = _get_user_prefs(user_id, ddb_resource=ddb)
    lang = str(pref.get("guidanceLanguage") or "en")
    try:
        fn = transcriber_fn or transcribe_audio
        transcript = str(fn(audio_bytes, mime_type, language_hint=lang) or "").strip()
    except Exception:
        safe_log(logger, "WARNING", "telegram_voice_transcribe_failed")
        _send_telegram_message(chat_id, "Sorry, I couldn't understand that voice note. Please try typing it.", bot_token, urlopen_fn=urlopen_fn)
        return
    finally:
        # Discard audio bytes immediately
        del audio_bytes

    if not transcript:
        _send_telegram_message(chat_id, "I couldn't hear any speech in that voice note.", bot_token, urlopen_fn=urlopen_fn)
        return

    heard_line = f'I heard: "{escape_telegram_html(transcript, max_len=240)}"'
    if is_write_intent_text(transcript):
        links_tbl = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
        if links_tbl:
            ddb.Table(links_tbl).update_item(
                Key={"chatId": chat_id},
                UpdateExpression="SET pendingVoiceText = :t",
                ExpressionAttributeValues={":t": transcript[:300]},
            )
        markup = {
            "inline_keyboard": [
                [
                    {"text": "Yes, do it", "callback_data": "v:ok:1"},
                    {"text": "Edit", "callback_data": "v:ed:1"},
                ]
            ]
        }
        _send_telegram_message(
            chat_id,
            f"{heard_line}\n\nProceed with this?",
            bot_token,
            parse_mode="HTML",
            reply_markup=markup,
            urlopen_fn=urlopen_fn,
        )
        return

    answer = _answer_plain_question(user_id, chat_id, transcript, ddb_resource=ddb, chat_invoker=chat_invoker)
    _send_telegram_message(
        chat_id,
        f"{heard_line}\n\n{escape_telegram_html(answer, max_len=3500)}",
        bot_token,
        parse_mode="HTML",
        urlopen_fn=urlopen_fn,
    )


def lambda_handler(
    event: dict[str, Any],
    context: Any,
    *,
    ssm_client: Any | None = None,
    ddb_resource: Any | None = None,
    s3_client: Any | None = None,
    sqs_client: Any | None = None,
    urlopen_fn: Any | None = None,
    chat_invoker: Any | None = None,
    transcriber_fn: Any | None = None,
) -> dict[str, Any]:
    """Handle Telegram webhook POST updates with mandatory secret-token verification."""
    del context

    try:
        expected_secret = _get_ssm_secret("TELEGRAM_WEBHOOK_SECRET_PARAM", ssm_client=ssm_client)
        bot_token = _get_ssm_secret("TELEGRAM_BOT_TOKEN_PARAM", ssm_client=ssm_client)
    except Exception:
        safe_log(logger, "ERROR", "telegram_ssm_config_error")
        return error_response(500, "INTERNAL_ERROR", "Telegram webhook is not configured.")

    provided_secret = _extract_header_case_insensitive(
        event.get("headers"),
        "X-Telegram-Bot-Api-Secret-Token",
    )
    if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
        safe_log(logger, "WARNING", "telegram_webhook_unauthorized")
        return error_response(403, "FORBIDDEN", "Invalid webhook secret.")

    raw_body = event.get("body") or ""
    if not isinstance(raw_body, str):
        return json_response(200, {"ok": True})
    try:
        update = json.loads(raw_body) if raw_body.strip() else {}
    except json.JSONDecodeError:
        safe_log(logger, "WARNING", "telegram_invalid_json")
        return json_response(200, {"ok": True})

    if isinstance(update, dict) and not _claim_telegram_update(update.get("update_id"), ddb_resource=ddb_resource):
        safe_log(logger, "INFO", "telegram_duplicate_update_skipped")
        return json_response(200, {"ok": True, "deduped": True})

    callback_query = update.get("callback_query") if isinstance(update, dict) else None
    if isinstance(callback_query, dict):
        safe_log(logger, "INFO", "telegram_callback_received")
        cb_data = str(callback_query.get("data") or "")
        if cb_data.startswith("c:"):
            _handle_card_callback(
                callback_query,
                bot_token,
                ddb_resource=ddb_resource,
                urlopen_fn=urlopen_fn,
            )
        elif cb_data.startswith(("u:", "p:", "m:", "d:", "v:")):
            _handle_stage2_callback(
                callback_query,
                bot_token,
                ddb_resource=ddb_resource,
                chat_invoker=chat_invoker,
                urlopen_fn=urlopen_fn,
            )
        elif cb_data.startswith("autopilot:"):
            _handle_autopilot_callback(
                callback_query,
                bot_token,
                ddb_resource=ddb_resource,
                urlopen_fn=urlopen_fn,
            )
        elif cb_data.startswith("batch:"):
            _handle_batch_callback(
                callback_query,
                bot_token,
                ddb_resource=ddb_resource,
                urlopen_fn=urlopen_fn,
            )
        else:
            _handle_guidance_callback(
                callback_query,
                bot_token,
                ddb_resource=ddb_resource,
                urlopen_fn=urlopen_fn,
            )
        return json_response(200, {"ok": True})

    message = update.get("message") if isinstance(update, dict) else None
    if not isinstance(message, dict):
        return json_response(200, {"ok": True})

    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return json_response(200, {"ok": True})

    chat_type = str(chat.get("type") or "private").lower()
    if chat_type in ("group", "supergroup"):
        uid_grp = _get_linked_user_id(str(chat_id), ddb_resource=ddb_resource)
        if not uid_grp:
            return json_response(200, {"ok": True, "ignored": "group_unlinked"})
        pref_grp = _get_user_prefs(uid_grp, ddb_resource=ddb_resource)
        if pref_grp.get("allowTelegramGroup") is not True:
            return json_response(200, {"ok": True, "ignored": "group_not_opted_in"})

    try:
        return _dispatch_message_update(
            message,
            chat_id,
            bot_token,
            ddb_resource=ddb_resource,
            s3_client=s3_client,
            sqs_client=sqs_client,
            urlopen_fn=urlopen_fn,
            chat_invoker=chat_invoker,
            transcriber_fn=transcriber_fn,
        )
    except Exception:
        safe_log(logger, "ERROR", "telegram_dispatch_error")
        _send_telegram_message(
            chat_id,
            "Something went wrong — I'm retrying. Please try again in a moment.",
            bot_token,
            urlopen_fn=urlopen_fn,
        )
        return json_response(200, {"ok": True})


def _dispatch_message_update(
    message: dict[str, Any],
    chat_id: int | str,
    bot_token: str,
    *,
    ddb_resource: Any | None = None,
    s3_client: Any | None = None,
    sqs_client: Any | None = None,
    urlopen_fn: Any | None = None,
    chat_invoker: Any | None = None,
    transcriber_fn: Any | None = None,
) -> dict[str, Any]:

    if _resolve_upload_candidate(message) is not None:
        safe_log(logger, "INFO", "telegram_file_update_received")
        reply = _handle_file_upload(
            message,
            chat_id,
            bot_token,
            ddb_resource=ddb_resource,
            s3_client=s3_client,
            sqs_client=sqs_client,
            urlopen_fn=urlopen_fn,
        )
        if reply:
            _send_telegram_message(chat_id, reply, bot_token, urlopen_fn=urlopen_fn)
        return json_response(200, {"ok": True})

    if isinstance(message.get("voice"), dict) or isinstance(message.get("audio"), dict):
        safe_log(logger, "INFO", "telegram_voice_update_received")
        _handle_voice_message(
            message,
            str(chat_id),
            bot_token,
            ddb_resource=ddb_resource,
            transcriber_fn=transcriber_fn,
            chat_invoker=chat_invoker,
            urlopen_fn=urlopen_fn,
        )
        return json_response(200, {"ok": True})

    text = message.get("text")
    if not isinstance(text, str) or not text.strip():
        return json_response(200, {"ok": True})

    if not text.strip().startswith("/"):
        if _try_handle_pending_edit_total(
            str(chat_id),
            text,
            bot_token,
            ddb_resource=ddb_resource,
            urlopen_fn=urlopen_fn,
        ):
            return json_response(200, {"ok": True})
        user_id = _get_linked_user_id(str(chat_id), ddb_resource=ddb_resource)
        if not user_id:
            _send_telegram_message(chat_id, _not_linked_message(_bot_username()), bot_token, urlopen_fn=urlopen_fn)
        else:
            _handle_plain_text_qa_or_draft(
                user_id,
                str(chat_id),
                text,
                bot_token,
                ddb_resource=ddb_resource,
                chat_invoker=chat_invoker,
                urlopen_fn=urlopen_fn,
            )
        return json_response(200, {"ok": True})

    parts = text.strip().split()
    raw_cmd = parts[0].lower()
    command = raw_cmd.split("@")[0]
    arg = parts[1].strip() if len(parts) >= 2 else ""

    safe_log(logger, "INFO", "telegram_update_received", extra={"command": command})
    if command == "/batch":
        user_id = _get_linked_user_id(str(chat_id), ddb_resource=ddb_resource)
        if not user_id:
            _send_telegram_message(chat_id, _not_linked_message(_bot_username()), bot_token, urlopen_fn=urlopen_fn)
        else:
            batch = _get_or_open_batch(user_id, force_new=True, ddb_resource=ddb_resource)
            bid = str((batch or {}).get("batchId") or "")[:8]
            _send_telegram_message(
                chat_id,
                f"Batch {bid} started! Forward your photos or PDFs now, then send /done when finished.",
                bot_token,
                urlopen_fn=urlopen_fn,
            )
        return json_response(200, {"ok": True})

    if command == "/done":
        user_id = _get_linked_user_id(str(chat_id), ddb_resource=ddb_resource)
        if not user_id:
            _send_telegram_message(chat_id, _not_linked_message(_bot_username()), bot_token, urlopen_fn=urlopen_fn)
        else:
            text_out, markup = _close_latest_batch_summary(user_id, ddb_resource=ddb_resource)
            _send_telegram_message(
                chat_id,
                text_out,
                bot_token,
                reply_markup=markup,
                urlopen_fn=urlopen_fn,
            )
        return json_response(200, {"ok": True})

    if command == "/insight":
        user_id = _get_linked_user_id(str(chat_id), ddb_resource=ddb_resource)
        if not user_id:
            _send_telegram_message(chat_id, _not_linked_message(_bot_username()), bot_token, urlopen_fn=urlopen_fn)
        else:
            msg_text, facts = _build_guidance_for_user(user_id, ddb_resource=ddb_resource)
            buttons = [[{"text": "Why? (3 bills)", "callback_data": "guidance:why"}]]
            items = facts.get("items") or []
            if items and items[0].get("category"):
                cat = str(items[0]["category"])[:40]
                buttons[0].append({"text": "Don't show this again", "callback_data": f"guidance:snooze:{cat}"})
            _send_telegram_message(
                chat_id,
                msg_text,
                bot_token,
                reply_markup={"inline_keyboard": buttons},
                urlopen_fn=urlopen_fn,
            )
        return json_response(200, {"ok": True})

    reply_txt, reply_markup = _handle_command_with_markup(command, str(chat_id), arg=arg, ddb_resource=ddb_resource)
    if reply_txt:
        _send_telegram_message(
            chat_id,
            reply_txt,
            bot_token,
            reply_markup=reply_markup,
            parse_mode="HTML" if command == "/recent" else None,
            urlopen_fn=urlopen_fn,
        )



    return json_response(200, {"ok": True})
