"""Deterministic document type, payment method, credit-note matching, and refund helpers (zero LLM calls)."""

from __future__ import annotations

import difflib
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Iterable

from analytics import fmt_money, is_credit_document, signed_expense_amount, to_decimal
from config import (
    DOCUMENT_TYPES,
    PAYMENT_METHODS,
    REFUND_STATUSES,
)
from models import ValidationError
from vendor_key import normalize_vendor_key

_NON_RETURNABLE_RE = re.compile(
    r"\b(?:no\s+return|non[\s-]*returnable|non[\s-]*refundable|no\s+refund)\b",
    re.IGNORECASE,
)
_CREDIT_NOTE_RE = re.compile(
    r"(?:\bcredit\s*note\b|\bcredit\s*memo\b|\bcr\.?\s*note\b|\brefund(?:\s+receipt|\s+voucher|\s+issued)?\b|"
    r"क्रेडिट\s*नोट|रिफंड)",
    re.IGNORECASE,
)
_RETURN_RE = re.compile(
    r"(?:\bsales\s*return\b|\breturn\s*(?:receipt|memo|invoice|slip|order)\b|\bgoods\s*return(?:ed)?\b|\breturned\s+items?\b|"
    r"वापसी|बिक्री\s*वापसी)",
    re.IGNORECASE,
)

_PAYMENT_METHOD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "UPI",
        re.compile(
            r"(?:\bupi\b|\bgpay\b|\bgoogle\s*pay\b|\bphonepe\b|\bpaytm\b(?!\s*wallet)|\bbhim\b|"
            r"@[a-z0-9]*(?:okaxis|okicici|oksbi|okhdfcbank|ybl|ibl|axl|paytm)\b|"
            r"यूपीआई|फोनपे|गूगल\s*पे)",
            re.IGNORECASE,
        ),
    ),
    (
        "CARD",
        re.compile(
            r"(?:\bvisa\b|\bmaster\s*card\b|\brupay\b|\bamex\b|\bcredit\s*card\b|\bdebit\s*card\b|"
            r"\bcard\s*(?:payment|paid|sale|no)\b|\bpos\b|कार्ड)",
            re.IGNORECASE,
        ),
    ),
    (
        "NETBANKING",
        re.compile(
            r"(?:\bneft\b|\bimps\b|\brtgs\b|\bnet\s*banking\b|\binternet\s*banking\b|\bbank\s*transfer\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "WALLET",
        re.compile(
            r"(?:\bamazon\s*pay\b|\bmobikwik\b|\bfreecharge\b|\bpaytm\s*wallet\b|\bsimpl\b|\blazypay\b|\bwallet\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "CASH",
        re.compile(
            r"(?:\bcash\b|\bpaid\s+in\s+cash\b|\bnakad\b|नकद)",
            re.IGNORECASE,
        ),
    ),
)

_ALLOWED_DOC_SET = frozenset(DOCUMENT_TYPES)
_ALLOWED_PM_SET = frozenset(PAYMENT_METHODS)
_ALLOWED_REFUND_SET = frozenset(REFUND_STATUSES)


def validate_document_type(raw: Any) -> str:
    if raw is None or raw == "":
        return "INVOICE"
    if not isinstance(raw, str):
        raise ValidationError("INVALID_DOCUMENT_TYPE", "documentType must be a string.")
    val = raw.strip().upper()
    if val not in _ALLOWED_DOC_SET:
        raise ValidationError(
            "INVALID_DOCUMENT_TYPE",
            f"documentType must be one of {list(DOCUMENT_TYPES)}.",
        )
    return val


def validate_payment_method(raw: Any) -> str:
    if raw is None or raw == "":
        return "UNKNOWN"
    if not isinstance(raw, str):
        raise ValidationError("INVALID_PAYMENT_METHOD", "paymentMethod must be a string.")
    cleaned = raw.strip().upper().replace(" ", "").replace("-", "").replace("_", "")
    alias_map = {
        "GPAY": "UPI",
        "GOOGLEPAY": "UPI",
        "PHONEPE": "UPI",
        "PAYTM": "UPI",
        "BHIM": "UPI",
        "CREDITCARD": "CARD",
        "DEBITCARD": "CARD",
        "POS": "CARD",
        "NETBANKING": "NETBANKING",
        "NEFT": "NETBANKING",
        "IMPS": "NETBANKING",
    }
    val = alias_map.get(cleaned, raw.strip().upper())
    if val not in _ALLOWED_PM_SET:
        raise ValidationError(
            "INVALID_PAYMENT_METHOD",
            f"paymentMethod must be one of {list(PAYMENT_METHODS)}.",
        )
    return val


def validate_refund_status(raw: Any) -> str:
    if raw is None or raw == "":
        return "NONE"
    if not isinstance(raw, str):
        raise ValidationError("INVALID_REFUND_STATUS", "refundStatus must be a string.")
    val = raw.strip().upper()
    if val not in _ALLOWED_REFUND_SET:
        raise ValidationError(
            "INVALID_REFUND_STATUS",
            f"refundStatus must be one of {list(REFUND_STATUSES)}.",
        )
    return val


def detect_document_type(
    extraction: dict[str, Any],
    ocr_lines: Iterable[str] = (),
) -> str:
    """
    Deterministically detect INVOICE | CREDIT_NOTE | RETURN from OCR lines and negative totals.
    Defaults to INVOICE.
    """
    candidates = [str(line) for line in ocr_lines if isinstance(line, str) and line.strip()]
    for extra in (extraction.get("invoiceNumber"), extraction.get("vendorName")):
        if isinstance(extra, str) and extra.strip():
            candidates.append(extra)

    filtered_lines = [line for line in candidates if not _NON_RETURNABLE_RE.search(line)]
    joined = "\n".join(filtered_lines)

    has_credit_note = bool(_CREDIT_NOTE_RE.search(joined))
    has_return = bool(_RETURN_RE.search(joined))

    total_dec = to_decimal(extraction.get("total"))
    is_negative_total = total_dec is not None and total_dec < Decimal("0")

    if has_credit_note:
        return "CREDIT_NOTE"
    if has_return:
        return "RETURN"
    if is_negative_total:
        return "CREDIT_NOTE"
    return "INVOICE"


def detect_payment_method(
    ocr_lines: Iterable[str] = (),
    extraction: dict[str, Any] | None = None,
) -> str:
    """
    Deterministically detect printed paymentMethod from OCR text.
    If zero or more than one distinct payment method matches, returns 'UNKNOWN'.
    """
    chunks = [str(line) for line in ocr_lines if isinstance(line, str) and line.strip()]
    if isinstance(extraction, dict):
        for item in extraction.get("lineItems") or []:
            if isinstance(item, dict) and isinstance(item.get("description"), str):
                chunks.append(item["description"])
    text = "\n".join(chunks)
    if not text.strip():
        return "UNKNOWN"

    matched: set[str] = set()
    for method_name, pattern in _PAYMENT_METHOD_PATTERNS:
        if pattern.search(text):
            matched.add(method_name)

    if len(matched) == 1:
        return next(iter(matched))
    return "UNKNOWN"


def normalize_credit_note_amounts(extraction: dict[str, Any]) -> dict[str, Any]:
    """
    Ensure printed negative amounts on CREDIT_NOTE/RETURN documents are stored as
    positive magnitudes (sign convention handled uniformly in aggregations/exports).
    """
    out = dict(extraction)
    for key in ("subtotal", "tax", "total", "taxableValue", "cgst", "sgst", "igst", "cess"):
        dec = to_decimal(out.get(key))
        if dec is not None and dec < Decimal("0"):
            out[key] = abs(dec)
    return out


def refund_tolerance_for(original_total: Decimal) -> Decimal:
    """Tolerance for full-refund match: min(1.00, 1% of original_total) with floor 0.01."""
    pct = (abs(original_total) * Decimal("0.01")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return max(Decimal("0.01"), min(Decimal("1.00"), pct))


def find_refund_match_candidates(
    credit_doc: dict[str, Any],
    all_expenses: list[dict[str, Any]],
    *,
    max_candidates: int = 3,
    fuzzy_cutoff: float = 0.85,
) -> list[dict[str, Any]]:
    """
    Match an unlinked CREDIT_NOTE or RETURN against candidate INVOICE expenses for the same user:
    - Same/fuzzy-matched vendorKey
    - creditAmount <= originalTotal (not already REFUNDED)
    - originalDate <= creditDate <= originalDate + 90 days
    - Prefer originals with refundStatus == 'PENDING'
    """
    if not is_credit_document(credit_doc):
        return []

    credit_id = str(credit_doc.get("expenseId") or "")
    credit_vkey = str(credit_doc.get("vendorKey") or "").strip() or normalize_vendor_key(
        credit_doc.get("vendorName")
    )
    credit_amt = to_decimal(credit_doc.get("total"))
    if credit_amt is None:
        return []
    credit_amt = abs(credit_amt)

    credit_date_str = str(credit_doc.get("invoiceDate") or "").strip()[:10]
    try:
        credit_date = date.fromisoformat(credit_date_str) if credit_date_str else None
    except ValueError:
        credit_date = None

    credit_cur = str(credit_doc.get("currency") or "INR").strip().upper()

    scored: list[dict[str, Any]] = []
    for cand in all_expenses:
        cand_id = str(cand.get("expenseId") or "")
        if not cand_id or cand_id == credit_id:
            continue
        if str(cand.get("documentType") or "INVOICE").strip().upper() != "INVOICE":
            continue
        if str(cand.get("currency") or "INR").strip().upper() != credit_cur:
            continue

        orig_refund_status = str(cand.get("refundStatus") or "NONE").strip().upper()
        if orig_refund_status == "REFUNDED":
            continue

        orig_total = to_decimal(cand.get("total"))
        if orig_total is None or orig_total <= Decimal("0"):
            continue
        already_refunded = to_decimal(cand.get("refundedAmount")) or Decimal("0")
        remaining = orig_total - already_refunded
        if credit_amt > orig_total or remaining <= Decimal("0") or credit_amt > remaining:
            continue

        orig_vkey = str(cand.get("vendorKey") or "").strip() or normalize_vendor_key(
            cand.get("vendorName")
        )
        if not credit_vkey or not orig_vkey:
            continue

        if credit_vkey == orig_vkey:
            vendor_ratio = 1.0
        else:
            vendor_ratio = difflib.SequenceMatcher(None, credit_vkey, orig_vkey).ratio()
            if vendor_ratio < fuzzy_cutoff:
                continue

        orig_date_str = str(cand.get("invoiceDate") or "").strip()[:10]
        if not orig_date_str or not credit_date:
            continue
        try:
            orig_date = date.fromisoformat(orig_date_str)
        except ValueError:
            continue

        days_gap = (credit_date - orig_date).days
        if days_gap < 0 or days_gap > 90:
            continue

        score = 0
        reasons: list[str] = []
        v_display = str(cand.get("vendorName") or orig_vkey)
        if vendor_ratio == 1.0:
            score += 35
            reasons.append(f"Exact vendor match ({v_display})")
        else:
            score += int(round(30 * vendor_ratio))
            reasons.append(f"Similar vendor ({v_display})")

        if orig_refund_status == "PENDING":
            score += 30
            reasons.append("marked Pending refund")

        if credit_amt == orig_total or credit_amt == remaining:
            score += 20
            reasons.append("exact amount match")
        else:
            score += 10
            reasons.append(f"partial amount <= {fmt_money(orig_total)}")

        date_pts = max(0, int(round(15 * (1.0 - (days_gap / 90.0)))))
        score += date_pts
        reasons.append(f"{days_gap} day(s) after invoice")

        scored.append(
            {
                "expenseId": cand_id,
                "score": min(100, score),
                "reason": ", ".join(reasons),
                "vendorName": v_display,
                "invoiceDate": orig_date_str,
                "total": fmt_money(orig_total),
                "refundStatus": orig_refund_status,
            }
        )

    scored.sort(key=lambda r: (-int(r["score"]), r["invoiceDate"], r["expenseId"]))
    return scored[:max_candidates]
