"""Lambda handler to send/edit Telegram Bill Cards when receipt processing completes or times out."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import timedelta
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from analytics import ist_today, to_decimal
from telegram_cards import format_bill_card
from utils import get_logger, safe_log, utc_now_iso

logger = get_logger(__name__)

_SECRET_CACHE: dict[str, str] = {}


def reset_secret_cache() -> None:
    """Clear cached SSM secrets (for tests)."""
    _SECRET_CACHE.clear()


def _get_bot_token(ssm_client: Any | None = None) -> str:
    param_name = os.environ.get("TELEGRAM_BOT_TOKEN_PARAM", "").strip()
    if not param_name:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN_PARAM")
    if param_name in _SECRET_CACHE:
        return _SECRET_CACHE[param_name]
    client = ssm_client or boto3.client("ssm")
    resp = client.get_parameter(Name=param_name, WithDecryption=True)
    val = str((resp.get("Parameter") or {}).get("Value") or "").strip()
    if not val:
        raise RuntimeError("Empty Telegram bot token")
    _SECRET_CACHE[param_name] = val
    return val


def _telegram_api_post(
    method: str,
    body: dict[str, Any],
    bot_token: str,
    *,
    urlopen_fn: Any | None = None,
) -> dict[str, Any] | None:
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urlopen_fn or urllib.request.urlopen
    try:
        with opener(req, timeout=8) as resp:
            raw = resp.read().decode("utf-8") if hasattr(resp, "read") else "{}"
            return json.loads(raw) if raw.strip() else {"ok": True}
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError):
        safe_log(logger, "WARNING", "telegram_notify_api_failed", extra={"method": method})
        return None


def _edit_or_send(
    chat_id: str,
    message_id: str | None,
    text: str,
    bot_token: str,
    *,
    parse_mode: str | None = None,
    reply_markup: dict[str, Any] | None = None,
    urlopen_fn: Any | None = None,
) -> bool:
    if message_id:
        try:
            msg_id_val: int | str = int(message_id)
        except ValueError:
            msg_id_val = message_id
        edit_body: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": msg_id_val,
            "text": text,
        }
        if parse_mode:
            edit_body["parse_mode"] = parse_mode
        if reply_markup:
            edit_body["reply_markup"] = reply_markup
        res = _telegram_api_post("editMessageText", edit_body, bot_token, urlopen_fn=urlopen_fn)
        if res and res.get("ok", True):
            return True

    send_body: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if parse_mode:
        send_body["parse_mode"] = parse_mode
    if reply_markup:
        send_body["reply_markup"] = reply_markup
    res = _telegram_api_post("sendMessage", send_body, bot_token, urlopen_fn=urlopen_fn)
    return bool(res and res.get("ok", True))


def _query_month_context(
    user_id: str,
    category: str,
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    exp_tbl = os.environ.get("EXPENSES_TABLE", "").strip()
    if not exp_tbl:
        return {}
    ddb = ddb_resource or boto3.resource("dynamodb")
    table = ddb.Table(exp_tbl)
    today = ist_today()
    month_start = f"{today.year:04d}-{today.month:02d}-01"
    month_end = f"{today.year:04d}-{today.month:02d}-31"
    prev_end = (today.replace(day=1) - timedelta(days=1))
    prev_start = prev_end.replace(day=1).isoformat()

    month_total = Decimal("0")
    cat_total = Decimal("0")
    prev_cat_total = Decimal("0")

    def _sum_range(start_d: str, end_d: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "IndexName": "ByDate",
            "KeyConditionExpression": Key("userId").eq(user_id) & Key("invoiceDate").between(start_d, end_d),
        }
        while True:
            resp = table.query(**kwargs)
            out.extend(resp.get("Items") or [])
            lk = resp.get("LastEvaluatedKey")
            if not lk:
                break
            kwargs["ExclusiveStartKey"] = lk
        return out

    try:
        for it in _sum_range(month_start, month_end):
            if it.get("status") not in ("VALIDATED", "CONFIRMED"):
                continue
            amt = to_decimal(it.get("total")) or Decimal("0")
            month_total += amt
            if str(it.get("category") or "") == category:
                cat_total += amt

        for it in _sum_range(prev_start, prev_end.isoformat()):
            if it.get("status") not in ("VALIDATED", "CONFIRMED"):
                continue
            if str(it.get("category") or "") == category:
                prev_cat_total += to_decimal(it.get("total")) or Decimal("0")
    except Exception:
        return {}

    delta_pct: int | None = None
    if prev_cat_total > 0:
        delta_pct = int(((cat_total - prev_cat_total) * Decimal("100")) / prev_cat_total)

    return {
        "monthTotal": month_total,
        "categoryTotal": cat_total,
        "deltaPct": delta_pct,
    }


def _query_budget_status(
    user_id: str,
    category: str,
    category_total: Decimal,
    *,
    ddb_resource: Any | None = None,
) -> str | None:
    budgets_tbl = os.environ.get("BUDGETS_TABLE", "").strip()
    if not budgets_tbl or not category:
        return None
    ddb = ddb_resource or boto3.resource("dynamodb")
    try:
        resp = ddb.Table(budgets_tbl).query(KeyConditionExpression=Key("userId").eq(user_id))
        for it in resp.get("Items") or []:
            if str(it.get("category") or "").lower() == category.lower():
                limit_amt = to_decimal(it.get("monthlyLimit") or it.get("amount"))
                if limit_amt and limit_amt > 0:
                    pct = int((category_total * Decimal("100")) / limit_amt)
                    return f"Budget: {pct}% used"
    except Exception:
        return None
    return None


def _query_expense_warranties(
    user_id: str,
    expense_id: str,
    *,
    ddb_resource: Any | None = None,
) -> list[dict[str, Any]]:
    w_tbl = os.environ.get("WARRANTY_ITEMS_TABLE", "").strip()
    if not w_tbl:
        return []
    ddb = ddb_resource or boto3.resource("dynamodb")
    try:
        resp = ddb.Table(w_tbl).query(KeyConditionExpression=Key("userId").eq(user_id))
        return [
            it for it in (resp.get("Items") or [])
            if str(it.get("expenseId") or "") == expense_id and it.get("status") == "ACTIVE"
        ]
    except Exception:
        return []


def _claim_notification(
    receipts_table: Any,
    user_id: str,
    receipt_id: str,
    target_status: str,
) -> bool:
    """Atomically claim notification for (receipt_id, target_status) so retries never duplicate."""
    try:
        receipts_table.update_item(
            Key={"userId": user_id, "receiptId": receipt_id},
            UpdateExpression="SET telegramNotifiedStatus = :s, telegramNotifiedAt = :now",
            ConditionExpression="attribute_not_exists(telegramNotifiedStatus) OR telegramNotifiedStatus <> :s",
            ExpressionAttributeValues={":s": target_status, ":now": utc_now_iso()},
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def _handle_pipeline_notification(
    event: dict[str, Any],
    *,
    ddb_resource: Any | None = None,
    ssm_client: Any | None = None,
    urlopen_fn: Any | None = None,
) -> dict[str, Any]:
    user_id = str(event.get("userId") or "").strip()
    receipt_id = str(event.get("receiptId") or "").strip()
    target_status = str(event.get("status") or "PROCESSED").upper()
    if not user_id or not receipt_id:
        return {"skipped": True, "reason": "MISSING_IDS"}

    receipts_tbl_name = os.environ.get("RECEIPTS_TABLE", "").strip()
    if not receipts_tbl_name:
        return {"skipped": True, "reason": "NO_RECEIPTS_TABLE"}

    ddb = ddb_resource or boto3.resource("dynamodb")
    receipts_tbl = ddb.Table(receipts_tbl_name)
    receipt = receipts_tbl.get_item(Key={"userId": user_id, "receiptId": receipt_id}).get("Item") or {}
    if receipt.get("source") != "telegram" or not receipt.get("telegramChatId"):
        return {"skipped": True, "reason": "NOT_TELEGRAM"}

    if not _claim_notification(receipts_tbl, user_id, receipt_id, target_status):
        return {"skipped": True, "reason": "ALREADY_NOTIFIED"}

    chat_id = str(receipt["telegramChatId"])
    message_id = str(receipt.get("telegramMessageId") or "").strip() or None
    bot_token = _get_bot_token(ssm_client=ssm_client)

    if target_status == "FAILED":
        err_code = str(receipt.get("errorCode") or "")
        if err_code == "UNSUPPORTED_DOCUMENT":
            msg = "I couldn't read that file — please send a clearer photo.\nTip: lay it flat, good light."
        else:
            msg = "Sorry, I couldn't read that bill cleanly — please send a clearer photo.\nTip: lay it flat, good light."
        ok = _edit_or_send(chat_id, message_id, msg, bot_token, urlopen_fn=urlopen_fn)
        safe_log(logger, "INFO", "telegram_notify_failed_sent", extra={"ok": ok})
        return {"notified": ok, "status": "FAILED"}

    expenses_tbl_name = os.environ.get("EXPENSES_TABLE", "").strip()
    expense = (
        ddb.Table(expenses_tbl_name).get_item(Key={"userId": user_id, "expenseId": receipt_id}).get("Item")
        if expenses_tbl_name
        else None
    )
    if not expense:
        ok = _edit_or_send(
            chat_id,
            message_id,
            "Your bill was processed. Open Receipt Agent to view it.",
            bot_token,
            urlopen_fn=urlopen_fn,
        )
        return {"notified": ok, "status": "PROCESSED_NO_EXPENSE"}

    cat = str(expense.get("category") or "Other")
    month_ctx = _query_month_context(user_id, cat, ddb_resource=ddb)
    budget_str = _query_budget_status(
        user_id,
        cat,
        to_decimal(month_ctx.get("categoryTotal")) or Decimal("0"),
        ddb_resource=ddb,
    )
    warranties = _query_expense_warranties(user_id, receipt_id, ddb_resource=ddb)
    card_text, markup = format_bill_card(
        expense,
        month_context=month_ctx,
        budget_status=budget_str,
        warranties=warranties,
        frontend_base_url=os.environ.get("FRONTEND_BASE_URL", ""),
    )
    ok = _edit_or_send(
        chat_id,
        message_id,
        card_text,
        bot_token,
        parse_mode="HTML",
        reply_markup=markup,
        urlopen_fn=urlopen_fn,
    )
    # Smart follow-up: ask once if payment info is missing on a supplier bill
    pay_method = str(expense.get("paymentMethod") or "").strip().upper()
    pay_source = str(expense.get("paymentMethodSource") or "").strip().upper()
    if ok and pay_method in ("", "UNKNOWN") and pay_source != "USER":
        _telegram_api_post(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": "Was this bill paid or on credit?",
                "reply_markup": {
                    "inline_keyboard": [
                        [
                            {"text": "Paid", "callback_data": f"c:sp:P:{receipt_id}"},
                            {"text": "On credit", "callback_data": f"c:sp:C:{receipt_id}"},
                        ]
                    ]
                },
            },
            bot_token,
            urlopen_fn=urlopen_fn,
        )
    safe_log(logger, "INFO", "telegram_notify_card_sent", extra={"ok": ok})
    return {"notified": ok, "status": "PROCESSED"}


def _handle_delay_record(
    payload: dict[str, Any],
    *,
    ddb_resource: Any | None = None,
    ssm_client: Any | None = None,
    urlopen_fn: Any | None = None,
) -> dict[str, Any]:
    if payload.get("kind") != "STILL_READING":
        return {"skipped": True}
    user_id = str(payload.get("userId") or "").strip()
    receipt_id = str(payload.get("receiptId") or "").strip()
    chat_id = str(payload.get("chatId") or "").strip()
    message_id = str(payload.get("messageId") or "").strip() or None
    if not user_id or not receipt_id or not chat_id:
        return {"skipped": True}

    receipts_tbl_name = os.environ.get("RECEIPTS_TABLE", "").strip()
    if not receipts_tbl_name:
        return {"skipped": True}
    ddb = ddb_resource or boto3.resource("dynamodb")
    tbl = ddb.Table(receipts_tbl_name)
    rec = tbl.get_item(Key={"userId": user_id, "receiptId": receipt_id}).get("Item") or {}
    if rec.get("status") in ("PROCESSED", "FAILED") or rec.get("telegramNotifiedStatus"):
        return {"skipped": True, "reason": "ALREADY_DONE"}

    try:
        tbl.update_item(
            Key={"userId": user_id, "receiptId": receipt_id},
            UpdateExpression="SET stillReadingSent = :t",
            ConditionExpression="attribute_not_exists(stillReadingSent) AND attribute_not_exists(telegramNotifiedStatus)",
            ExpressionAttributeValues={":t": True},
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return {"skipped": True, "reason": "ALREADY_SENT"}
        raise

    bot_token = _get_bot_token(ssm_client=ssm_client)
    ok = _edit_or_send(
        chat_id,
        message_id,
        "Still reading this one, I'll message you when it is done.",
        bot_token,
        urlopen_fn=urlopen_fn,
    )
    return {"stillReadingSent": ok}


def lambda_handler(
    event: dict[str, Any],
    _context: Any,
    *,
    ddb_resource: Any | None = None,
    ssm_client: Any | None = None,
    urlopen_fn: Any | None = None,
) -> dict[str, Any]:
    """Handle Step Functions pipeline completion or SQS 90s delay check."""
    if isinstance(event.get("Records"), list):
        results = []
        for rec in event["Records"]:
            body = rec.get("body") or "{}"
            try:
                payload = json.loads(body) if isinstance(body, str) else dict(body)
            except json.JSONDecodeError:
                continue
            results.append(
                _handle_delay_record(
                    payload,
                    ddb_resource=ddb_resource,
                    ssm_client=ssm_client,
                    urlopen_fn=urlopen_fn,
                )
            )
        return {"processed": len(results)}

    return _handle_pipeline_notification(
        event,
        ddb_resource=ddb_resource,
        ssm_client=ssm_client,
        urlopen_fn=urlopen_fn,
    )
