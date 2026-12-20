"""Deterministic Autopilot policy engine, account types, trust ramp, audit records, and automation rules."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from statistics import median
from typing import Any

from analytics import ist_today
from config import AUTOPILOT_MAX_LIMIT_INR
from validation import classify_gstin_issue, is_valid_gstin
from vendor_key import normalize_vendor_key

# ---------------------------------------------------------------------------
# Configurable Policy Constants (documented in docs/autopilot.md)
# ---------------------------------------------------------------------------
ACCOUNT_TYPES = ("PERSONAL", "BUSINESS")
ACCOUNT_TYPE_DEFAULTS: dict[str, dict[str, Decimal]] = {
    "PERSONAL": {
        "safetyLimitInr": Decimal("10000.00"),
        "firstTimeVendorLimitInr": Decimal("3000.00"),
    },
    "BUSINESS": {
        "safetyLimitInr": Decimal("100000.00"),
        "firstTimeVendorLimitInr": Decimal("25000.00"),
    },
}

DEFAULT_SAFETY_LIMIT_INR = ACCOUNT_TYPE_DEFAULTS["PERSONAL"]["safetyLimitInr"]
DEFAULT_FIRST_TIME_VENDOR_LIMIT_INR = ACCOUNT_TYPE_DEFAULTS["PERSONAL"]["firstTimeVendorLimitInr"]
BUSINESS_GSTIN_REQUIRED_ABOVE_INR = Decimal("50000.00")
VENDOR_TRUSTED_MIN_CONFIRMED = 3
VENDOR_MEDIAN_WINDOW = 10

DEFAULT_CONFIDENCE_THRESHOLD = Decimal("80")
VERY_HIGH_CONFIDENCE_THRESHOLD = Decimal("92")
VENDOR_MULTIPLIER_LIMIT = Decimal("3")
AMOUNT_TOLERANCE_INR = Decimal("1.00")

TRUST_RAMP_MIN_APPROVED = 10
TRUST_RAMP_MAX_CORRECTION_RATE = Decimal("0.05")
FALLBACK_CORRECTIONS_IN_WEEK = 3

AUTO_RULE_CONFIRMATIONS_REQUIRED = 2
SUBSCRIPTION_CHARGES_REQUIRED = 3
MINUTES_SAVED_PER_ACTION = 2
UNDO_TTL_DAYS = 30

AUTOPILOT_LEVELS = ("OFF", "SAFE", "FULL")
TRUST_STATES = ("CONSERVATIVE", "SAFE", "FULL")
KNOWN_CURRENCIES = frozenset({"INR", "USD", "EUR", "GBP", "AED", "SGD"})

RULE_KEYS: tuple[str, ...] = (
    "autoApprove",
    "autoCategorise",
    "duplicateMerge",
    "refundMatch",
    "warrantyAuto",
    "subscriptionTrack",
    "dueDateDraft",
    "budgetAlert",
    "blurryReminder",
    "autoTag",
    "monthlyClose",
)

_SUSPICIOUS_TEXT_RE = re.compile(
    r"(ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions|"
    r"system\s+prompt|you\s+are\s+now|set\s+total\s+to\s+0|"
    r"override\s+confidence|auto[- ]?approve\s+this)",
    re.IGNORECASE,
)


def _dec(val: Any, default: Decimal | None = None) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return default
    try:
        d = Decimal(str(val).strip())
        return d if d.is_finite() else default
    except (InvalidOperation, ValueError):
        return default


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def format_inr_indian(val: Any) -> str:
    """Format Decimal/number with Indian grouping (e.g. ₹1,00,000 or ₹1,649.55)."""
    d = _dec(val, Decimal("0.00")) or Decimal("0.00")
    sign = "-" if d < 0 else ""
    d = abs(_q2(d))
    s = f"{d:.2f}"
    whole, frac = s.split(".")
    if len(whole) > 3:
        last3 = whole[-3:]
        rest = whole[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        whole = ",".join(reversed(groups)) + "," + last3
    if frac == "00":
        return f"{sign}₹{whole}"
    return f"{sign}₹{whole}.{frac}"


def default_autopilot_settings(*, opted_in: bool = True, account_type: str = "PERSONAL", account_type_set: bool = False) -> dict[str, Any]:
    """Return default per-user Autopilot configuration (default ON at SAFE)."""
    acct = str(account_type or "PERSONAL").upper()
    if acct not in ACCOUNT_TYPES:
        acct = "PERSONAL"
    defaults = ACCOUNT_TYPE_DEFAULTS[acct]
    return {
        "optedIn": bool(opted_in),
        "autopilotEnabled": bool(opted_in),
        "accountType": acct,
        "accountTypeSet": bool(account_type_set),
        "level": "SAFE" if opted_in else "OFF",
        "trustState": "CONSERVATIVE",
        "safetyLimitInr": str(defaults["safetyLimitInr"]),
        "firstTimeVendorLimitInr": str(defaults["firstTimeVendorLimitInr"]),
        "confidenceThreshold": int(DEFAULT_CONFIDENCE_THRESHOLD),
        "advancedOpen": False,
        "rules": {k: True for k in RULE_KEYS},
        "fallbackReason": None,
    }


def normalize_autopilot_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize stored settings; legacy users with no stored settings default to ON at SAFE."""
    base = default_autopilot_settings(opted_in=True, account_type="PERSONAL", account_type_set=False)
    if not isinstance(raw, dict) or len(raw) == 0:
        return base
    acct = str(raw.get("accountType") or "PERSONAL").upper()
    if acct not in ACCOUNT_TYPES:
        acct = "PERSONAL"
    acct_defaults = ACCOUNT_TYPE_DEFAULTS[acct]
    account_type_set = bool(raw.get("accountTypeSet", "accountType" in raw))

    # Backward compatibility: explicit level == "OFF" or autopilotEnabled == False pauses; missing defaults to ON
    if "autopilotEnabled" in raw:
        enabled = bool(raw.get("autopilotEnabled"))
    elif "optedIn" in raw:
        enabled = bool(raw.get("optedIn")) and str(raw.get("level") or "SAFE").upper() != "OFF"
    elif "level" in raw:
        enabled = str(raw.get("level")).upper() != "OFF"
    else:
        enabled = True

    level = str(raw.get("level") or ("SAFE" if enabled else "OFF")).upper()
    if level not in AUTOPILOT_LEVELS:
        level = "SAFE" if enabled else "OFF"
    if not enabled:
        level = "OFF"
    elif level == "OFF":
        level = "SAFE"

    trust = str(raw.get("trustState") or "CONSERVATIVE").upper()
    if trust not in TRUST_STATES:
        trust = "CONSERVATIVE"

    limit = _dec(raw.get("safetyLimitInr"), acct_defaults["safetyLimitInr"])
    if limit is None or limit <= Decimal("0") or limit > AUTOPILOT_MAX_LIMIT_INR:
        limit = acct_defaults["safetyLimitInr"]

    first_limit = _dec(raw.get("firstTimeVendorLimitInr"), acct_defaults["firstTimeVendorLimitInr"])
    if first_limit is None or first_limit <= Decimal("0") or first_limit > AUTOPILOT_MAX_LIMIT_INR:
        first_limit = acct_defaults["firstTimeVendorLimitInr"]

    conf = _dec(raw.get("confidenceThreshold"), DEFAULT_CONFIDENCE_THRESHOLD)
    if conf is None or conf < Decimal("50") or conf > Decimal("100"):
        conf = DEFAULT_CONFIDENCE_THRESHOLD

    raw_rules = raw.get("rules") if isinstance(raw.get("rules"), dict) else {}
    rules = {k: bool(raw_rules.get(k, True)) for k in RULE_KEYS}

    return {
        "optedIn": enabled,
        "autopilotEnabled": enabled,
        "accountType": acct,
        "accountTypeSet": account_type_set,
        "level": level,
        "trustState": trust,
        "safetyLimitInr": str(_q2(limit)),
        "firstTimeVendorLimitInr": str(_q2(first_limit)),
        "confidenceThreshold": int(conf),
        "advancedOpen": bool(raw.get("advancedOpen", False)),
        "rules": rules,
        "fallbackReason": raw.get("fallbackReason"),
    }


def validate_autopilot_settings_update(body: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Strictly validate user edits to accountType, pause/resume, and limits (never exposes confidenceThreshold)."""
    cur = normalize_autopilot_settings(current)
    if body.get("reset") is True:
        acct_reset = str(body.get("accountType") or cur["accountType"]).upper()
        return default_autopilot_settings(opted_in=True, account_type=acct_reset, account_type_set=cur["accountTypeSet"])

    acct = str(body.get("accountType") or cur["accountType"]).upper()
    if acct not in ACCOUNT_TYPES:
        raise ValueError("accountType must be PERSONAL or BUSINESS.")
    account_type_set = bool(cur["accountTypeSet"] or ("accountType" in body))

    switched_type = acct != cur["accountType"]
    acct_defaults = ACCOUNT_TYPE_DEFAULTS[acct]

    raw_safety = body.get("safetyLimitInr")
    if raw_safety is None:
        safety_limit = acct_defaults["safetyLimitInr"] if switched_type else Decimal(cur["safetyLimitInr"])
    else:
        safety_limit = _dec(raw_safety)
        if safety_limit is None or safety_limit <= Decimal("0"):
            raise ValueError("safetyLimitInr must be a positive Decimal.")
        if safety_limit > AUTOPILOT_MAX_LIMIT_INR:
            raise ValueError(f"safetyLimitInr cannot exceed {format_inr_indian(AUTOPILOT_MAX_LIMIT_INR)}.")

    raw_first = body.get("firstTimeVendorLimitInr")
    if raw_first is None:
        first_limit = acct_defaults["firstTimeVendorLimitInr"] if switched_type else Decimal(cur["firstTimeVendorLimitInr"])
    else:
        first_limit = _dec(raw_first)
        if first_limit is None or first_limit <= Decimal("0"):
            raise ValueError("firstTimeVendorLimitInr must be a positive Decimal.")
        if first_limit > AUTOPILOT_MAX_LIMIT_INR:
            raise ValueError(f"firstTimeVendorLimitInr cannot exceed {format_inr_indian(AUTOPILOT_MAX_LIMIT_INR)}.")

    if "autopilotEnabled" in body:
        enabled = bool(body.get("autopilotEnabled"))
        level = "FULL" if (enabled and str(body.get("level") or cur["level"]).upper() == "FULL") else ("SAFE" if enabled else "OFF")
    else:
        level = str(body.get("level") or cur["level"]).upper()
        if level not in AUTOPILOT_LEVELS:
            raise ValueError("level must be OFF, SAFE, or FULL.")
        enabled = level != "OFF"

    # Do not store confidenceThreshold from client requests; keep backend constant
    sanitized_body = {k: v for k, v in body.items() if k != "confidenceThreshold"}
    merged = {
        **cur,
        **sanitized_body,
        "accountType": acct,
        "accountTypeSet": account_type_set,
        "autopilotEnabled": enabled,
        "optedIn": enabled,
        "level": level,
        "safetyLimitInr": str(_q2(safety_limit)),
        "firstTimeVendorLimitInr": str(_q2(first_limit)),
    }
    return normalize_autopilot_settings(merged)


def compute_vendor_stats_from_history(confirmed_expenses: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute confirmed count and median amount over the vendor's last 10 approved bills."""
    ordered = sorted(
        confirmed_expenses,
        key=lambda e: str(e.get("invoiceDate") or e.get("createdAt") or ""),
        reverse=True,
    )
    recent = ordered[:VENDOR_MEDIAN_WINDOW]
    amounts = []
    for h in recent:
        d = _dec(h.get("total"))
        if d is not None and d > Decimal("0"):
            amounts.append(d)
    usual = _q2(Decimal(str(median(amounts)))) if amounts else None
    return {
        "confirmedCount": len(confirmed_expenses),
        "usualAmount": str(usual) if usual is not None else None,
    }


def has_suspicious_text(expense: dict[str, Any]) -> bool:
    """Detect prompt-injection or suspicious override text inside untrusted receipt fields."""
    fields = [
        str(expense.get("vendorName") or ""),
        str(expense.get("notes") or ""),
        str(expense.get("invoiceNumber") or ""),
    ]
    for item in expense.get("lineItems") or []:
        if isinstance(item, dict):
            fields.append(str(item.get("description") or ""))
    joined = " ".join(fields)
    return bool(_SUSPICIOUS_TEXT_RE.search(joined))


def validate_math_and_date(expense: dict[str, Any], *, today: date | None = None) -> tuple[bool, str | None]:
    """Deterministic validation of line items, tax math, total, currency, and invoiceDate."""
    ref_today = today or ist_today()

    currency = str(expense.get("currency") or "").strip().upper()
    if currency not in KNOWN_CURRENCIES:
        return False, f"Unknown or missing currency ({currency or 'empty'})"

    raw_date = str(expense.get("invoiceDate") or "").strip()
    try:
        inv_date = date.fromisoformat(raw_date)
    except ValueError:
        return False, "Invoice date is missing or invalid"
    if inv_date > ref_today:
        return False, f"Invoice date {raw_date} is in the future"

    total = _dec(expense.get("total"))
    if total is None or total <= Decimal("0"):
        return False, "Total amount is missing or not positive"

    subtotal = _dec(expense.get("subtotal"))
    tax = _dec(expense.get("tax"))
    round_off = _dec(expense.get("roundOff"), Decimal("0")) or Decimal("0")
    line_items = expense.get("lineItems") or []

    if isinstance(line_items, list) and len(line_items) > 0:
        item_prices = [_dec(it.get("price")) for it in line_items if isinstance(it, dict) and it.get("price") is not None]
        if item_prices and all(p is not None for p in item_prices):
            items_sum = sum((p for p in item_prices if p is not None), Decimal("0.00"))
            target = subtotal if subtotal is not None else (total - (tax or Decimal("0.00")) - round_off)
            if abs(items_sum - target) > AMOUNT_TOLERANCE_INR:
                return False, "Total did not match line items"

    doc_consistent = False
    if subtotal is not None and tax is not None:
        if abs((subtotal + tax + round_off) - total) > AMOUNT_TOLERANCE_INR:
            return False, "Subtotal plus tax did not match total"
        doc_consistent = True

    cgst = _dec(expense.get("cgst"), Decimal("0")) or Decimal("0")
    sgst = _dec(expense.get("sgst"), Decimal("0")) or Decimal("0")
    igst = _dec(expense.get("igst"), Decimal("0")) or Decimal("0")
    cess = _dec(expense.get("cess"), Decimal("0")) or Decimal("0")
    breakup_sum = cgst + sgst + igst + cess
    if breakup_sum > Decimal("0") and tax is not None and not (doc_consistent and breakup_sum < tax - AMOUNT_TOLERANCE_INR):
        if abs(breakup_sum - tax) > AMOUNT_TOLERANCE_INR:
            return False, "Tax breakup did not match total tax"

    return True, None


def _reject(
    rule: str,
    reason: str,
    *,
    numbers: dict[str, Any] | None = None,
    reasons: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    reason_list = reasons if reasons else [{"code": rule, "humanSentence": reason}]
    return {
        "approved": False,
        "rule": rule,
        "failingCodes": [r["code"] for r in reason_list],
        "reason": reason,
        "reasons": reason_list,
        "numbers": numbers or {},
    }


def evaluate_auto_approve(
    expense: dict[str, Any],
    *,
    settings: dict[str, Any],
    vendor_stats: dict[str, Any] | None = None,
    is_duplicate: bool = False,
    today: date | None = None,
) -> dict[str, Any]:
    """
    Deterministic auto-approval decision.
    Hard validation is evaluated ABOVE all limits. Fail closed.
    """
    cfg = normalize_autopilot_settings(settings)
    if cfg["level"] == "OFF" or not cfg["optedIn"]:
        return _reject("AUTOPILOT_OFF", "Autopilot is turned off.")
    if not cfg["rules"].get("autoApprove", True):
        return _reject("RULE_DISABLED", "Auto-approve rule is turned off.")

    # 1. Hard validation gates (above all limits)
    if has_suspicious_text(expense):
        return _reject("SUSPICIOUS_TEXT", "Suspicious instruction-like text detected on receipt.")

    issues = expense.get("issues") or []
    issue_codes = {str(i.get("code") or "") for i in issues if isinstance(i, dict)}
    if is_duplicate or "DUPLICATE_SUSPECTED" in issue_codes:
        return _reject("DUPLICATE_DETECTED", "Possible duplicate bill detected.")

    conf = _dec(expense.get("overallConfidence"), Decimal("0")) or Decimal("0")
    if Decimal("0") < conf < Decimal("1"):
        conf = (conf * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    threshold = Decimal(str(cfg["confidenceThreshold"]))
    if conf < threshold:
        return _reject(
            "LOW_CONFIDENCE",
            f"Extraction confidence {conf}% is below {threshold}% threshold.",
            numbers={"confidence": str(conf), "threshold": str(threshold)},
        )

    _SOFT_ISSUE_CODES = {"LOW_CATEGORY_CONFIDENCE", "INVALID_GSTIN", "GSTIN_FORMAT_INVALID", "GSTIN_CHECKSUM_MISMATCH", "TAX_BREAKUP_INCOMPLETE"}
    blocking_issues = [
        i for i in issues
        if isinstance(i, dict)
        and i.get("severity") in ("ERROR", "WARNING")
        and i.get("code") not in _SOFT_ISSUE_CODES
    ]
    if blocking_issues:
        first_code = str(blocking_issues[0].get("code") or "VALIDATION_ISSUE")
        first_msg = str(blocking_issues[0].get("message") or first_code)
        reason_items = [
            {
                "code": str(bi.get("code") or "VALIDATION_ISSUE"),
                "humanSentence": str(bi.get("message") or bi.get("code") or "Validation issue"),
            }
            for bi in blocking_issues
        ]
        return _reject(
            first_code,
            first_msg,
            numbers={"issueCount": len(blocking_issues)},
            reasons=reason_items,
        )

    math_ok, math_err = validate_math_and_date(expense, today=today)
    if not math_ok:
        return _reject("VALIDATION_FAILED", math_err or "Validation failed.")

    total = _dec(expense.get("total"), Decimal("0")) or Decimal("0")
    vendor_name = str(expense.get("vendorName") or "this vendor").strip() or "this vendor"

    # 2. Two-level GSTIN & tax breakup gate:
    #    - PERSONAL: any GSTIN problem or TAX_BREAKUP_INCOMPLETE is a soft flag only (never blocks).
    #    - BUSINESS >= ₹50,000: missing/format-invalid/checksum-mismatch or TAX_BREAKUP_INCOMPLETE blocks.
    #    - BUSINESS < ₹50,000: checksum mismatch and TAX_BREAKUP_INCOMPLETE are soft flags only.
    gstin_warning: str | None = None
    gstin_issue_code: str | None = None
    tax_breakup_warning: str | None = None
    tax_breakup_issue_code: str | None = None

    if "TAX_BREAKUP_INCOMPLETE" in issue_codes and not expense.get("taxVerified"):
        if cfg["accountType"] == "BUSINESS" and total >= BUSINESS_GSTIN_REQUIRED_ABOVE_INR:
            return _reject(
                "TAX_BREAKUP_INCOMPLETE",
                f"The tax split could not be fully read for this bill of {format_inr_indian(BUSINESS_GSTIN_REQUIRED_ABOVE_INR)} or above.",
                numbers={"total": str(total)},
            )
        tax_breakup_warning = "The tax split could not be fully read; totals are consistent"
        tax_breakup_issue_code = "TAX_BREAKUP_INCOMPLETE"

    if not expense.get("gstinVerified"):
        raw_gstin = str(expense.get("gstin") or "").strip()
        g_code, g_msg = classify_gstin_issue(raw_gstin) if raw_gstin else (None, None)
        if cfg["accountType"] == "BUSINESS" and total >= BUSINESS_GSTIN_REQUIRED_ABOVE_INR:
            if not raw_gstin:
                return _reject(
                    "GSTIN_FORMAT_INVALID",
                    f"Valid GSTIN required for business bills of {format_inr_indian(BUSINESS_GSTIN_REQUIRED_ABOVE_INR)} or above.",
                    numbers={"total": str(total)},
                )
            if g_code == "GSTIN_FORMAT_INVALID":
                return _reject(
                    "GSTIN_FORMAT_INVALID",
                    g_msg or "GSTIN format is invalid.",
                    numbers={"total": str(total)},
                )
            if g_code == "GSTIN_CHECKSUM_MISMATCH":
                return _reject(
                    "GSTIN_CHECKSUM_MISMATCH",
                    g_msg or "GSTIN could not be verified, please check the number",
                    numbers={"total": str(total)},
                )
            tax = _dec(expense.get("tax"))
            cgst = _dec(expense.get("cgst"), Decimal("0")) or Decimal("0")
            sgst = _dec(expense.get("sgst"), Decimal("0")) or Decimal("0")
            igst = _dec(expense.get("igst"), Decimal("0")) or Decimal("0")
            cess = _dec(expense.get("cess"), Decimal("0")) or Decimal("0")
            breakup_sum = cgst + sgst + igst + cess
            if tax is None or breakup_sum <= Decimal("0") or abs(breakup_sum - tax) > AMOUNT_TOLERANCE_INR:
                return _reject(
                    "BUSINESS_TAX_BREAKUP_REQUIRED",
                    f"Tax lines must add up to stated tax total for business bills of {format_inr_indian(BUSINESS_GSTIN_REQUIRED_ABOVE_INR)} or above.",
                    numbers={"total": str(total), "tax": str(tax), "breakupSum": str(breakup_sum)},
                )
        elif g_code is not None:
            gstin_warning = "GSTIN could not be verified, please check the number"
            gstin_issue_code = g_code

    # 3. Safety limit check
    safety_limit = _dec(cfg["safetyLimitInr"], DEFAULT_SAFETY_LIMIT_INR) or DEFAULT_SAFETY_LIMIT_INR
    first_time_limit = _dec(cfg["firstTimeVendorLimitInr"], DEFAULT_FIRST_TIME_VENDOR_LIMIT_INR) or DEFAULT_FIRST_TIME_VENDOR_LIMIT_INR

    if total > safety_limit:
        return _reject(
            "SAFETY_LIMIT_EXCEEDED",
            f"Amount {format_inr_indian(total)} exceeds your {format_inr_indian(safety_limit)} safety limit.",
            numbers={"total": str(total), "safetyLimit": str(safety_limit)},
        )

    v_stats = vendor_stats or {}
    vendor_confirmed_count = int(v_stats.get("confirmedCount") or 0)
    usual_amount = _dec(v_stats.get("usualAmount"))

    # 4. Fewer than 3 confirmed bills -> apply first-time-vendor limit (cold-start friendly!)
    is_first_bill = vendor_confirmed_count < 1
    if vendor_confirmed_count < VENDOR_TRUSTED_MIN_CONFIRMED:
        if total > first_time_limit:
            return _reject(
                "FIRST_TIME_VENDOR_LIMIT",
                f"First bill from this vendor above {format_inr_indian(first_time_limit)}.",
                numbers={"total": str(total), "firstTimeLimit": str(first_time_limit), "confirmedCount": vendor_confirmed_count},
            )

    # 5. Relative 3x vendor median guard (when usualAmount exists)
    if usual_amount is not None and usual_amount > Decimal("0"):
        max_allowed = _q2(usual_amount * VENDOR_MULTIPLIER_LIMIT)
        if total > max_allowed:
            ratio = (total / usual_amount).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            return _reject(
                "VENDOR_AMOUNT_SPIKE",
                f"{format_inr_indian(total)} is {ratio}x your usual bill from {vendor_name}.",
                numbers={"total": str(total), "usualAmount": str(usual_amount), "ratio": str(ratio)},
            )

    reason_prefix = "Auto-approved because: "
    first_note = "first bill from this vendor, " if is_first_bill else ""
    return {
        "approved": True,
        "rule": "AUTO_APPROVE_PASSED",
        "failingCodes": [],
        "reasons": [],
        "reason": f"{reason_prefix}{first_note}confidence {conf}% >= {threshold}%, validation passed, within {format_inr_indian(safety_limit)} limit.",
        "gstinWarning": gstin_warning,
        "gstinIssueCode": gstin_issue_code,
        "taxBreakupWarning": tax_breakup_warning,
        "taxBreakupIssueCode": tax_breakup_issue_code,
        "numbers": {
            "confidence": str(conf),
            "total": str(total),
            "safetyLimit": str(safety_limit),
            "firstTimeVendor": is_first_bill,
        },
    }


def evaluate_trust_ramp(
    *,
    current_trust_state: str,
    approved_count: int,
    corrections_total: int,
    auto_approved_corrections_last_7d: int,
) -> dict[str, Any]:
    """Compute trust ramp progression or automatic fallback."""
    cur = current_trust_state if current_trust_state in TRUST_STATES else "CONSERVATIVE"

    if auto_approved_corrections_last_7d >= FALLBACK_CORRECTIONS_IN_WEEK:
        downgrade = {"FULL": "SAFE", "SAFE": "CONSERVATIVE", "CONSERVATIVE": "CONSERVATIVE"}
        nxt = downgrade[cur]
        return {
            "trustState": nxt,
            "changed": nxt != cur,
            "fallbackTriggered": True,
            "reason": (
                f"Fell back to {nxt} because {auto_approved_corrections_last_7d} auto-approved bills "
                "were corrected in the last 7 days."
            ),
        }

    rate = (
        (Decimal(corrections_total) / Decimal(approved_count))
        if approved_count > 0
        else Decimal("0")
    )
    if cur == "CONSERVATIVE" and approved_count >= TRUST_RAMP_MIN_APPROVED and rate < TRUST_RAMP_MAX_CORRECTION_RATE:
        return {
            "trustState": "SAFE",
            "changed": True,
            "fallbackTriggered": False,
            "reason": f"Widened to SAFE after {approved_count} approved bills with {rate * 100:.1f}% correction rate.",
        }

    return {
        "trustState": cur,
        "changed": False,
        "fallbackTriggered": False,
        "reason": None,
    }


def extract_payment_terms_due_date(text: str, invoice_date_str: str | None) -> dict[str, Any] | None:
    """Deterministically detect payment terms ('Net 15', 'due 25 Dec') for a DRAFT credit entry."""
    raw = str(text or "")
    if not raw.strip():
        return None
    m_net = re.search(r"\bnet\s*(\d{1,3})\b", raw, flags=re.IGNORECASE)
    if m_net:
        days = int(m_net.group(1))
        if 1 <= days <= 180:
            base_date = ist_today()
            if invoice_date_str:
                try:
                    base_date = date.fromisoformat(invoice_date_str)
                except ValueError:
                    pass
            due = (base_date + timedelta(days=days)).isoformat()
            return {"creditDays": days, "dueDate": due, "matchedText": m_net.group(0)}

    m_due = re.search(r"\bdue\s+(?:on\s+)?(\d{1,2})\s+([A-Za-z]{3,9})(?:\s+(\d{4}))?\b", raw, flags=re.IGNORECASE)
    if m_due:
        day_num = int(m_due.group(1))
        mon_str = m_due.group(2)[:3].title()
        yr_num = int(m_due.group(3)) if m_due.group(3) else ist_today().year
        try:
            parsed = datetime.strptime(f"{day_num:02d} {mon_str} {yr_num}", "%d %b %Y").date()
            return {"creditDays": max(0, (parsed - ist_today()).days), "dueDate": parsed.isoformat(), "matchedText": m_due.group(0)}
        except ValueError:
            return None
    return None


def detect_auto_tags(expense: dict[str, Any], *, is_recurring: bool = False) -> dict[str, Any]:
    """Deterministically suggest tags (trips, recurring) and business/personal hint."""
    tags: list[str] = []
    cat = str(expense.get("category") or "").lower()
    vendor = normalize_vendor_key(expense.get("vendorName"))
    if "travel" in cat or any(k in vendor for k in ("indigo", "air india", "vistara", "irctc", "makemytrip", "oyo", "ginger")):
        tags.append("trip")
    if is_recurring:
        tags.append("recurring")

    expense_type_suggestion: str | None = None
    if any(k in cat for k in ("software", "office", "business")):
        expense_type_suggestion = "BUSINESS"
    elif any(k in cat for k in ("groceries", "entertainment", "healthcare")):
        expense_type_suggestion = "PERSONAL"

    return {"tags": tags, "suggestedExpenseType": expense_type_suggestion}


def is_blurry_or_unreadable(expense: dict[str, Any], issues: list[dict[str, Any]]) -> bool:
    """True if extraction confidence is very low and key fields are missing."""
    conf = _dec(expense.get("overallConfidence"), Decimal("0")) or Decimal("0")
    codes = {str(i.get("code") or "") for i in issues if isinstance(i, dict)}
    missing_core = expense.get("total") is None or not expense.get("vendorName")
    return conf < Decimal("50") or (missing_core and "BEDROCK_FALLBACK_FAILED" in codes)


def build_audit_record(
    user_id: str,
    *,
    what: str,
    why: str,
    before: dict[str, Any],
    after: dict[str, Any],
    target_table: str,
    target_key: dict[str, Any],
    expense_id: str = "",
    audit_id: str | None = None,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Create an undoable 30-day Autopilot audit record."""
    now = datetime.now(timezone.utc)
    iso = now_iso or now.isoformat().replace("+00:00", "Z")
    ttl_epoch = int((now + timedelta(days=UNDO_TTL_DAYS)).timestamp())
    return {
        "userId": user_id,
        "auditId": audit_id or f"{iso}#{uuid.uuid4().hex[:10]}",
        "expenseId": expense_id,
        "what": what,
        "why": why,
        "before": before,
        "after": after,
        "targetTable": target_table,
        "targetKey": target_key,
        "time": iso,
        "source": "autopilot",
        "undone": False,
        "ttl": ttl_epoch,
    }


def compute_autopilot_metrics(
    audit_items: list[dict[str, Any]],
    total_bills_count: int,
    needs_review_count: int,
) -> dict[str, Any]:
    """Compute weekly summary counts, autopilot rate (%), and time saved."""
    active_actions = [a for a in audit_items if not a.get("undone")]
    handled = len({str(a.get("expenseId") or a.get("auditId")) for a in active_actions if a.get("what") in ("AUTO_APPROVE", "AUTO_CATEGORISE", "MERGE_DUPLICATE")})
    merged = sum(1 for a in active_actions if a.get("what") == "MERGE_DUPLICATE")
    rules_created = sum(1 for a in active_actions if a.get("what") == "AUTO_CREATE_RULE")
    auto_approved = sum(1 for a in active_actions if a.get("what") == "AUTO_APPROVE")

    rate_pct = (
        round((auto_approved / total_bills_count) * 100, 1)
        if total_bills_count > 0
        else 0.0
    )
    time_saved_minutes = len(active_actions) * MINUTES_SAVED_PER_ACTION
    summary_text = (
        f"This week Autopilot handled {handled} bills, merged {merged} duplicates, "
        f"created {rules_created} rules, flagged {needs_review_count} for you."
    )
    return {
        "handledBills": handled,
        "autoApprovedCount": auto_approved,
        "mergedDuplicates": merged,
        "createdRules": rules_created,
        "flaggedForYou": needs_review_count,
        "totalBills": total_bills_count,
        "autopilotRatePct": rate_pct,
        "timeSavedMinutes": time_saved_minutes,
        "summaryText": summary_text,
    }
