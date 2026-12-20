"""Deterministic expense validation rules (pure functions, Decimal math only)."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

# Official Indian GST state and union territory codes (01-38).
# 01 Jammu & Kashmir .. 37 Andhra Pradesh (New), 38 Ladakh.
VALID_GSTIN_STATE_CODES: frozenset[str] = frozenset(f"{i:02d}" for i in range(1, 39))

_GSTIN_FULL_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_GSTIN_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

_CORE_CONFIDENCE_FIELDS: tuple[str, ...] = ("vendorName", "invoiceDate", "total")
_SECONDARY_CONFIDENCE_FIELDS: tuple[str, ...] = ("invoiceNumber", "subtotal", "tax")


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val
    try:
        dec = Decimal(str(val))
        return dec if dec.is_finite() else None
    except InvalidOperation:
        return None


def _tolerance_for(target: Decimal) -> Decimal:
    """Return tolerance max(1.00, 1% of |target|) using Decimal math."""
    pct = (abs(target) * Decimal("0.01")).quantize(Decimal("0.0001"))
    return max(Decimal("1.00"), pct)


def compute_gstin_check_char(gstin_prefix_14: str) -> str:
    """
    Compute the 15th check character for a 14-char GSTIN prefix using the
    official GSTN mod-36 weighted algorithm.
    """
    total = 0
    for idx, ch in enumerate(gstin_prefix_14):
        digit = _GSTIN_ALPHABET.index(ch)
        factor = 2 if (idx % 2 == 1) else 1
        product = digit * factor
        hash_val = (product // 36) + (product % 36)
        total += hash_val
    check_code = (36 - (total % 36)) % 36
    return _GSTIN_ALPHABET[check_code]


def is_valid_gstin(raw_gstin: str | None) -> tuple[bool, str | None]:
    """
    Validate an Indian GSTIN against format regex, state code (01-38), and
    mod-36 check character. Returns (is_valid, reason_if_invalid).
    """
    if not isinstance(raw_gstin, str) or not raw_gstin.strip():
        return True, None

    gstin = raw_gstin.strip().upper()
    if not _GSTIN_FULL_RE.match(gstin):
        return False, "GSTIN must match the 15-character Indian format (e.g. 29ABCDE1234F1Z5)."

    state_code = gstin[:2]
    if state_code not in VALID_GSTIN_STATE_CODES:
        return False, f"GSTIN state code '{state_code}' is outside the valid 01-38 range."

    expected_check = compute_gstin_check_char(gstin[:14])
    if gstin[14] != expected_check:
        return False, f"GSTIN check character '{gstin[14]}' is invalid (expected '{expected_check}')."

    return True, None


def classify_gstin_issue(raw_gstin: str | None) -> tuple[str | None, str | None]:
    """
    Two-level GSTIN classifier:
      - (None, None): empty or completely valid
      - ("GSTIN_FORMAT_INVALID", reason): wrong length, pattern, or state code (01-38)
      - ("GSTIN_CHECKSUM_MISMATCH", "GSTIN could not be verified, please check the number"): format valid, checksum wrong
    """
    if not isinstance(raw_gstin, str) or not raw_gstin.strip():
        return None, None

    gstin = raw_gstin.strip().upper()
    if not _GSTIN_FULL_RE.match(gstin):
        return "GSTIN_FORMAT_INVALID", "GSTIN must match the 15-character Indian format (e.g. 29ABCDE1234F1Z5)."

    state_code = gstin[:2]
    if state_code not in VALID_GSTIN_STATE_CODES:
        return "GSTIN_FORMAT_INVALID", f"GSTIN state code '{state_code}' is outside the valid 01-38 range."

    expected_check = compute_gstin_check_char(gstin[:14])
    if gstin[14] != expected_check:
        return "GSTIN_CHECKSUM_MISMATCH", "GSTIN could not be verified, please check the number"

    return None, None


def is_missing_gst_breakup(expense: dict[str, Any]) -> bool:
    """
    Return True when an expense carries tax (> 0) or a GSTIN (with unknown/positive tax)
    but lacks all four GST breakup components (cgst, sgst, igst, cess).
    """
    has_breakup = any(
        _to_decimal(expense.get(k)) is not None for k in ("cgst", "sgst", "igst", "cess")
    )
    if has_breakup:
        return False
    tax_dec = _to_decimal(expense.get("tax"))
    if tax_dec is not None and tax_dec > Decimal("0"):
        return True
    gstin = expense.get("gstin")
    has_gstin = bool(isinstance(gstin, str) and gstin.strip())
    return has_gstin and tax_dec is None


def compute_dup_hash(
    vendor_name: str | None,
    invoice_date: str | None,
    total: Decimal | str | int | None,
    *,
    document_type: str | None = "INVOICE",
) -> str | None:
    """
    Compute SHA-256 duplicate-detection hash from normalised vendorName + invoiceDate + total.
    For INVOICE (or None), the hash payload stays unchanged so existing records are not re-hashed;
    for non-INVOICE document types (CREDIT_NOTE, RETURN, OTHER), `|documentType` is appended so
    credit notes never collide with the original invoice.
    """
    if not isinstance(vendor_name, str) or not vendor_name.strip():
        return None
    if not isinstance(invoice_date, str) or not invoice_date.strip():
        return None
    total_dec = _to_decimal(total)
    if total_dec is None:
        return None

    norm_vendor = " ".join(re.sub(r"[^a-z0-9\s]", "", vendor_name.lower()).split())
    if not norm_vendor:
        return None
    norm_date = invoice_date.strip()
    norm_total = format(abs(total_dec).quantize(Decimal("0.01")), "f")

    doc_type = (document_type or "INVOICE").strip().upper()
    if doc_type != "INVOICE":
        payload = f"{norm_vendor}|{norm_date}|{norm_total}|{doc_type}".encode("utf-8")
    else:
        payload = f"{norm_vendor}|{norm_date}|{norm_total}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def validate_expense(
    extraction: dict[str, Any],
    *,
    existing_dup_ids: list[str] | None = None,
    current_expense_id: str | None = None,
    threshold: float = 80.0,
    max_age_days: int = 730,
    reference_date: date | None = None,
    prior_issues: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Run deterministic validation rules over a normalised extraction dict.
    Returns `{"issues": [...], "needsReview": bool, "dupHash": str | None}`.
    """
    issues: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str | None]] = set()

    def _add_issue(code: str, severity: str, field: str | None, message: str) -> None:
        key = (code, field)
        if key not in seen_keys:
            seen_keys.add(key)
            issues.append(
                {
                    "code": code,
                    "severity": severity,
                    "field": field,
                    "message": message,
                }
            )

    for issue in prior_issues or []:
        if isinstance(issue, dict) and issue.get("code"):
            _add_issue(
                str(issue["code"]),
                str(issue.get("severity") or "WARNING"),
                issue.get("field"),
                str(issue.get("message") or issue["code"]),
            )

    vendor_name = extraction.get("vendorName")
    invoice_date_raw = extraction.get("invoiceDate")
    subtotal = _to_decimal(extraction.get("subtotal"))
    tax = _to_decimal(extraction.get("tax"))
    round_off = _to_decimal(extraction.get("roundOff"))
    total = _to_decimal(extraction.get("total"))
    taxable_value = _to_decimal(extraction.get("taxableValue"))
    cgst = _to_decimal(extraction.get("cgst"))
    sgst = _to_decimal(extraction.get("sgst"))
    igst = _to_decimal(extraction.get("igst"))
    cess = _to_decimal(extraction.get("cess"))
    rates = extraction.get("rates") if isinstance(extraction.get("rates"), dict) else {}
    tax_slabs = extraction.get("taxSlabs") if isinstance(extraction.get("taxSlabs"), list) else []
    gstin = extraction.get("gstin")
    line_items = extraction.get("lineItems") or []
    field_conf = extraction.get("fieldConfidence") or {}

    # 1-3. Missing required core fields
    if not isinstance(vendor_name, str) or not vendor_name.strip():
        _add_issue("MISSING_VENDOR", "ERROR", "vendorName", "Vendor name is missing.")

    if not isinstance(invoice_date_raw, str) or not invoice_date_raw.strip():
        _add_issue("MISSING_DATE", "ERROR", "invoiceDate", "Invoice date is missing.")

    if total is None:
        _add_issue("MISSING_TOTAL", "ERROR", "total", "Total amount is missing.")
    elif total <= Decimal("0"):
        _add_issue(
            "TOTAL_NOT_POSITIVE",
            "ERROR",
            "total",
            "Total amount must be greater than zero.",
        )

    # 5. Line items sum check vs subtotal (or total if no subtotal)
    item_prices: list[Decimal] = []
    for item in line_items:
        if not isinstance(item, dict):
            continue
        price = _to_decimal(item.get("price"))
        if price is None:
            qty = _to_decimal(item.get("quantity"))
            unit_price = _to_decimal(item.get("unitPrice"))
            if qty is not None and unit_price is not None:
                price = qty * unit_price
        if price is not None:
            item_prices.append(price)

    line_target = subtotal if subtotal is not None else total
    if item_prices and line_target is not None:
        items_sum = sum(item_prices, Decimal("0"))
        tolerance = _tolerance_for(line_target)
        if abs(items_sum - line_target) > tolerance:
            _add_issue(
                "LINE_ITEMS_SUM_MISMATCH",
                "WARNING",
                "lineItems",
                (
                    f"Line items sum ({format(items_sum, 'f')}) differs from "
                    f"{'subtotal' if subtotal is not None else 'total'} "
                    f"({format(line_target, 'f')}) beyond tolerance ({format(tolerance, 'f')})."
                ),
            )

    # 6. Check 1 (document consistency): Subtotal + tax + roundOff vs total
    doc_consistent = False
    if subtotal is not None and tax is not None and total is not None:
        expected_total = subtotal + tax + (round_off or Decimal("0"))
        tolerance = _tolerance_for(total)
        if abs(expected_total - total) > tolerance:
            _add_issue(
                "SUBTOTAL_TAX_TOTAL_MISMATCH",
                "WARNING",
                "total",
                (
                    f"Subtotal ({format(subtotal, 'f')}) + tax ({format(tax, 'f')}) "
                    f"does not match total ({format(total, 'f')})."
                ),
            )
        else:
            doc_consistent = True

    # 6b-6f. GST tax breakup validation rules
    present_tax_components = [c for c in (cgst, sgst, igst, cess) if c is not None]

    if cgst is not None and sgst is not None:
        cs_tol = _tolerance_for(max(abs(cgst), abs(sgst)))
        if abs(cgst - sgst) > cs_tol:
            _add_issue(
                "CGST_SGST_MISMATCH",
                "WARNING",
                "cgst",
                (
                    f"CGST ({format(cgst, 'f')}) and SGST ({format(sgst, 'f')}) "
                    f"should usually be equal, but differ beyond tolerance ({format(cs_tol, 'f')})."
                ),
            )

    if (
        igst is not None
        and igst > Decimal("0")
        and ((cgst is not None and cgst > Decimal("0")) or (sgst is not None and sgst > Decimal("0")))
    ):
        _add_issue(
            "IGST_WITH_CGST_SGST",
            "WARNING",
            "igst",
            "IGST cannot normally appear together with CGST or SGST on the same invoice.",
        )

    # Check 2 (breakup completeness): sum of extracted slabs/components vs printed total tax
    if tax is not None and present_tax_components:
        comp_sum = sum(present_tax_components, Decimal("0"))
        comp_tol = _tolerance_for(tax)
        if abs(comp_sum - tax) > comp_tol:
            if doc_consistent and comp_sum < tax - comp_tol:
                _add_issue(
                    "TAX_BREAKUP_INCOMPLETE",
                    "WARNING",
                    "tax",
                    "The tax split could not be fully read; totals are consistent",
                )
            else:
                _add_issue(
                    "TAX_COMPONENT_SUM_MISMATCH",
                    "WARNING",
                    "tax",
                    (
                        f"Tax breakup total ({format(comp_sum, 'f')}) does not match "
                        f"printed tax ({format(tax, 'f')})."
                    ),
                )

    if taxable_value is not None and taxable_value > Decimal("0") and len(tax_slabs) <= 1:
        # Half-paise rounding tolerance in percentage points for small taxable values.
        rounding_pct = (Decimal("0.005") / taxable_value) * Decimal("100")
        rate_tol = max(Decimal("0.5"), rounding_pct)
        for comp_name, comp_amt in (("cgst", cgst), ("sgst", sgst), ("igst", igst), ("cess", cess)):
            if comp_amt is None:
                continue
            printed_rate = _to_decimal(rates.get(comp_name))
            if printed_rate is None:
                continue
            implied_rate = (comp_amt / taxable_value) * Decimal("100")
            if abs(implied_rate - printed_rate) > rate_tol:
                _add_issue(
                    "TAX_RATE_INCONSISTENT",
                    "INFO",
                    comp_name,
                    (
                        f"Printed {comp_name.upper()} rate ({format(printed_rate, 'f')}%) differs from "
                        f"calculated rate ({format(implied_rate.quantize(Decimal('0.01')), 'f')}% of taxable value)."
                    ),
                )

    if (
        isinstance(gstin, str)
        and gstin.strip()
        and tax is not None
        and tax > Decimal("0")
        and not present_tax_components
    ):
        _add_issue(
            "MISSING_TAX_BREAKUP",
            "INFO",
            "tax",
            "GSTIN and tax amount are present, but no CGST, SGST, IGST, or cess breakup was extracted.",
        )

    # 7-8. Invoice date bounds
    if isinstance(invoice_date_raw, str) and invoice_date_raw.strip():
        today = reference_date or datetime.now(timezone.utc).date()
        try:
            parsed_date = date.fromisoformat(invoice_date_raw.strip())
            if parsed_date > today:
                _add_issue(
                    "DATE_IN_FUTURE",
                    "WARNING",
                    "invoiceDate",
                    f"Invoice date ({invoice_date_raw}) is in the future.",
                )
            elif (today - parsed_date).days > max_age_days:
                _add_issue(
                    "DATE_TOO_OLD",
                    "WARNING",
                    "invoiceDate",
                    f"Invoice date ({invoice_date_raw}) is older than {max_age_days} days.",
                )
        except ValueError:
            _add_issue(
                "MISSING_DATE",
                "ERROR",
                "invoiceDate",
                f"Invoice date '{invoice_date_raw}' is not a valid ISO yyyy-mm-dd date.",
            )

    # 9. GSTIN format, state code (01-38), and mod-36 check character
    if isinstance(gstin, str) and gstin.strip():
        valid_gstin, gstin_reason = is_valid_gstin(gstin)
        if not valid_gstin:
            _add_issue(
                "INVALID_GSTIN",
                "WARNING",
                "gstin",
                gstin_reason or "Invalid GSTIN.",
            )

    # 10. Duplicate detection hash
    dup_hash = compute_dup_hash(vendor_name, invoice_date_raw, total)
    if dup_hash and existing_dup_ids:
        other_ids = [eid for eid in existing_dup_ids if eid != current_expense_id]
        if other_ids:
            _add_issue(
                "DUPLICATE_SUSPECTED",
                "WARNING",
                None,
                f"Possible duplicate of existing expense ({other_ids[0][:8]}...).",
            )

    # 11. Low confidence fields after merge
    for field in _CORE_CONFIDENCE_FIELDS:
        if extraction.get(field) is None:
            continue
        conf = _to_decimal(field_conf.get(field))
        if conf is not None and float(conf) < threshold:
            _add_issue(
                "LOW_CONFIDENCE_FIELD",
                "WARNING",
                field,
                f"{field} confidence ({int(round(float(conf)))}%) is below {int(threshold)}%.",
            )

    for field in _SECONDARY_CONFIDENCE_FIELDS:
        if extraction.get(field) is None:
            continue
        conf = _to_decimal(field_conf.get(field))
        if conf is not None and float(conf) < threshold:
            _add_issue(
                "LOW_CONFIDENCE_FIELD",
                "INFO",
                field,
                f"{field} confidence ({int(round(float(conf)))}%) is below {int(threshold)}%.",
            )

    needs_review = any(
        issue["severity"] in ("ERROR", "WARNING")
        for issue in issues
    )

    return {
        "issues": issues,
        "needsReview": needs_review,
        "dupHash": dup_hash,
    }
