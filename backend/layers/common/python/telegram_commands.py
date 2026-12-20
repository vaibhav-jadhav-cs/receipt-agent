"""Deterministic Telegram commands, menus, pagination, and typed-bill draft parsing."""

from __future__ import annotations

import os
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from boto3.dynamodb.conditions import Key

from analytics import ist_today, to_decimal
from autopilot_policy import format_inr_indian
from db import sanitize_for_dynamodb
from telegram_cards import escape_telegram_html
from utils import utc_now_iso

_MANUAL_PAID_RE = re.compile(
    r"^(?:paid|spent)\s+(?:₹|rs\.?|inr)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s+(?:to|at|on)\s+(.+?)(?:\s+for\s+(.+))?$",
    re.IGNORECASE,
)
_MANUAL_ADD_RE = re.compile(
    r"^add\s+(?:₹|rs\.?|inr)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s+(.+?)(?:\s+(?:under|in|for)\s+(.+))?$",
    re.IGNORECASE,
)
_WRITE_INTENT_RE = re.compile(
    r"^\s*(?:add|paid|spent|record|log|edit|change|update|set|confirm|delete|remove|mark)\b",
    re.IGNORECASE,
)

_CATEGORY_HINTS: dict[str, str] = {
    "uber": "Transport",
    "ola": "Transport",
    "auto": "Transport",
    "cab": "Transport",
    "transport": "Transport",
    "tea": "Food & Dining",
    "coffee": "Food & Dining",
    "lunch": "Food & Dining",
    "dinner": "Food & Dining",
    "food": "Food & Dining",
    "groceries": "Groceries",
    "grocery": "Groceries",
    "milk": "Groceries",
    "fuel": "Fuel",
    "petrol": "Fuel",
    "diesel": "Fuel",
    "office": "Office Supplies",
    "rent": "Rent",
    "utilities": "Utilities",
}


def is_write_intent_text(text: str) -> bool:
    """Return True when a transcript or text looks like a state-mutating request."""
    return bool(_WRITE_INTENT_RE.search(text or ""))


def parse_manual_bill_text(text: str) -> dict[str, Any] | None:
    """
    Deterministically parse short typed bills like:
    - 'Paid ₹500 to Sharma Tea Stall for tea'
    - 'add ₹250 Uber under transport'
    Returns dict with vendorName, total (Decimal), category, notes; or None.
    """
    cleaned = " ".join((text or "").strip().split())
    if not cleaned or len(cleaned) > 180 or "?" in cleaned:
        return None

    m = _MANUAL_PAID_RE.match(cleaned)
    notes = ""
    if m:
        amt_raw, vendor_raw, for_raw = m.group(1), m.group(2), m.group(3) or ""
        notes = for_raw.strip()
        cat_hint = for_raw.strip().lower()
    else:
        m2 = _MANUAL_ADD_RE.match(cleaned)
        if not m2:
            return None
        amt_raw, vendor_raw, cat_raw = m2.group(1), m2.group(2), m2.group(3) or ""
        notes = cat_raw.strip()
        cat_hint = (cat_raw or vendor_raw).strip().lower()

    try:
        total = Decimal(amt_raw.replace(",", ""))
        if not total.is_finite() or total <= 0 or total > Decimal("10000000"):
            return None
    except (InvalidOperation, ValueError):
        return None

    vendor = vendor_raw.strip(" .,;:")[:80]
    if not vendor:
        return None

    category = "Other"
    for key, mapped in _CATEGORY_HINTS.items():
        if key in cat_hint or key in vendor.lower():
            category = mapped
            break

    return {
        "vendorName": vendor,
        "total": total,
        "category": category,
        "notes": notes[:120],
        "invoiceDate": ist_today().isoformat(),
    }


def build_menu_keyboard(account_type: str = "PERSONAL") -> dict[str, Any]:
    """Return the 6-button quick menu keyboard tailored to accountType."""
    acct = str(account_type or "PERSONAL").upper()
    if acct == "BUSINESS":
        rows = [
            [
                {"text": "Due", "callback_data": "m:due"},
                {"text": "GST", "callback_data": "m:gst"},
                {"text": "Pack", "callback_data": "m:pack"},
            ],
            [
                {"text": "Add bill", "callback_data": "m:add"},
                {"text": "Summary", "callback_data": "m:sum"},
                {"text": "Ask", "callback_data": "m:ask"},
            ],
        ]
    else:
        rows = [
            [
                {"text": "Summary", "callback_data": "m:sum"},
                {"text": "Warranty", "callback_data": "m:war"},
                {"text": "Budget", "callback_data": "m:bud"},
            ],
            [
                {"text": "Subscriptions", "callback_data": "m:sub"},
                {"text": "Add bill", "callback_data": "m:add"},
                {"text": "Ask", "callback_data": "m:ask"},
            ],
        ]
    return {"inline_keyboard": rows}


def is_feature_enabled(pref: dict[str, Any], feature: str) -> bool:
    """Check whether a feature is active for the user's setup."""
    acct = str(pref.get("accountType") or "PERSONAL").upper()
    if feature == "due":
        if "buysOnCredit" in pref:
            return bool(pref.get("buysOnCredit"))
        return acct == "BUSINESS"
    if feature == "gst":
        if "gstEnabled" in pref:
            return bool(pref.get("gstEnabled"))
        return True
    if feature == "pack":
        if "caPackEnabled" in pref:
            return bool(pref.get("caPackEnabled"))
        return acct == "BUSINESS" or bool(pref.get("caEmail"))
    return True


def build_help_text(bot_username: str, pref: dict[str, Any]) -> str:
    """List only commands enabled for the user's setup."""
    lines = [
        f"@{bot_username} commands:",
        "/start - Link account & quick tour",
        "/menu - Quick action menu",
        "/help - Show available commands",
        "/summary - This month spend summary",
        "/gst - This month GST breakup",
        "/recent - Last 5 bills with actions",
    ]
    if is_feature_enabled(pref, "due"):
        lines.append("/due - Due & overdue supplier bills")
    lines.extend([
        "/warranty - Active & expiring warranties",
        "/budget - Category budget status",
        "/insight - Latest weekly spending guidance",
        "/subscriptions - Active subscriptions",
    ])
    if is_feature_enabled(pref, "pack"):
        lines.append("/pack - CA GST pack for this month")
    lines.extend([
        "/batch - Start a multi-bill batch",
        "/done - Finish batch & choose output",
        "/undo - Undo last Autopilot action",
        "/settings - View your My Setup summary",
        "/unlink - Unlink this Telegram chat",
        "\nOr just ask any question in plain English, Hindi, or Hinglish!",
    ])
    return "\n".join(lines)


def query_gst_summary(user_id: str, ddb_resource: Any) -> str:
    exp_tbl = os.environ.get("EXPENSES_TABLE", "").strip()
    if not exp_tbl:
        return "GST summary is unavailable."
    today = ist_today()
    start_d = f"{today.year:04d}-{today.month:02d}-01"
    end_d = f"{today.year:04d}-{today.month:02d}-31"
    table = ddb_resource.Table(exp_tbl)
    cgst = sgst = igst = cess = Decimal("0")
    itc_eligible = Decimal("0")
    count = 0
    kwargs: dict[str, Any] = {
        "IndexName": "ByDate",
        "KeyConditionExpression": Key("userId").eq(user_id) & Key("invoiceDate").between(start_d, end_d),
    }
    while True:
        resp = table.query(**kwargs)
        for it in resp.get("Items") or []:
            if it.get("status") not in ("VALIDATED", "CONFIRMED"):
                continue
            count += 1
            c = to_decimal(it.get("cgst")) or Decimal("0")
            s = to_decimal(it.get("sgst")) or Decimal("0")
            ig = to_decimal(it.get("igst")) or Decimal("0")
            cs = to_decimal(it.get("cess")) or Decimal("0")
            cgst += c
            sgst += s
            igst += ig
            cess += cs
            if not it.get("gstinWarning") and (c + s + ig + cs) > 0:
                itc_eligible += c + s + ig + cs
        lk = resp.get("LastEvaluatedKey")
        if not lk:
            break
        kwargs["ExclusiveStartKey"] = lk

    total_gst = cgst + sgst + igst + cess
    if count == 0:
        return f"GST this month ({today.year:04d}-{today.month:02d}): 0 confirmed bills."
    return (
        f"GST this month ({today.year:04d}-{today.month:02d}, {count} bill(s)):\n"
        f"• Total GST: {format_inr_indian(total_gst)}\n"
        f"• CGST: {format_inr_indian(cgst)} | SGST: {format_inr_indian(sgst)} | IGST: {format_inr_indian(igst)}\n"
        f"• ITC-ready GST: {format_inr_indian(itc_eligible)}"
    )


def query_recent_bills(user_id: str, ddb_resource: Any, *, page: int = 0, page_size: int = 5) -> tuple[str, dict[str, Any]]:
    exp_tbl = os.environ.get("EXPENSES_TABLE", "").strip()
    if not exp_tbl:
        return "Recent bills lookup is unavailable.", build_menu_keyboard()
    items = ddb_resource.Table(exp_tbl).query(KeyConditionExpression=Key("userId").eq(user_id)).get("Items") or []
    items = [it for it in items if not it.get("hidden")]
    items.sort(key=lambda x: (str(x.get("invoiceDate") or ""), str(x.get("createdAt") or "")), reverse=True)
    if not items:
        return "No bills yet. Send a photo or PDF anytime!", build_menu_keyboard()

    page = max(0, page)
    start = page * page_size
    slice_items = items[start : start + page_size]
    if not slice_items and page > 0:
        page = 0
        start = 0
        slice_items = items[:page_size]

    lines = [f"<b>Recent bills</b> (page {page + 1}):"]
    rows: list[list[dict[str, str]]] = []
    for idx, it in enumerate(slice_items, start=start + 1):
        eid = str(it.get("expenseId") or "")
        vendor = escape_telegram_html(it.get("vendorName") or "Unknown", max_len=35)
        dt = escape_telegram_html(it.get("invoiceDate") or "", max_len=15)
        tot = format_inr_indian(it.get("total") or "0")
        st = "✅" if it.get("status") == "CONFIRMED" else "⚠️"
        lines.append(f"{idx}. {st} <b>{vendor}</b> — {tot} ({dt})")
        if eid:
            rows.append([{"text": f"View #{idx}: {str(it.get('vendorName') or 'Bill')[:20]}", "callback_data": f"c:det:{eid}"}])

    nav_row: list[dict[str, str]] = []
    if page > 0:
        nav_row.append({"text": "⬅️ Prev", "callback_data": f"p:rec:{page - 1}"})
    if start + page_size < len(items):
        nav_row.append({"text": "Next ➡️", "callback_data": f"p:rec:{page + 1}"})
    if nav_row:
        rows.append(nav_row)
    rows.append([{"text": "Back to menu", "callback_data": "m:menu"}])
    return "\n".join(lines), {"inline_keyboard": rows}


def query_due_summary(user_id: str, pref: dict[str, Any], ddb_resource: Any) -> str:
    exp_tbl = os.environ.get("EXPENSES_TABLE", "").strip()
    items = ddb_resource.Table(exp_tbl).query(KeyConditionExpression=Key("userId").eq(user_id)).get("Items") or [] if exp_tbl else []
    unpaid = [
        it for it in items
        if not it.get("hidden") and str(it.get("paymentStatus") or "PAID").upper() in ("UNPAID", "PARTIAL")
    ]
    if not unpaid and not is_feature_enabled(pref, "due"):
        return "Supplier credit tracking is turned off. Turn it on in Settings -> My Setup -> 'Do you buy on credit from suppliers?' to track due bills."
    if not unpaid:
        return "All supplier bills are paid — ₹0 due!"

    today_str = ist_today().isoformat()
    total_due = Decimal("0")
    overdue_count = 0
    lines = ["Due to suppliers:"]
    for it in unpaid[:5]:
        bal = to_decimal(it.get("balanceDue") or it.get("total")) or Decimal("0")
        total_due += bal
        due_d = str(it.get("dueDate") or "")
        if due_d and due_d < today_str:
            overdue_count += 1
        vendor = str(it.get("vendorName") or "Supplier")[:40]
        lines.append(f"• {vendor}: {format_inr_indian(bal)}" + (f" (due {due_d})" if due_d else ""))
    header = f"Total due: {format_inr_indian(total_due)} across {len(unpaid)} bill(s)"
    if overdue_count:
        header += f" ({overdue_count} overdue)"
    lines.insert(0, header)
    return "\n".join(lines)


def query_budget_summary(user_id: str, ddb_resource: Any) -> str:
    b_tbl = os.environ.get("BUDGETS_TABLE", "").strip()
    exp_tbl = os.environ.get("EXPENSES_TABLE", "").strip()
    if not b_tbl:
        return "Budgets are not configured."
    budgets = ddb_resource.Table(b_tbl).query(KeyConditionExpression=Key("userId").eq(user_id)).get("Items") or []
    if not budgets:
        return "No budgets set yet. You can add category budgets in the Receipt Agent web app under Money -> Budgets."
    today = ist_today()
    start_d = f"{today.year:04d}-{today.month:02d}-01"
    end_d = f"{today.year:04d}-{today.month:02d}-31"
    cat_spend: dict[str, Decimal] = {}
    if exp_tbl:
        resp = ddb_resource.Table(exp_tbl).query(
            IndexName="ByDate",
            KeyConditionExpression=Key("userId").eq(user_id) & Key("invoiceDate").between(start_d, end_d),
        )
        for it in resp.get("Items") or []:
            if it.get("status") not in ("VALIDATED", "CONFIRMED"):
                continue
            cat = str(it.get("category") or "Other").lower()
            cat_spend[cat] = cat_spend.get(cat, Decimal("0")) + (to_decimal(it.get("total")) or Decimal("0"))

    lines = [f"Budgets ({today.year:04d}-{today.month:02d}):"]
    for b in budgets[:8]:
        cat = str(b.get("category") or "Other")
        limit_amt = to_decimal(b.get("monthlyLimit") or b.get("amount")) or Decimal("0")
        spent = cat_spend.get(cat.lower(), Decimal("0"))
        pct = int((spent * Decimal("100")) / limit_amt) if limit_amt > 0 else 0
        lines.append(f"• {cat}: {format_inr_indian(spent)} / {format_inr_indian(limit_amt)} ({pct}%)")
    return "\n".join(lines)


def undo_latest_autopilot(user_id: str, ddb_resource: Any) -> str:
    audit_tbl = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
    exp_tbl = os.environ.get("EXPENSES_TABLE", "").strip()
    if not audit_tbl or not exp_tbl:
        return "Undo is currently unavailable."
    items = ddb_resource.Table(audit_tbl).query(KeyConditionExpression=Key("userId").eq(user_id)).get("Items") or []
    candidates = [it for it in items if not it.get("undone") and it.get("expenseId")]
    candidates.sort(key=lambda x: str(x.get("createdAt") or ""), reverse=True)
    if not candidates:
        return "Nothing recent to undo."
    rec = candidates[0]
    audit_id = str(rec["auditId"])
    expense_id = str(rec["expenseId"])
    now = utc_now_iso()
    ddb_resource.Table(audit_tbl).update_item(
        Key={"userId": user_id, "auditId": audit_id},
        UpdateExpression="SET undone = :u, undoneAt = :now",
        ExpressionAttributeValues={":u": True, ":now": now},
    )
    ddb_resource.Table(exp_tbl).update_item(
        Key={"userId": user_id, "expenseId": expense_id},
        UpdateExpression="SET #s = :nr, needsReview = :t, autopilotApproved = :f, updatedAt = :now",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":nr": "NEEDS_REVIEW", ":t": True, ":f": False, ":now": now},
    )
    return f"↩️ Undid last Autopilot action ({rec.get('what', 'AUTO_APPROVE')}). Moved bill back to Needs Review."


def create_manual_draft_item(user_id: str, parsed: dict[str, Any], ddb_resource: Any) -> str | None:
    """Create a pending draft in DRAFT_EXPENSES_TABLE (or TelegramLinks fallback) and return draftId."""
    drafts_tbl = os.environ.get("DRAFT_EXPENSES_TABLE", "").strip()
    if not drafts_tbl:
        return None
    import uuid
    draft_id = str(uuid.uuid4())
    now = utc_now_iso()
    item = sanitize_for_dynamodb({
        "userId": user_id,
        "draftId": draft_id,
        "vendorName": parsed["vendorName"],
        "total": parsed["total"],
        "category": parsed["category"],
        "invoiceDate": parsed["invoiceDate"],
        "notes": parsed.get("notes") or "",
        "status": "PENDING",
        "source": "telegram",
        "createdAt": now,
    })
    ddb_resource.Table(drafts_tbl).put_item(Item=item)
    return draft_id
