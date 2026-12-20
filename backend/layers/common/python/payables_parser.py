"""Deterministic + schema-validated LLM parser for supplier credit (udhaar) and payments."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable

ALLOWED_PAYMENT_METHODS: frozenset[str] = frozenset(
    {"cash", "upi", "bank", "cheque", "other"}
)
ALLOWED_EXTRACTION_KEYS: frozenset[str] = frozenset(
    {"paid_amount", "paid_fraction", "method", "credit_days", "due_date", "note"}
)

_MAX_TEXT_LEN = 500
_MAX_NOTE_LEN = 200
_MAX_PAST_DAYS = 365

_HINDI_NUMBER_WORDS: dict[str, int] = {
    "ek": 1,
    "do": 2,
    "teen": 3,
    "chaar": 4,
    "char": 4,
    "paanch": 5,
    "panch": 5,
    "chhe": 6,
    "che": 6,
    "saat": 7,
    "aath": 8,
    "nau": 9,
    "das": 10,
    "gyarah": 11,
    "barah": 12,
    "terah": 13,
    "chaudah": 14,
    "pandrah": 15,
    "solah": 16,
    "satrah": 17,
    "atharah": 18,
    "unnis": 19,
    "bees": 20,
    "pachees": 25,
    "tees": 30,
    "chalis": 40,
    "pachas": 50,
    "saath": 60,
    "sattar": 70,
    "assi": 80,
    "nabbe": 90,
}

_WEEKDAYS: dict[str, int] = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

_INJECTION_RE = re.compile(
    r"(?:ignore\s+(?:all\s+|previous\s+)?instructions|system\s*:|assistant\s*:|<\|.*?\|>|drop\s+table|delete\s+all)",
    re.IGNORECASE,
)


class PayableParseError(ValueError):
    """Raised when payable text or extracted payload fails validation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class PayableComputation:
    payment_status: str  # PAID | PARTIAL | UNPAID
    amount_paid: Decimal
    balance_due: Decimal
    credit_days: int | None
    due_date: str | None
    method: str | None
    note: str | None


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def sanitize_note(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = _INJECTION_RE.sub("", str(raw))
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return None
    return cleaned[:_MAX_NOTE_LEN]


def _extract_method(text_lower: str) -> str | None:
    if any(tok in text_lower for tok in ("upi", "gpay", "phonepe", "paytm", "bhim")):
        return "upi"
    if "cash" in text_lower or "nakad" in text_lower or "rokar" in text_lower:
        return "cash"
    if any(tok in text_lower for tok in ("cheque", "check")):
        return "cheque"
    if any(tok in text_lower for tok in ("bank", "neft", "rtgs", "imps", "transfer", "card")):
        return "bank"
    return None


def _parse_numeric_amount_tokens(text_lower: str) -> Decimal | None:
    # Negative amount check first (ignore ISO date hyphens like 2026-12-30 and negative credit days)
    neg_match = re.search(
        r"(?:^|\s)-\s*(?:₹|rs\.?|inr)?\s*\d+(?:\.\d+)?\b(?!\s*(?:days?|din|d)\b)",
        text_lower,
    )
    if neg_match:
        raise PayableParseError("NEGATIVE_AMOUNT", "Amount cannot be negative. Please rephrase.")

    # Explicit "10k" / "1.5k"
    m_k = re.search(r"(?:₹|rs\.?|inr)?\s*(\d+(?:\.\d+)?)\s*k\b", text_lower)
    if m_k:
        return _q2(Decimal(m_k.group(1)) * Decimal("1000"))

    # Explicit "1.5 lakh" / "2 lac"
    m_lakh = re.search(r"(?:₹|rs\.?|inr)?\s*(\d+(?:\.\d+)?)\s*(?:lakh|lac|lakhs)\b", text_lower)
    if m_lakh:
        return _q2(Decimal(m_lakh.group(1)) * Decimal("100000"))

    # Hindi word + hazaar / lakh (e.g. "das hazaar", "do lakh", "paanch sau")
    for word, val in _HINDI_NUMBER_WORDS.items():
        if re.search(rf"\b{word}\s+(?:hazaar|hazar)\b", text_lower):
            return _q2(Decimal(val) * Decimal("1000"))
        if re.search(rf"\b{word}\s+(?:lakh|lac)\b", text_lower):
            return _q2(Decimal(val) * Decimal("100000"))
        if re.search(rf"\b{word}\s+sau\b", text_lower):
            return _q2(Decimal(val) * Decimal("100"))

    if re.search(r"\b(?:hazaar|hazar)\b", text_lower):
        m_num_haz = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:hazaar|hazar)\b", text_lower)
        if m_num_haz:
            return _q2(Decimal(m_num_haz.group(1)) * Decimal("1000"))

    # Currency-prefixed or paid-associated plain numbers (with Indian/standard commas)
    m_cur = re.search(
        r"(?:₹|rs\.?|inr)\s*(\d[\d,]*(?:\.\d{1,2})?)",
        text_lower,
    )
    if m_cur:
        return _q2(Decimal(m_cur.group(1).replace(",", "")))

    m_paid_num = re.search(
        r"\b(?:paid|pay|diya|diye|jama)\s+(\d[\d,]*(?:\.\d{1,2})?)\b",
        text_lower,
    )
    if m_paid_num:
        return _q2(Decimal(m_paid_num.group(1).replace(",", "")))

    m_num_paid = re.search(
        r"\b(\d[\d,]*(?:\.\d{1,2})?)\s+(?:paid|cash|upi|neft|rtgs|imps|bank|cheque|diya|jama)\b",
        text_lower,
    )
    if m_num_paid:
        return _q2(Decimal(m_num_paid.group(1).replace(",", "")))

    return None


def _extract_credit_days_and_due_date(
    text_lower: str,
    today_ist: date,
) -> tuple[int | None, str | None]:
    # Negative days check
    if re.search(r"(?:^|\s)-\s*\d+\s*(?:days?|din|d)\b", text_lower):
        raise PayableParseError("INVALID_CREDIT_DAYS", "Credit days cannot be negative. Please rephrase.")

    # Explicit ISO date yyyy-mm-dd
    m_iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text_lower)
    if m_iso:
        parsed_d = date.fromisoformat(m_iso.group(1))
        return None, parsed_d.isoformat()

    # Explicit dd/mm/yyyy or dd-mm-yyyy
    m_dmy = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", text_lower)
    if m_dmy:
        dd, mm, yyyy = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        parsed_d = date(yyyy, mm, dd)
        return None, parsed_d.isoformat()

    # Numeric days: "15 days", "30 din", "net 15", "rest 7d"
    m_days = re.search(r"\b(?:net\s+)?(\d{1,3})\s*(?:days?|din|d)\b", text_lower)
    if m_days:
        days = int(m_days.group(1))
        return days, (today_ist + timedelta(days=days)).isoformat()

    m_net = re.search(r"\bnet\s*(\d{1,3})\b", text_lower)
    if m_net:
        days = int(m_net.group(1))
        return days, (today_ist + timedelta(days=days)).isoformat()

    # Hindi word days: "pandrah din", "tees din", "saat din"
    for word, val in _HINDI_NUMBER_WORDS.items():
        if re.search(rf"\b{word}\s*(?:din|days?)\b", text_lower):
            return val, (today_ist + timedelta(days=val)).isoformat()

    # Relative keywords
    if "next month" in text_lower or "agle mahine" in text_lower:
        return 30, (today_ist + timedelta(days=30)).isoformat()
    if "next week" in text_lower or "agle hafte" in text_lower:
        return 7, (today_ist + timedelta(days=7)).isoformat()
    if "parso" in text_lower:
        return 2, (today_ist + timedelta(days=2)).isoformat()
    if "tomorrow" in text_lower or re.search(r"\bkal\b", text_lower):
        return 1, (today_ist + timedelta(days=1)).isoformat()

    # Weekday: "due Friday", "on Monday"
    for wd_name, wd_idx in _WEEKDAYS.items():
        if re.search(rf"\b(?:due\s+|on\s+)?{wd_name}\b", text_lower):
            delta = (wd_idx - today_ist.weekday()) % 7
            if delta == 0:
                delta = 7
            return delta, (today_ist + timedelta(days=delta)).isoformat()

    return None, None


def deterministic_extract_payable(text: str, today_ist: date) -> dict[str, Any]:
    """Deterministically extract structured payable fields from English/Hinglish/Hindi text."""
    if not isinstance(text, str) or not text.strip():
        raise PayableParseError("EMPTY_INPUT", "Please enter payment or credit details.")
    if len(text) > _MAX_TEXT_LEN:
        raise PayableParseError("INPUT_TOO_LONG", f"Input must be at most {_MAX_TEXT_LEN} characters.")

    cleaned_text = _INJECTION_RE.sub("", text).strip()
    if not cleaned_text:
        raise PayableParseError("PLEASE_REPHRASE", "Could not understand payment terms. Please rephrase.")

    text_lower = cleaned_text.lower()
    out: dict[str, Any] = {}

    method = _extract_method(text_lower)
    if method:
        out["method"] = method

    paid_amount = _parse_numeric_amount_tokens(text_lower)
    if paid_amount is not None:
        out["paid_amount"] = str(paid_amount)
    elif any(tok in text_lower for tok in ("half paid", "paid half", "50%", "aadha", "adha")):
        out["paid_fraction"] = "0.5"
    elif any(tok in text_lower for tok in ("paid in full", "full paid", "fully paid", "pura paid", "100%")):
        out["paid_fraction"] = "1"
    elif any(tok in text_lower for tok in ("unpaid", "udhaar", "udhar", "on credit", "credit")):
        out["paid_amount"] = "0.00"

    credit_days, due_date = _extract_credit_days_and_due_date(text_lower, today_ist)
    if credit_days is not None:
        out["credit_days"] = credit_days
    if due_date is not None:
        out["due_date"] = due_date

    # If user only typed a bare method like "paid cash" without an amount, treat as paid in full
    if (
        "paid_amount" not in out
        and "paid_fraction" not in out
        and method is not None
        and any(tok in text_lower for tok in ("paid", "pay", "diya", "jama"))
        and credit_days is None
        and due_date is None
    ):
        out["paid_fraction"] = "1"

    if not any(k in out for k in ("paid_amount", "paid_fraction", "credit_days", "due_date")):
        raise PayableParseError(
            "PLEASE_REPHRASE",
            "Could not understand payment terms. Please rephrase (e.g. 'Paid 10k, rest 15 days').",
        )

    return out


def validate_extracted_schema(raw: dict[str, Any]) -> dict[str, Any]:
    """Strictly validate extracted dict against allowed keys and types (no extra fields)."""
    if not isinstance(raw, dict):
        raise PayableParseError("PLEASE_REPHRASE", "Invalid extracted structure. Please rephrase.")

    extra_keys = set(raw.keys()) - ALLOWED_EXTRACTION_KEYS
    if extra_keys:
        raise PayableParseError(
            "INVALID_SCHEMA",
            f"Unexpected fields in extracted output: {', '.join(sorted(extra_keys))}. Please rephrase.",
        )

    cleaned: dict[str, Any] = {}

    if raw.get("paid_amount") is not None:
        try:
            amt = _q2(Decimal(str(raw["paid_amount"])))
        except (InvalidOperation, ValueError):
            raise PayableParseError("PLEASE_REPHRASE", "Invalid paid amount. Please rephrase.")
        if amt < Decimal("0"):
            raise PayableParseError("NEGATIVE_AMOUNT", "Paid amount cannot be negative.")
        cleaned["paid_amount"] = amt

    if raw.get("paid_fraction") is not None:
        try:
            frac = Decimal(str(raw["paid_fraction"]))
        except (InvalidOperation, ValueError):
            raise PayableParseError("PLEASE_REPHRASE", "Invalid paid fraction. Please rephrase.")
        if frac <= Decimal("0") or frac > Decimal("1"):
            raise PayableParseError("INVALID_FRACTION", "Paid fraction must be between 0 and 1.")
        cleaned["paid_fraction"] = frac

    if raw.get("method") is not None:
        m = str(raw["method"]).strip().lower()
        if m not in ALLOWED_PAYMENT_METHODS:
            raise PayableParseError("INVALID_METHOD", f"Unsupported payment method '{m}'.")
        cleaned["method"] = m

    if raw.get("credit_days") is not None:
        if isinstance(raw["credit_days"], bool):
            raise PayableParseError("INVALID_CREDIT_DAYS", "Credit days must be an integer.")
        try:
            days = int(raw["credit_days"])
        except (TypeError, ValueError):
            raise PayableParseError("INVALID_CREDIT_DAYS", "Credit days must be an integer.")
        if days < 0 or days > 3650:
            raise PayableParseError("INVALID_CREDIT_DAYS", "Credit days must be between 0 and 3650.")
        cleaned["credit_days"] = days

    if raw.get("due_date") is not None:
        try:
            parsed_d = date.fromisoformat(str(raw["due_date"]).strip())
        except ValueError:
            raise PayableParseError("INVALID_DUE_DATE", "Due date must be YYYY-MM-DD.")
        cleaned["due_date"] = parsed_d.isoformat()

    if raw.get("note") is not None:
        note = sanitize_note(str(raw["note"]))
        if note:
            cleaned["note"] = note

    if not any(k in cleaned for k in ("paid_amount", "paid_fraction", "credit_days", "due_date")):
        raise PayableParseError("PLEASE_REPHRASE", "No payment or credit terms found. Please rephrase.")

    return cleaned


def compute_payable_from_extraction(
    validated: dict[str, Any],
    bill_total: Decimal,
    today_ist: date,
) -> PayableComputation:
    """Compute exact Decimal balances and due date in code from validated extraction."""
    total = _q2(Decimal(str(bill_total)))
    if total < Decimal("0"):
        raise PayableParseError("INVALID_BILL_TOTAL", "Bill total cannot be negative.")

    if "paid_amount" in validated:
        amount_paid = _q2(validated["paid_amount"])
    elif "paid_fraction" in validated:
        amount_paid = _q2(total * validated["paid_fraction"])
    else:
        amount_paid = Decimal("0.00")

    if amount_paid > total:
        raise PayableParseError(
            "OVERPAYMENT",
            f"Paid amount ({amount_paid}) exceeds bill total ({total}). Please rephrase.",
        )

    balance_due = _q2(total - amount_paid)
    if balance_due == Decimal("0.00"):
        payment_status = "PAID"
    elif amount_paid > Decimal("0.00"):
        payment_status = "PARTIAL"
    else:
        payment_status = "UNPAID"

    credit_days: int | None = validated.get("credit_days")
    due_date_str: str | None = validated.get("due_date")

    if due_date_str is not None:
        d_obj = date.fromisoformat(due_date_str)
        if (today_ist - d_obj).days > _MAX_PAST_DAYS:
            raise PayableParseError(
                "DUE_DATE_TOO_OLD",
                "Due date cannot be more than 365 days in the past. Please rephrase.",
            )
        if credit_days is None:
            credit_days = (d_obj - today_ist).days
    elif credit_days is not None and payment_status != "PAID":
        due_date_str = (today_ist + timedelta(days=credit_days)).isoformat()

    if payment_status == "PAID":
        due_date_str = None

    return PayableComputation(
        payment_status=payment_status,
        amount_paid=amount_paid,
        balance_due=balance_due,
        credit_days=credit_days,
        due_date=due_date_str,
        method=validated.get("method"),
        note=validated.get("note"),
    )


def parse_payable_text(
    text: str,
    *,
    bill_total: Decimal,
    today_ist: date,
    llm_extract_fn: Callable[[str], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], PayableComputation]:
    """
    Parse payable text (deterministic first, optional LLM fallback) and compute exact balances.
    """
    try:
        raw = deterministic_extract_payable(text, today_ist)
    except PayableParseError as det_err:
        if llm_extract_fn is None or det_err.code in ("EMPTY_INPUT", "INPUT_TOO_LONG", "NEGATIVE_AMOUNT"):
            raise
        raw = llm_extract_fn(text)

    validated = validate_extracted_schema(raw)
    computed = compute_payable_from_extraction(validated, bill_total, today_ist)
    return validated, computed
