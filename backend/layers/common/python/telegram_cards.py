"""Shared Telegram HTML escaping, file pre-checks, and Bill Card formatting."""

from __future__ import annotations

import html
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from autopilot_policy import format_inr_indian
from config import ALLOWED_CONTENT_TYPES, MAX_UPLOAD_SIZE_BYTES

_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

DEFAULT_QUICK_CATEGORIES: tuple[str, ...] = (
    "Groceries",
    "Food & Dining",
    "Transport",
    "Fuel",
    "Utilities",
    "Office Supplies",
    "Software & Subscriptions",
    "Business Services",
    "Shopping",
    "Healthcare",
    "Travel",
    "Other",
)


def escape_telegram_html(value: Any, *, max_len: int = 200) -> str:
    """Strip control characters and escape HTML entities for Telegram parse_mode=HTML."""
    if value is None:
        return ""
    text = str(value)
    text = _CTRL_RE.sub(" ", text)
    text = " ".join(text.split())
    if max_len > 0 and len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return html.escape(text, quote=False)


def _to_dec(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        d = Decimal(str(val))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def validate_receipt_file_bytes(file_bytes: bytes | None, content_type: str) -> tuple[bool, str | None]:
    """
    Fast pre-check before S3 upload: verify content type, size, and magic bytes.
    Returns (True, None) or (False, friendly_message).
    """
    if content_type not in ALLOWED_CONTENT_TYPES:
        return (
            False,
            "Unsupported file type. Please send a JPG, PNG, or PDF bill.\nTip: lay it flat, good light.",
        )
    if not file_bytes or len(file_bytes) < 8:
        return (
            False,
            "I couldn't read that file — please send a clearer photo.\nTip: lay it flat, good light.",
        )
    if len(file_bytes) > MAX_UPLOAD_SIZE_BYTES:
        return (
            False,
            "That file is over 10 MB. Please send a smaller or clearer photo.\nTip: lay it flat, good light.",
        )

    head = file_bytes[:16]
    if content_type == "image/jpeg":
        if not head.startswith(b"\xff\xd8\xff"):
            return (
                False,
                "That photo looks unreadable — please send a clearer photo.\nTip: lay it flat, good light.",
            )
    elif content_type == "image/png":
        if not head.startswith(b"\x89PNG\r\n\x1a\n"):
            return (
                False,
                "That PNG looks unreadable — please send a clearer photo.\nTip: lay it flat, good light.",
            )
    elif content_type == "image/webp":
        if not (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
            return (
                False,
                "That WebP image looks unreadable — please send a clearer photo.\nTip: lay it flat, good light.",
            )
    elif content_type == "application/pdf":
        if b"%PDF-" not in file_bytes[:1024]:
            return (
                False,
                "That PDF looks unreadable — please send a clearer photo or PDF.\nTip: lay it flat, good light.",
            )

    return True, None


def _format_gst_section(expense: dict[str, Any]) -> str:
    doc_type = str(expense.get("documentType") or "INVOICE").upper()
    if doc_type == "PAYMENT_SCREENSHOT":
        return "GST: no GST details (payment screenshot)"

    slabs = expense.get("gstSlabs") or []
    cgst = _to_dec(expense.get("cgst")) or Decimal("0")
    sgst = _to_dec(expense.get("sgst")) or Decimal("0")
    igst = _to_dec(expense.get("igst")) or Decimal("0")
    cess = _to_dec(expense.get("cess")) or Decimal("0")
    tax_total = _to_dec(expense.get("taxTotal"))
    if tax_total is None:
        tax_total = cgst + sgst + igst + cess

    parts: list[str] = []
    if isinstance(slabs, list) and slabs:
        slab_strs: list[str] = []
        for s in slabs[:4]:
            if not isinstance(s, dict):
                continue
            rate = s.get("rate")
            s_cgst = _to_dec(s.get("cgst")) or Decimal("0")
            s_sgst = _to_dec(s.get("sgst")) or Decimal("0")
            s_igst = _to_dec(s.get("igst")) or Decimal("0")
            rate_label = f"{rate}%" if rate is not None else ""
            if s_igst > 0:
                slab_strs.append(f"IGST {rate_label} {format_inr_indian(s_igst)}".strip())
            elif s_cgst > 0 or s_sgst > 0:
                half_rate = ""
                if rate is not None:
                    r_dec = _to_dec(rate)
                    if r_dec is not None:
                        half_rate = f"{(r_dec / Decimal('2')).normalize():f}%"
                slab_strs.append(
                    f"CGST {half_rate} {format_inr_indian(s_cgst)} + SGST {half_rate} {format_inr_indian(s_sgst)}".replace("  ", " ").strip()
                )
        if slab_strs:
            parts.append("; ".join(slab_strs))
    else:
        comp: list[str] = []
        if cgst > 0:
            comp.append(f"CGST {format_inr_indian(cgst)}")
        if sgst > 0:
            comp.append(f"SGST {format_inr_indian(sgst)}")
        if igst > 0:
            comp.append(f"IGST {format_inr_indian(igst)}")
        if cess > 0:
            comp.append(f"Cess {format_inr_indian(cess)}")
        if comp:
            parts.append(" + ".join(comp))

    if tax_total > 0:
        detail = f" ({parts[0]})" if parts else ""
        return f"GST: {format_inr_indian(tax_total)}{detail}"
    return "GST: ₹0 (no tax)"


def _source_label(source: Any) -> str:
    s = str(source or "AGENT").upper()
    if s == "RULE":
        return "your rule"
    if s == "USER":
        return "you"
    return "auto"


def _doc_type_label(doc_type: Any) -> str:
    dt = str(doc_type or "INVOICE").upper()
    mapping = {
        "INVOICE": "Invoice",
        "CREDIT_NOTE": "Credit note",
        "REFUND_RECEIPT": "Refund receipt",
        "PAYMENT_SCREENSHOT": "Payment screenshot",
        "ESTIMATE": "Estimate",
    }
    return mapping.get(dt, dt.replace("_", " ").title())


def _collect_warnings(expense: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    if expense.get("gstinWarning"):
        warnings.append("GSTIN could not be verified — please check the number")
    if expense.get("taxBreakupWarning"):
        warnings.append("Tax split incomplete")
    issues = expense.get("issues") or []
    codes = {str(i.get("code") or "") for i in issues if isinstance(i, dict)}
    if "DUPLICATE_SUSPECTED" in codes or expense.get("duplicateMerged"):
        warnings.append("Possible duplicate — please verify")
    if expense.get("refundMatchCandidates"):
        warnings.append("Possible refund match found")
    return warnings


def format_bill_card(
    expense: dict[str, Any],
    *,
    month_context: dict[str, Any] | None = None,
    budget_status: str | None = None,
    supplier_balance: dict[str, Any] | None = None,
    warranties: list[dict[str, Any]] | None = None,
    frontend_base_url: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """
    Build a concise, scannable Telegram HTML Bill Card + inline keyboard.
    All untrusted strings are escaped with escape_telegram_html().
    """
    expense_id = str(expense.get("expenseId") or expense.get("receiptId") or "")
    vendor = escape_telegram_html(expense.get("vendorName") or "Unknown vendor", max_len=80)
    inv_no = escape_telegram_html(expense.get("invoiceNumber") or "", max_len=40)
    inv_date = escape_telegram_html(expense.get("invoiceDate") or "Date unknown", max_len=30)

    total_str = format_inr_indian(expense.get("total") or "0")
    sub_dec = _to_dec(expense.get("subtotal"))
    round_dec = _to_dec(expense.get("roundOff"))
    pay_mode = escape_telegram_html(expense.get("paymentMethod") or "Unknown", max_len=30)
    pay_status = str(expense.get("paymentStatus") or "PAID").upper()
    doc_label = escape_telegram_html(_doc_type_label(expense.get("documentType")), max_len=30)

    category = escape_telegram_html(expense.get("category") or "Other", max_len=40)
    cat_who = _source_label(expense.get("categorySource"))
    tags = [escape_telegram_html(t, max_len=24) for t in (expense.get("tags") or [])[:5] if t]

    lines: list[str] = [f"<b>{vendor}</b>"]
    meta_parts = [inv_date]
    if inv_no:
        meta_parts.append(f"#{inv_no}")
    lines.append(" • ".join(meta_parts))

    amt_line = f"<b>Total: {total_str}</b>"
    if sub_dec is not None:
        amt_line += f" (Sub: {format_inr_indian(sub_dec)})"
    if round_dec is not None and round_dec != Decimal("0"):
        sign = "+" if round_dec > 0 else ""
        amt_line += f" • Round off: {sign}{format_inr_indian(round_dec)}"
    lines.append(amt_line)

    lines.append(escape_telegram_html(_format_gst_section(expense), max_len=220))
    lines.append(f"Type: {doc_label} • Pay: {pay_mode} ({escape_telegram_html(pay_status.title())})")

    cat_line = f"Category: <b>{category}</b> ({cat_who})"
    if tags:
        cat_line += " • Tags: " + ", ".join(tags)
    lines.append(cat_line)

    # Status + reasons
    status = str(expense.get("status") or "NEEDS_REVIEW").upper()
    ap_decision = expense.get("autopilotDecision") or {}
    ap_reason = escape_telegram_html(
        expense.get("autopilotReason") or ap_decision.get("reason") or "",
        max_len=160,
    )
    if status == "CONFIRMED":
        reason_suffix = f" — {ap_reason}" if ap_reason else " — Clean bill within your limit"
        lines.append(f"✅ <b>Auto-approved</b>{reason_suffix}")
    else:
        lines.append("⚠️ <b>Needs your attention</b>")
        reasons = ap_decision.get("reasons") or []
        shown = 0
        for r in reasons:
            if isinstance(r, dict):
                txt = escape_telegram_html(r.get("humanSentence") or r.get("code") or "", max_len=140)
                if txt:
                    lines.append(f"• {txt}")
                    shown += 1
            if shown >= 3:
                break
        if shown == 0 and ap_reason:
            lines.append(f"• {ap_reason}")

    for w in _collect_warnings(expense):
        lines.append(f"⚡ {escape_telegram_html(w, max_len=120)}")

    # Monthly context line (always included)
    if month_context:
        m_total = format_inr_indian(month_context.get("monthTotal") or "0")
        c_total = format_inr_indian(month_context.get("categoryTotal") or "0")
        delta_pct = month_context.get("deltaPct")
        delta_str = ""
        if delta_pct is not None:
            sign = "+" if int(delta_pct) > 0 else ""
            delta_str = f" ({sign}{int(delta_pct)}% vs usual)"
        ctx = f"This month: {m_total} spent, {c_total} on {category}{delta_str}"
    else:
        ctx = f"This month: {total_str} spent, {total_str} on {category}"
    if budget_status:
        ctx += f" • {escape_telegram_html(budget_status, max_len=60)}"
    lines.append(ctx)

    # Credit bill supplier balance & due date
    if pay_status in ("UNPAID", "PARTIAL") or (supplier_balance and _to_dec(supplier_balance.get("balanceDue")) and _to_dec(supplier_balance.get("balanceDue")) > 0):
        bal_amt = format_inr_indian(
            (supplier_balance or {}).get("balanceDue")
            or expense.get("balanceDue")
            or expense.get("total")
            or "0"
        )
        due_dt = escape_telegram_html(
            (supplier_balance or {}).get("dueDate") or expense.get("dueDate") or "not set",
            max_len=30,
        )
        lines.append(f"Supplier balance due: {bal_amt} • Due: {due_dt}")

    # Warranty line ONLY if warranty items were created
    if warranties:
        w_parts: list[str] = []
        for w in warranties[:3]:
            name = escape_telegram_html(w.get("itemName") or w.get("description") or "Item", max_len=40)
            exp = escape_telegram_html(w.get("warrantyExpiresAt") or "tracked", max_len=20)
            w_parts.append(f"{name} (exp {exp})")
        lines.append("Warranty: " + ", ".join(w_parts))

    # Inline keyboard buttons (callback_data <= 64 bytes)
    row1: list[dict[str, str]] = []
    if status != "CONFIRMED":
        row1.append({"text": "Confirm", "callback_data": f"c:ok:{expense_id}"})
        row1.append({"text": "Fix now", "callback_data": f"c:fix:{expense_id}"})
    row1.append({"text": "Undo", "callback_data": f"c:un:{expense_id}"})
    row1.append({"text": "Category", "callback_data": f"c:cat:{expense_id}"})

    row2: list[dict[str, str]] = [
        {"text": "Edit total", "callback_data": f"c:tot:{expense_id}"},
        {"text": "Paid / On credit", "callback_data": f"c:pay:{expense_id}"},
    ]
    if expense.get("refundMatchCandidates"):
        row2.append({"text": "Link refund", "callback_data": f"c:ref:{expense_id}"})

    row3: list[dict[str, str]] = [
        {"text": "Details", "callback_data": f"c:det:{expense_id}"},
    ]
    base = (frontend_base_url or "").strip().rstrip("/")
    if base.startswith("https://"):
        row3.append({"text": "Open in app", "url": f"{base}/?page=expenses&expenseId={expense_id}"})
    else:
        row3.append({"text": "Open in app", "callback_data": f"c:app:{expense_id}"})

    keyboard = [r for r in (row1, row2, row3) if r]
    return "\n".join(lines), {"inline_keyboard": keyboard}


def format_line_items_details(expense: dict[str, Any]) -> str:
    """Format line items as a clean escaped Telegram HTML message."""
    vendor = escape_telegram_html(expense.get("vendorName") or "Bill", max_len=60)
    items = expense.get("lineItems") or []
    if not isinstance(items, list) or not items:
        return f"<b>{vendor}</b>\nNo individual line items were extracted for this bill."

    lines = [f"<b>Line items — {vendor}</b>"]
    for idx, it in enumerate(items[:25], start=1):
        if not isinstance(it, dict):
            continue
        desc = escape_telegram_html(it.get("description") or f"Item {idx}", max_len=60)
        qty = it.get("quantity")
        price = it.get("totalPrice") or it.get("amount") or it.get("unitPrice")
        qty_str = f" x{qty}" if qty is not None else ""
        amt_str = f" — {format_inr_indian(price)}" if price is not None else ""
        lines.append(f"{idx}. {desc}{qty_str}{amt_str}")
    if len(items) > 25:
        lines.append(f"…and {len(items) - 25} more item(s).")
    return "\n".join(lines)[:4000]
