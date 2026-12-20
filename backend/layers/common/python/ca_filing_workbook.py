"""Real-world Indian CA Filing Workbook (6-sheet XLSX with cached formulas) & Tally/Busy CSV builder.

Sheets (exact order):
  1. Summary
  2. Purchase_Register_GSTR2B
  3. Expenses_NonStock
  4. Credit_Debit_Notes
  5. GSTR3B_Summary
  6. HSN_Summary

Formatting:
  - Frozen header rows on every sheet
  - Auto-fitted column widths
  - INR number format (#,##0.00)
  - DD-MM-YYYY date format (dd-mm-yyyy)
  - Bold summary/total rows with live Excel SUM() / SUMIFS() formulas and cached Decimal values
  - Strict spreadsheet formula-injection protection on all untrusted text cells
"""

from __future__ import annotations

import calendar
import csv
import io
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from analytics import (
    is_credit_document,
    ist_now,
    ist_today,
    signed_expense_amount,
    to_decimal,
)
from config import EXPORT_DISCLAIMER
from filename_sanitize import sanitize_pack_segment
from validation import is_missing_gst_breakup

_Q2 = Decimal("0.01")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_GSTIN_15_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

INR_NUM_FMT = "#,##0.00"
DDMMYYYY_FMT = "dd-mm-yyyy"

CA_FILING_SHEETS: tuple[str, ...] = (
    "Summary",
    "Purchase_Register_GSTR2B",
    "Expenses_NonStock",
    "Credit_Debit_Notes",
    "GSTR3B_Summary",
    "HSN_Summary",
)

GST_STATE_CODES: dict[str, str] = {
    "01": "Jammu & Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "25": "Daman & Diu",
    "26": "Dadra & Nagar Haveli",
    "27": "Maharashtra",
    "28": "Andhra Pradesh (Old)",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman & Nicobar",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
}

PURCHASE_REGISTER_HEADERS: tuple[str, ...] = (
    "Sr No",
    "Invoice Date",
    "Invoice Number",
    "Supplier Name",
    "Supplier GSTIN",
    "Invoice Type",
    "Place of Supply",
    "HSN/SAC",
    "Taxable Value",
    "GST Rate (%)",
    "CGST",
    "SGST",
    "IGST",
    "Cess",
    "Round Off",
    "Total Invoice Value",
    "Payment Status (Paid/Credit/Partial)",
    "Amount Paid",
    "Balance Due",
    "Due Date",
    "Days Unpaid",
    "ITC Eligibility (Eligible/Ineligible/Review)",
    "Bill File Name",
    "Notes / Flags",
)

EXPENSES_NONSTOCK_HEADERS: tuple[str, ...] = (
    "Sr No",
    "Invoice Date",
    "Invoice Number",
    "Supplier Name",
    "Supplier GSTIN",
    "Invoice Type",
    "Place of Supply",
    "HSN/SAC",
    "Taxable Value",
    "GST Rate (%)",
    "CGST",
    "SGST",
    "IGST",
    "Cess",
    "Round Off",
    "Total Invoice Value",
    "Expense Category",
    "RCM Applicable? (Yes/No)",
    "Payment Status (Paid/Credit/Partial)",
    "Amount Paid",
    "Balance Due",
    "Due Date",
    "Days Unpaid",
    "ITC Eligibility (Eligible/Ineligible/Review)",
    "Bill File Name",
    "Notes / Flags",
)

CREDIT_DEBIT_NOTES_HEADERS: tuple[str, ...] = (
    "Note Date",
    "Note Number",
    "Note Type (Credit/Debit)",
    "Original Invoice No",
    "Original Invoice Date",
    "Supplier Name",
    "Supplier GSTIN",
    "Taxable Value",
    "GST Rate (%)",
    "CGST",
    "SGST",
    "IGST",
    "Total Adjustment",
    "Reason",
)

GSTR3B_HEADERS: tuple[str, ...] = (
    "GSTR-3B Section",
    "Particulars",
    "Taxable Value",
    "IGST",
    "CGST",
    "SGST",
    "Cess",
    "Total Tax",
    "Source / Notes",
)

HSN_SUMMARY_HEADERS: tuple[str, ...] = (
    "HSN/SAC",
    "Description",
    "UQC",
    "GST Rate (%)",
    "Total Qty",
    "Total Taxable Value",
    "CGST",
    "SGST",
    "IGST",
    "Cess",
    "Total Tax",
)

_NON_STOCK_CATEGORIES: frozenset[str] = frozenset(
    {
        "rent",
        "utilities",
        "transport",
        "fuel",
        "travel",
        "office supplies",
        "software & subscriptions",
        "software",
        "subscriptions",
        "business services",
        "repairs",
        "repairs & maintenance",
        "maintenance",
        "telecom",
        "professional fees",
        "legal",
        "accounting",
        "freight",
        "logistics",
        "insurance",
        "marketing",
        "advertising",
        "electricity",
    }
)

_NON_STOCK_KEYWORDS: tuple[str, ...] = (
    "rent",
    "electricity",
    "water bill",
    "broadband",
    "telecom",
    "airtel",
    "jio",
    "vodafone",
    "bsnl",
    "freight",
    "transport",
    "courier",
    "logistics",
    "repair",
    "maintenance",
    "software",
    "subscription",
    "saas",
    "aws",
    "google workspace",
    "zoho",
    "professional fee",
    "consultancy",
    "chartered accountant",
    "advocate",
    "legal fee",
)

_RCM_KEYWORDS: tuple[str, ...] = (
    "freight",
    "transport",
    "gta",
    "goods transport",
    "lorry",
    "legal",
    "advocate",
    "lawyer",
    "law firm",
    "security service",
    "manpower",
    "sponsorship",
)

_BLOCKED_ITC_CATEGORIES: frozenset[str] = frozenset(
    {
        "food & dining",
        "entertainment",
        "healthcare",
    }
)


def ca_period_tag(from_date: str, to_date: str) -> str:
    """Return `YYYY-MM` when range covers an exact single calendar month, else `YYYY-MM-DD_to_YYYY-MM-DD`."""
    d_from = _parse_date(from_date)
    d_to = _parse_date(to_date)
    if d_from and d_to and d_from.year == d_to.year and d_from.month == d_to.month:
        last_day = calendar.monthrange(d_from.year, d_from.month)[1]
        if d_from.day == 1 and d_to.day == last_day:
            return f"{d_from.year:04d}-{d_from.month:02d}"
    return f"{from_date}_to_{to_date}"


def _d(val: Any) -> Decimal:
    dec = to_decimal(val)
    if dec is None:
        return Decimal("0.00")
    return dec.quantize(_Q2, rounding=ROUND_HALF_UP)


def _f(val: Decimal | Any) -> float:
    return float(_d(val))


def _sdec(exp: dict[str, Any], field: str) -> Decimal:
    dec = signed_expense_amount(exp, field)
    if dec is None:
        return Decimal("0.00")
    return dec.quantize(_Q2, rounding=ROUND_HALF_UP)


def _safe_text(val: Any, *, max_len: int = 200) -> str:
    if val is None:
        return ""
    s = _CTRL_RE.sub(" ", str(val)).strip()
    if max_len > 0 and len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "..."
    if s.startswith(_FORMULA_PREFIXES):
        return f"'{s}"
    return s


def _parse_date(raw: Any) -> date | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return date.fromisoformat(raw.strip()[:10])
    except ValueError:
        return None


def is_valid_gstin_15(raw_gstin: Any) -> bool:
    """Validate 15-character alphanumeric Indian GSTIN regex + valid state code (01-38) safely."""
    if not isinstance(raw_gstin, str):
        return False
    gstin = raw_gstin.strip().upper()
    if not _GSTIN_15_RE.match(gstin):
        return False
    return gstin[:2] in GST_STATE_CODES


def _gstin_issue_state(exp: dict[str, Any]) -> tuple[str, str]:
    """Return `(gstin_status, state_code)` safely without raising on malformed text."""
    gstin = str(exp.get("gstin") or "").strip().upper()
    if not gstin:
        return "missing", ""
    state = gstin[:2] if len(gstin) >= 2 and gstin[:2] in GST_STATE_CODES else ""
    if not _GSTIN_15_RE.match(gstin) or not state:
        return "invalid", state
    if exp.get("gstinWarning") or exp.get("gstinIssueCode") == "GSTIN_CHECKSUM_MISMATCH":
        return "checksum_unverified", state
    return "valid", state


def derive_place_of_supply(exp: dict[str, Any]) -> str:
    """Use explicit placeOfSupply if present, else derive `<XX>-<StateName>` from supplier GSTIN."""
    explicit = str(exp.get("placeOfSupply") or exp.get("place_of_supply") or "").strip()
    if explicit:
        return _safe_text(explicit, max_len=40)
    gstin = str(exp.get("gstin") or "").strip().upper()
    if len(gstin) >= 2 and gstin[:2] in GST_STATE_CODES:
        code = gstin[:2]
        return f"{code}-{GST_STATE_CODES[code]}"
    return ""


def is_debit_note(exp: dict[str, Any]) -> bool:
    return str(exp.get("documentType") or "").strip().upper() == "DEBIT_NOTE"


def is_credit_or_debit_note(exp: dict[str, Any]) -> bool:
    return is_credit_document(exp) or is_debit_note(exp)


def is_non_stock_operating_expense(exp: dict[str, Any]) -> bool:
    """Classify non-inventory shop operating expenses (rent, utilities, freight, repairs, SaaS, prof fees)."""
    explicit = str(exp.get("expenseKind") or exp.get("billKind") or "").strip().upper()
    if explicit in ("NON_STOCK", "OPERATING", "OPEX", "EXPENSE"):
        return True
    if explicit in ("PURCHASE", "STOCK", "INVENTORY", "GOODS"):
        return False

    cat = str(exp.get("category") or "").strip().lower()
    if cat in _NON_STOCK_CATEGORIES:
        return True
    vendor = str(exp.get("vendorName") or "").strip().lower()
    notes = str(exp.get("notes") or "").strip().lower()
    blob = f"{cat} {vendor} {notes}"
    return any(kw in blob for kw in _NON_STOCK_KEYWORDS)


def is_rcm_applicable(exp: dict[str, Any]) -> bool:
    """Determine if Reverse Charge Mechanism (RCM) applies on a non-stock operating expense."""
    raw = exp.get("rcmApplicable")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and raw.strip().lower() in ("yes", "true", "1", "y"):
        return True
    if isinstance(raw, str) and raw.strip().lower() in ("no", "false", "0", "n"):
        return False

    cat = str(exp.get("category") or "").strip().lower()
    vendor = str(exp.get("vendorName") or "").strip().lower()
    notes = str(exp.get("notes") or "").strip().lower()
    descs = " ".join(
        str(li.get("description") or "").lower()
        for li in (exp.get("lineItems") or [])
        if isinstance(li, dict)
    )
    blob = f"{cat} {vendor} {notes} {descs}"
    if any(kw in blob for kw in _RCM_KEYWORDS):
        return True

    gstin = str(exp.get("gstin") or "").strip()
    currency = str(exp.get("currency") or "INR").strip().upper()
    if cat == "rent" and not gstin:
        return True
    if currency != "INR" and not gstin and cat in ("software & subscriptions", "software", "business services"):
        return True
    return False


def _bill_hsn_codes(exp: dict[str, Any], target_rate: Decimal | None = None) -> str:
    codes: list[str] = []
    seen: set[str] = set()

    def _add(raw: Any) -> None:
        s = re.sub(r"\s+", "", str(raw or "").strip())
        if s and s not in seen:
            seen.add(s)
            codes.append(s)

    if exp.get("hsn") or exp.get("sac") or exp.get("hsnSac"):
        _add(exp.get("hsn") or exp.get("sac") or exp.get("hsnSac"))

    for li in exp.get("lineItems") or []:
        if not isinstance(li, dict):
            continue
        code = li.get("hsn") or li.get("sac") or li.get("hsnSac")
        if not code:
            continue
        if target_rate is not None:
            li_rate = to_decimal(li.get("gstRate") or li.get("rate"))
            if li_rate is not None and abs(li_rate - target_rate) > Decimal("0.01"):
                continue
        _add(code)

    if not codes and target_rate is not None:
        for li in exp.get("lineItems") or []:
            if isinstance(li, dict) and (li.get("hsn") or li.get("sac") or li.get("hsnSac")):
                _add(li.get("hsn") or li.get("sac") or li.get("hsnSac"))

    return _safe_text(", ".join(codes), max_len=36)


def compute_clean_bill_filename(
    exp: dict[str, Any],
    *,
    ext: str = "jpg",
) -> str:
    """Build `YYYY-MM-DD_<SanitizedSupplierName>_<InvoiceNo>_<Amount>.<ext>` deterministically."""
    raw_date = str(exp.get("invoiceDate") or "").strip()[:10]
    date_seg = raw_date if _parse_date(raw_date) else "undated"
    vendor_seg = sanitize_pack_segment(exp.get("vendorName"), fallback="Vendor", max_len=40)
    inv_raw = str(exp.get("invoiceNumber") or "").strip()
    inv_seg = sanitize_pack_segment(inv_raw, fallback="NoInv", max_len=24) if inv_raw else "NoInv"
    amt_val = abs(_d(exp.get("total")))
    amt_seg = f"{amt_val:.2f}"
    clean_ext = re.sub(r"[^a-z0-9]", "", ext.lower().lstrip(".")) or "bin"
    return f"{date_seg}_{vendor_seg}_{inv_seg}_{amt_seg}.{clean_ext}"


def _classify_invoice_type(exp: dict[str, Any], total_tax: Decimal) -> str:
    explicit = str(exp.get("invoiceType") or "").strip()
    for allowed in ("B2B", "Exempt", "Nil-Rated", "Non-GST"):
        if explicit.lower() == allowed.lower():
            return allowed

    gstin = str(exp.get("gstin") or "").strip()
    cat = str(exp.get("category") or "").strip().lower()
    notes = str(exp.get("notes") or "").strip().lower()
    if abs(total_tax) > Decimal("0.00"):
        return "B2B"
    if cat == "fuel" or any(kw in f"{cat} {notes}" for kw in ("petrol", "diesel", "non-gst", "non gst", "alcohol", "stamp")):
        return "Non-GST"
    if "nil" in notes or gstin:
        return "Nil-Rated"
    return "Exempt"


def _payment_summary_for_exp(
    exp: dict[str, Any],
    total: Decimal,
    *,
    ref_date: date,
) -> tuple[str, Decimal, Decimal, date | None, int | None]:
    raw_status = str(exp.get("paymentStatus") or "PAID").strip().upper()
    if raw_status == "UNPAID":
        pay_label = "Credit"
    elif raw_status == "PARTIAL":
        pay_label = "Partial"
    else:
        pay_label = "Paid"

    explicit_paid = to_decimal(exp.get("amountPaid"))
    explicit_bal = to_decimal(exp.get("balanceDue"))
    abs_tot = abs(total)

    if pay_label == "Paid":
        paid = explicit_paid.quantize(_Q2, rounding=ROUND_HALF_UP) if explicit_paid is not None else total
        bal = Decimal("0.00")
    elif pay_label == "Credit":
        paid = explicit_paid.quantize(_Q2, rounding=ROUND_HALF_UP) if explicit_paid is not None else Decimal("0.00")
        bal = explicit_bal.quantize(_Q2, rounding=ROUND_HALF_UP) if explicit_bal is not None else abs_tot
    else:
        if explicit_bal is not None and explicit_paid is not None:
            paid = explicit_paid.quantize(_Q2, rounding=ROUND_HALF_UP)
            bal = explicit_bal.quantize(_Q2, rounding=ROUND_HALF_UP)
        elif explicit_bal is not None:
            bal = explicit_bal.quantize(_Q2, rounding=ROUND_HALF_UP)
            paid = max(Decimal("0.00"), abs_tot - bal)
        else:
            paid = explicit_paid.quantize(_Q2, rounding=ROUND_HALF_UP) if explicit_paid is not None else Decimal("0.00")
            bal = max(Decimal("0.00"), abs_tot - paid)

    due_dt = _parse_date(exp.get("dueDate"))
    inv_dt = _parse_date(exp.get("invoiceDate"))
    days_unpaid: int | None = None
    if pay_label in ("Credit", "Partial") and inv_dt is not None:
        days_unpaid = max(0, (ref_date - inv_dt).days)
    return pay_label, paid, bal, due_dt, days_unpaid


def _extract_tax_slabs(
    exp: dict[str, Any],
    *,
    taxable_total: Decimal,
    cgst_total: Decimal,
    sgst_total: Decimal,
    igst_total: Decimal,
    cess_total: Decimal,
    round_off_total: Decimal,
    invoice_total: Decimal,
    paid_total: Decimal,
    bal_total: Decimal,
) -> list[dict[str, Any]]:
    """Split multi-slab bills cleanly so slab totals reconcile identically to invoice totals."""
    sign = Decimal("-1") if is_credit_document(exp) else Decimal("1")
    raw_slabs = exp.get("gstSlabs") or []
    slabs: list[dict[str, Any]] = []
    if isinstance(raw_slabs, list) and raw_slabs:
        for s in raw_slabs:
            if not isinstance(s, dict):
                continue
            rate = to_decimal(s.get("rate")) or Decimal("0")
            cgst = abs(_d(s.get("cgst"))) * sign
            sgst = abs(_d(s.get("sgst"))) * sign
            igst = abs(_d(s.get("igst"))) * sign
            cess = abs(_d(s.get("cess"))) * sign
            taxable = abs(_d(s.get("taxableValue"))) * sign
            if taxable == Decimal("0.00") and rate > 0:
                t_sum = abs(cgst + sgst + igst)
                if t_sum > 0:
                    taxable = ((t_sum * Decimal("100")) / rate).quantize(_Q2, rounding=ROUND_HALF_UP) * sign
            slabs.append(
                {
                    "rate": rate.quantize(_Q2, rounding=ROUND_HALF_UP),
                    "taxable": taxable,
                    "cgst": cgst,
                    "sgst": sgst,
                    "igst": igst,
                    "cess": cess,
                }
            )

    if not slabs:
        rate = Decimal("0.00")
        tax_sum = abs(cgst_total + sgst_total + igst_total)
        if abs(taxable_total) > Decimal("0.00") and tax_sum > Decimal("0.00"):
            pct = (tax_sum * Decimal("100") / abs(taxable_total)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            rate = pct.quantize(_Q2)
        slabs.append(
            {
                "rate": rate,
                "taxable": taxable_total,
                "cgst": cgst_total,
                "sgst": sgst_total,
                "igst": igst_total,
                "cess": cess_total,
            }
        )

    out: list[dict[str, Any]] = []
    running_gross = Decimal("0.00")
    n = len(slabs)
    for idx, sl in enumerate(slabs):
        ro = round_off_total if idx == 0 else Decimal("0.00")
        paid_part = paid_total if idx == 0 else Decimal("0.00")
        bal_part = bal_total if idx == 0 else Decimal("0.00")
        if n == 1:
            row_total = invoice_total
            # Ensure taxable reflects the single row if derived from total
            sl_tax = sl["cgst"] + sl["sgst"] + sl["igst"] + sl["cess"]
            if sl["taxable"] == Decimal("0.00") and row_total != Decimal("0.00"):
                sl["taxable"] = row_total - sl_tax - ro
        elif idx < n - 1:
            row_total = (sl["taxable"] + sl["cgst"] + sl["sgst"] + sl["igst"] + sl["cess"] + ro).quantize(_Q2, rounding=ROUND_HALF_UP)
            running_gross += row_total
        else:
            row_total = (invoice_total - running_gross).quantize(_Q2, rounding=ROUND_HALF_UP)
        out.append(
            {
                **sl,
                "roundOff": ro,
                "total": row_total,
                "paid": paid_part,
                "balanceDue": bal_part,
                "slabNote": f"Multi-slab ({idx + 1}/{n})" if n > 1 else "",
            }
        )
    return out


def compute_filing_readiness(
    items: list[dict[str, Any]],
    *,
    reference_date: date | None = None,
) -> dict[str, int]:
    """Compute Filing Readiness warning counts for UI banners and workbook Summary."""
    ref_date = reference_date or ist_today()
    missing_gstin = 0
    invalid_gstin = 0
    missing_inv = 0
    missing_hsn = 0
    credit_bills = 0
    unpaid_150 = 0
    rcm_count = 0
    credit_notes = 0

    for exp in items:
        if is_credit_or_debit_note(exp):
            credit_notes += 1

        gst_st, _ = _gstin_issue_state(exp)
        if gst_st == "missing":
            missing_gstin += 1
        elif gst_st != "valid":
            invalid_gstin += 1

        if not str(exp.get("invoiceNumber") or "").strip():
            missing_inv += 1

        if not _bill_hsn_codes(exp):
            missing_hsn += 1

        tot = _sdec(exp, "total")
        pay_label, _, _, _, days_unpaid = _payment_summary_for_exp(exp, tot, ref_date=ref_date)
        if pay_label in ("Credit", "Partial"):
            credit_bills += 1
            if days_unpaid is not None and days_unpaid >= 150:
                unpaid_150 += 1

        if not is_credit_or_debit_note(exp) and is_non_stock_operating_expense(exp) and is_rcm_applicable(exp):
            rcm_count += 1

    return {
        "missingGstinCount": missing_gstin,
        "invalidGstinCount": invalid_gstin,
        "missingInvoiceNumberCount": missing_inv,
        "missingHsnCount": missing_hsn,
        "creditBillsCount": credit_bills,
        "unpaidOver150DaysCount": unpaid_150,
        "rcmCount": rcm_count,
        "creditNotesCount": credit_notes,
    }


def _collect_bill_rows(
    expenses: list[dict[str, Any]],
    *,
    bill_file_names: dict[str, str] | None = None,
    ref_date: date,
) -> dict[str, Any]:
    """Deterministically normalize and split all expenses into Purchase, NonStock, Credit/Debit Notes, and HSN rows."""
    file_map = bill_file_names or {}
    ordered = sorted(
        expenses,
        key=lambda e: (str(e.get("invoiceDate") or ""), str(e.get("createdAt") or ""), str(e.get("expenseId") or "")),
    )

    purchase_rows: list[dict[str, Any]] = []
    nonstock_rows: list[dict[str, Any]] = []
    cdn_rows: list[dict[str, Any]] = []
    hsn_agg: dict[tuple[str, str, float], dict[str, Any]] = {}

    readiness = compute_filing_readiness(ordered, reference_date=ref_date)
    rate_buckets: dict[str, dict[str, Decimal]] = {
        b: {"taxable": Decimal("0"), "cgst": Decimal("0"), "sgst": Decimal("0"), "igst": Decimal("0"), "totalTax": Decimal("0")}
        for b in ("0%", "5%", "12%", "18%", "28%", "Other")
    }

    pur_sr = 0
    non_sr = 0

    for exp in ordered:
        eid = str(exp.get("expenseId") or exp.get("receiptId") or "")
        dt_obj = _parse_date(exp.get("invoiceDate"))
        raw_date = _safe_text(exp.get("invoiceDate") or "")
        inv_no = _safe_text(exp.get("invoiceNumber") or "", max_len=40)
        vendor = _safe_text(exp.get("vendorName") or "Unknown Supplier", max_len=80)
        gstin = _safe_text(exp.get("gstin") or "", max_len=20).upper()
        gst_st, _ = _gstin_issue_state(exp)
        pos = derive_place_of_supply(exp)

        taxable = _sdec(exp, "taxableValue")
        if taxable == Decimal("0.00"):
            taxable = _sdec(exp, "subtotal")
        cgst = _sdec(exp, "cgst")
        sgst = _sdec(exp, "sgst")
        igst = _sdec(exp, "igst")
        cess = _sdec(exp, "cess")
        tax = cgst + sgst + igst + cess
        if tax == Decimal("0.00"):
            tax = _sdec(exp, "tax")
        round_off = _sdec(exp, "roundOff")
        total = _sdec(exp, "total")
        if taxable == Decimal("0.00") and total != Decimal("0.00"):
            taxable = total - tax - round_off

        pay_label, paid_amt, bal_amt, due_dt, days_unpaid = _payment_summary_for_exp(
            exp, total, ref_date=ref_date
        )

        clean_name = file_map.get(eid) or _safe_text(exp.get("fileName") or "", max_len=120)

        slabs = _extract_tax_slabs(
            exp,
            taxable_total=taxable,
            cgst_total=cgst,
            sgst_total=sgst,
            igst_total=igst,
            cess_total=cess,
            round_off_total=round_off,
            invoice_total=total,
            paid_total=paid_amt,
            bal_total=bal_amt,
        )

        # Rate-wise aggregation (net of credit/debit notes)
        for sl in slabs:
            r_int = float(sl["rate"])
            if r_int == 0.0:
                bkt = "0%"
            elif r_int == 5.0:
                bkt = "5%"
            elif r_int == 12.0:
                bkt = "12%"
            elif r_int == 18.0:
                bkt = "18%"
            elif r_int == 28.0:
                bkt = "28%"
            else:
                bkt = "Other"
            rate_buckets[bkt]["taxable"] += sl["taxable"]
            rate_buckets[bkt]["cgst"] += sl["cgst"]
            rate_buckets[bkt]["sgst"] += sl["sgst"]
            rate_buckets[bkt]["igst"] += sl["igst"]
            rate_buckets[bkt]["totalTax"] += sl["cgst"] + sl["sgst"] + sl["igst"] + sl["cess"]

        # HSN aggregation (group by HSN/SAC + GST Rate (%))
        li_list = [li for li in (exp.get("lineItems") or []) if isinstance(li, dict)]
        sign = Decimal("-1") if is_credit_document(exp) else Decimal("1")
        li_with_hsn = [li for li in li_list if str(li.get("hsn") or li.get("sac") or li.get("hsnSac") or "").strip()]
        if li_with_hsn:
            sum_li_taxable = sum((abs(_d(li.get("price") or li.get("amount") or li.get("taxableValue"))) for li in li_with_hsn), Decimal("0"))
            for li in li_with_hsn:
                hsn_c = re.sub(r"\s+", "", str(li.get("hsn") or li.get("sac") or li.get("hsnSac") or "").strip())
                desc = _safe_text(li.get("description") or vendor or "Goods / Services", max_len=60)
                uqc = _safe_text(li.get("uqc") or "NOS", max_len=10)
                li_rate = to_decimal(li.get("gstRate") or li.get("rate"))
                if li_rate is None:
                    li_rate = slabs[0]["rate"] if slabs else Decimal("0.00")
                li_rate_f = float(li_rate.quantize(_Q2, rounding=ROUND_HALF_UP))
                li_qty = abs(_d(li.get("quantity") or 1)) * sign
                li_txb = abs(_d(li.get("price") or li.get("amount") or li.get("taxableValue"))) * sign
                share = (abs(li_txb) / sum_li_taxable) if sum_li_taxable > 0 else Decimal("1") / Decimal(len(li_with_hsn))
                li_cgst = (cgst * share).quantize(_Q2, rounding=ROUND_HALF_UP)
                li_sgst = (sgst * share).quantize(_Q2, rounding=ROUND_HALF_UP)
                li_igst = (igst * share).quantize(_Q2, rounding=ROUND_HALF_UP)
                li_cess = (cess * share).quantize(_Q2, rounding=ROUND_HALF_UP)
                hkey = (hsn_c, desc, li_rate_f)
                hr = hsn_agg.setdefault(hkey, {"uqc": uqc, "qty": Decimal("0"), "taxable": Decimal("0"), "cgst": Decimal("0"), "sgst": Decimal("0"), "igst": Decimal("0"), "cess": Decimal("0")})
                hr["qty"] += li_qty
                hr["taxable"] += li_txb
                hr["cgst"] += li_cgst
                hr["sgst"] += li_sgst
                hr["igst"] += li_igst
                hr["cess"] += li_cess
        else:
            bill_hsn = _bill_hsn_codes(exp) or "(Missing HSN)"
            for sl in slabs:
                r_f = float(sl["rate"])
                hkey = (bill_hsn, _safe_text(exp.get("category") or "Purchases", max_len=40), r_f)
                hr = hsn_agg.setdefault(hkey, {"uqc": "NOS", "qty": Decimal("0"), "taxable": Decimal("0"), "cgst": Decimal("0"), "sgst": Decimal("0"), "igst": Decimal("0"), "cess": Decimal("0")})
                hr["qty"] += Decimal("1.00") * sign
                hr["taxable"] += sl["taxable"]
                hr["cgst"] += sl["cgst"]
                hr["sgst"] += sl["sgst"]
                hr["igst"] += sl["igst"]
                hr["cess"] += sl["cess"]

        # Build flags for Notes / Flags
        flags: list[str] = []
        if gst_st == "missing":
            flags.append("Missing Supplier GSTIN")
        elif gst_st != "valid":
            flags.append("Invalid/Unverified Supplier GSTIN")
        if not inv_no:
            flags.append("Missing Invoice No")
        if not _bill_hsn_codes(exp):
            flags.append("Missing HSN/SAC")
        if is_missing_gst_breakup(exp):
            flags.append("Incomplete GST breakup")
        if days_unpaid is not None and days_unpaid >= 150:
            flags.append(f"180-day ITC reversal warning ({days_unpaid} days unpaid)")
        if str(exp.get("status") or "").upper() == "NEEDS_REVIEW":
            flags.append(str(exp.get("autopilotReason") or "Needs review"))
        for iss in exp.get("issues") or []:
            if isinstance(iss, dict) and iss.get("code") in ("SUBTOTAL_TAX_TOTAL_MISMATCH", "TAX_COMPONENT_SUM_MISMATCH", "DUPLICATE_SUSPECTED"):
                flags.append(str(iss["code"]))
        if exp.get("notes"):
            flags.append(_safe_text(exp["notes"], max_len=80))

        # Route to Credit_Debit_Notes vs Expenses_NonStock vs Purchase_Register_GSTR2B
        if is_credit_or_debit_note(exp):
            note_type = "Debit" if is_debit_note(exp) else "Credit"
            cdn_rows.append(
                {
                    "date": dt_obj,
                    "rawDate": raw_date,
                    "noteNo": inv_no,
                    "noteType": note_type,
                    "origInvNo": _safe_text(exp.get("originalInvoiceNumber") or exp.get("refundForInvoiceNumber") or "", max_len=40),
                    "origDate": _parse_date(exp.get("originalInvoiceDate")),
                    "rawOrigDate": _safe_text(exp.get("originalInvoiceDate") or ""),
                    "vendor": vendor,
                    "gstin": gstin,
                    "taxable": taxable,
                    "rate": float(slabs[0]["rate"]) if slabs else 0.0,
                    "cgst": cgst,
                    "sgst": sgst,
                    "igst": igst,
                    "cess": cess,
                    "totalAdj": total,
                    "reason": _safe_text(exp.get("notes") or exp.get("refundReason") or note_type + " note adjustment", max_len=120),
                }
            )
            continue

        is_nonstock = is_non_stock_operating_expense(exp)
        rcm_yes = is_rcm_applicable(exp) if is_nonstock else False
        cat_label = _safe_text(exp.get("category") or "Uncategorised", max_len=40)
        inv_type = _classify_invoice_type(exp, tax)
        cat_lower = cat_label.lower()
        etype_upper = str(exp.get("expenseType") or "").strip().upper()

        has_hard_warn = any(
            isinstance(iss, dict) and iss.get("code") in ("SUBTOTAL_TAX_TOTAL_MISMATCH", "TAX_COMPONENT_SUM_MISMATCH", "DUPLICATE_SUSPECTED")
            for iss in (exp.get("issues") or [])
        )
        if etype_upper == "PERSONAL" or cat_lower in _BLOCKED_ITC_CATEGORIES or (abs(tax) == Decimal("0.00") and inv_type in ("Exempt", "Nil-Rated", "Non-GST")) or gst_st == "missing" or (days_unpaid is not None and days_unpaid >= 180):
            itc_elig = "Ineligible"
        elif gst_st != "valid" or not inv_no or has_hard_warn or str(exp.get("status") or "").upper() == "NEEDS_REVIEW" or (days_unpaid is not None and days_unpaid >= 150):
            itc_elig = "Review"
        else:
            itc_elig = "Eligible"

        needs_amber = (gst_st != "valid") or (not inv_no)

        if is_nonstock:
            non_sr += 1
            sr_val = non_sr
        else:
            pur_sr += 1
            sr_val = pur_sr

        for sl in slabs:
            row_flags = list(flags)
            if sl["slabNote"]:
                row_flags.insert(0, sl["slabNote"])
            dedup_flags = _safe_text(" | ".join(dict.fromkeys(row_flags)), max_len=180)
            row_hsn = _bill_hsn_codes(exp, target_rate=sl["rate"])
            row_obj = {
                "sr": sr_val,
                "date": dt_obj,
                "rawDate": raw_date,
                "inv": inv_no,
                "vendor": vendor,
                "gstin": gstin,
                "invType": inv_type,
                "pos": pos,
                "hsn": row_hsn,
                "taxable": sl["taxable"],
                "rate": float(sl["rate"]),
                "cgst": sl["cgst"],
                "sgst": sl["sgst"],
                "igst": sl["igst"],
                "cess": sl["cess"],
                "roundOff": sl["roundOff"],
                "total": sl["total"],
                "category": cat_label,
                "rcm": "Yes" if rcm_yes else "No",
                "payStatus": pay_label,
                "paid": sl["paid"],
                "bal": sl["balanceDue"],
                "dueDate": due_dt,
                "daysUnpaid": days_unpaid,
                "itc": itc_elig,
                "billFile": clean_name,
                "notes": dedup_flags,
                "highlightAmber": needs_amber,
            }
            if is_nonstock:
                nonstock_rows.append(row_obj)
            else:
                purchase_rows.append(row_obj)

    return {
        "purchaseRows": purchase_rows,
        "nonstockRows": nonstock_rows,
        "cdnRows": cdn_rows,
        "hsnAgg": hsn_agg,
        "rateBuckets": rate_buckets,
        "readiness": readiness,
        "billCount": len(ordered),
    }


def _autofit_columns(ws: Any, headers: list[str] | tuple[str, ...], rows_texts: list[list[Any]], *, min_w: int = 10, max_w: int = 44) -> None:
    widths = [max(min_w, len(str(h)) + 3) for h in headers]
    for r in rows_texts:
        for i, val in enumerate(r):
            if i >= len(widths) or val is None:
                continue
            w = len(str(val)) + 3
            if w > widths[i]:
                widths[i] = min(max_w, w)
    for i, w in enumerate(widths):
        ws.set_column(i, i, min(max_w, w))


def build_purchase_register_csv_bytes(
    expenses: list[dict[str, Any]],
    *,
    bill_file_names: dict[str, str] | None = None,
    reference_date: date | None = None,
) -> bytes:
    """Build flat UTF-8 with BOM CSV matching `Purchase_Register_GSTR2B` for Tally / Busy / Zoho Books."""
    ref_d = reference_date or ist_today()
    data = _collect_bill_rows(expenses, bill_file_names=bill_file_names, ref_date=ref_d)
    rows = data["purchaseRows"] + data["nonstockRows"]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(list(PURCHASE_REGISTER_HEADERS))

    def _safe_csv(v: Any) -> str:
        s = _CTRL_RE.sub(" ", "" if v is None else str(v)).strip()
        if s.startswith(_FORMULA_PREFIXES):
            return f"'{s}"
        return s

    for idx, r in enumerate(rows, start=1):
        d_str = r["date"].strftime("%d-%m-%Y") if r["date"] else r["rawDate"]
        due_str = r["dueDate"].strftime("%d-%m-%Y") if r["dueDate"] else ""
        writer.writerow(
            [
                idx,
                _safe_csv(d_str),
                _safe_csv(r["inv"]),
                _safe_csv(r["vendor"]),
                _safe_csv(r["gstin"]),
                _safe_csv(r["invType"]),
                _safe_csv(r["pos"]),
                _safe_csv(r["hsn"]),
                f"{r['taxable']:.2f}",
                f"{r['rate']:.2f}",
                f"{r['cgst']:.2f}",
                f"{r['sgst']:.2f}",
                f"{r['igst']:.2f}",
                f"{r['cess']:.2f}",
                f"{r['roundOff']:.2f}",
                f"{r['total']:.2f}",
                _safe_csv(r["payStatus"]),
                f"{r['paid']:.2f}",
                f"{r['bal']:.2f}",
                _safe_csv(due_str),
                "" if r["daysUnpaid"] is None else str(r["daysUnpaid"]),
                _safe_csv(r["itc"]),
                _safe_csv(r["billFile"]),
                _safe_csv(r["notes"]),
            ]
        )
    return ("\ufeff" + buf.getvalue()).encode("utf-8", errors="replace")


def build_ca_filing_xlsx_bytes(
    items: list[dict[str, Any]],
    *,
    from_date: str,
    to_date: str,
    status_filter: str = "CONFIRMED",
    setup_info: dict[str, Any] | None = None,
    bill_file_names: dict[str, str] | None = None,
    reference_date: date | None = None,
) -> bytes:
    """Build the 6-sheet CA Filing Excel workbook (`CA_Pack_<YYYY-MM>.xlsx`) using XlsxWriter."""
    import xlsxwriter  # lazy import so Lambda layers without XlsxWriter remain safe

    ref_d = reference_date or ist_today()
    setup = setup_info or {}
    biz_name = _safe_text(setup.get("shopName") or setup.get("businessName") or "", max_len=80)
    user_gstin = _safe_text(setup.get("gstin") or "", max_len=20)
    period_tag = ca_period_tag(from_date, to_date)
    data = _collect_bill_rows(items, bill_file_names=bill_file_names, ref_date=ref_d)

    pur_rows = data["purchaseRows"]
    non_rows = data["nonstockRows"]
    cdn_rows = data["cdnRows"]
    hsn_agg = data["hsnAgg"]
    rate_buckets = data["rateBuckets"]
    readiness = data["readiness"]

    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False})
    wb.set_properties(
        {
            "title": f"CA Filing Pack ({period_tag})",
            "author": "Receipt Agent",
            "company": biz_name or "Receipt Agent",
        }
    )

    f_title = wb.add_format({"font_name": "Calibri", "font_size": 14, "bold": True, "font_color": "#FFFFFF", "bg_color": "#1F2A5C", "valign": "vcenter"})
    f_hdr = wb.add_format({"font_name": "Calibri", "font_size": 10, "bold": True, "font_color": "#FFFFFF", "bg_color": "#1F2A5C", "border": 1, "border_color": "#CBD5E1", "valign": "vcenter", "text_wrap": True})
    f_subhdr = wb.add_format({"font_name": "Calibri", "font_size": 11, "bold": True, "font_color": "#1F2A5C", "bottom": 1, "bottom_color": "#1F2A5C"})
    f_text = wb.add_format({"font_name": "Calibri", "font_size": 10, "border": 1, "border_color": "#E2E8F0", "valign": "vcenter"})
    f_bold = wb.add_format({"font_name": "Calibri", "font_size": 10, "bold": True, "border": 1, "border_color": "#CBD5E1", "bg_color": "#F1F5F9", "valign": "vcenter"})
    f_num = wb.add_format({"font_name": "Calibri", "font_size": 10, "num_format": INR_NUM_FMT, "align": "right", "border": 1, "border_color": "#E2E8F0", "valign": "vcenter"})
    f_num_bold = wb.add_format({"font_name": "Calibri", "font_size": 10, "bold": True, "num_format": INR_NUM_FMT, "align": "right", "top": 2, "bottom": 2, "left": 1, "right": 1, "border_color": "#94A3B8", "bg_color": "#F1F5F9", "valign": "vcenter"})
    f_int = wb.add_format({"font_name": "Calibri", "font_size": 10, "num_format": "#,##0", "align": "right", "border": 1, "border_color": "#E2E8F0", "valign": "vcenter"})
    f_int_bold = wb.add_format({"font_name": "Calibri", "font_size": 10, "bold": True, "num_format": "#,##0", "align": "right", "top": 2, "bottom": 2, "left": 1, "right": 1, "bg_color": "#F1F5F9"})
    f_date = wb.add_format({"font_name": "Calibri", "font_size": 10, "num_format": DDMMYYYY_FMT, "border": 1, "border_color": "#E2E8F0", "valign": "vcenter"})
    f_amber = wb.add_format({"font_name": "Calibri", "font_size": 10, "bg_color": "#FEF3C7", "font_color": "#92400E", "border": 1, "border_color": "#FDE68A", "valign": "vcenter"})
    f_amber_num = wb.add_format({"font_name": "Calibri", "font_size": 10, "num_format": INR_NUM_FMT, "align": "right", "bg_color": "#FEF3C7", "font_color": "#92400E", "border": 1, "border_color": "#FDE68A", "valign": "vcenter"})
    f_amber_int = wb.add_format({"font_name": "Calibri", "font_size": 10, "num_format": "#,##0", "align": "right", "bg_color": "#FEF3C7", "font_color": "#92400E", "border": 1, "border_color": "#FDE68A", "valign": "vcenter"})
    f_amber_date = wb.add_format({"font_name": "Calibri", "font_size": 10, "num_format": DDMMYYYY_FMT, "bg_color": "#FEF3C7", "font_color": "#92400E", "border": 1, "border_color": "#FDE68A", "valign": "vcenter"})

    sheets = {name: wb.add_worksheet(name) for name in CA_FILING_SHEETS}
    sheets["Summary"].set_tab_color("#1F2A5C")
    sheets["Purchase_Register_GSTR2B"].set_tab_color("#2563EB")
    sheets["Expenses_NonStock"].set_tab_color("#0EA5E9")
    sheets["Credit_Debit_Notes"].set_tab_color("#D97706")
    sheets["GSTR3B_Summary"].set_tab_color("#16A34A")
    sheets["HSN_Summary"].set_tab_color("#4F46E5")

    # ------------------------------------------------------------------
    # Sheet 2: Purchase_Register_GSTR2B (exact 24 cols A..X)
    # ------------------------------------------------------------------
    ws_pur = sheets["Purchase_Register_GSTR2B"]
    for c, h in enumerate(PURCHASE_REGISTER_HEADERS):
        ws_pur.write(0, c, h, f_hdr)
    ws_pur.set_row(0, 26)

    pur_fit_rows: list[list[Any]] = []
    for r_i, r in enumerate(pur_rows, start=1):
        hl = r["highlightAmber"]
        ft = f_amber if hl else f_text
        fn = f_amber_num if hl else f_num
        fi = f_amber_int if hl else f_int
        fd = f_amber_date if hl else f_date

        ws_pur.write_number(r_i, 0, r["sr"], fi)
        if r["date"]:
            ws_pur.write_datetime(r_i, 1, datetime.combine(r["date"], datetime.min.time()), fd)
        else:
            ws_pur.write_string(r_i, 1, r["rawDate"], ft)
        ws_pur.write_string(r_i, 2, r["inv"], ft)
        ws_pur.write_string(r_i, 3, r["vendor"], ft)
        ws_pur.write_string(r_i, 4, r["gstin"], ft)
        ws_pur.write_string(r_i, 5, r["invType"], ft)
        ws_pur.write_string(r_i, 6, r["pos"], ft)
        ws_pur.write_string(r_i, 7, r["hsn"], ft)
        ws_pur.write_number(r_i, 8, _f(r["taxable"]), fn)
        ws_pur.write_number(r_i, 9, r["rate"], fn)
        ws_pur.write_number(r_i, 10, _f(r["cgst"]), fn)
        ws_pur.write_number(r_i, 11, _f(r["sgst"]), fn)
        ws_pur.write_number(r_i, 12, _f(r["igst"]), fn)
        ws_pur.write_number(r_i, 13, _f(r["cess"]), fn)
        ws_pur.write_number(r_i, 14, _f(r["roundOff"]), fn)
        ws_pur.write_number(r_i, 15, _f(r["total"]), fn)
        ws_pur.write_string(r_i, 16, r["payStatus"], ft)
        ws_pur.write_number(r_i, 17, _f(r["paid"]), fn)
        ws_pur.write_number(r_i, 18, _f(r["bal"]), fn)
        if r["dueDate"]:
            ws_pur.write_datetime(r_i, 19, datetime.combine(r["dueDate"], datetime.min.time()), fd)
        else:
            ws_pur.write_string(r_i, 19, "", ft)
        if r["daysUnpaid"] is not None:
            ws_pur.write_number(r_i, 20, r["daysUnpaid"], fi)
        else:
            ws_pur.write_string(r_i, 20, "", ft)
        ws_pur.write_string(r_i, 21, r["itc"], ft)
        ws_pur.write_string(r_i, 22, r["billFile"], ft)
        ws_pur.write_string(r_i, 23, r["notes"], ft)

        pur_fit_rows.append(
            [r["sr"], r["rawDate"], r["inv"], r["vendor"], r["gstin"], r["invType"], r["pos"], r["hsn"],
             f"{r['taxable']:.2f}", r["rate"], f"{r['cgst']:.2f}", f"{r['sgst']:.2f}", f"{r['igst']:.2f}",
             f"{r['cess']:.2f}", f"{r['roundOff']:.2f}", f"{r['total']:.2f}", r["payStatus"],
             f"{r['paid']:.2f}", f"{r['bal']:.2f}", "", r["daysUnpaid"], r["itc"], r["billFile"], r["notes"]]
        )

    n_pur = len(pur_rows)
    pur_tot_0 = n_pur + 1 if n_pur > 0 else 1
    pur_tot_excel = pur_tot_0 + 1
    pur_last = max(2, n_pur + 1)

    pur_sum_taxable = sum((r["taxable"] for r in pur_rows), Decimal("0.00"))
    pur_sum_cgst = sum((r["cgst"] for r in pur_rows), Decimal("0.00"))
    pur_sum_sgst = sum((r["sgst"] for r in pur_rows), Decimal("0.00"))
    pur_sum_igst = sum((r["igst"] for r in pur_rows), Decimal("0.00"))
    pur_sum_cess = sum((r["cess"] for r in pur_rows), Decimal("0.00"))
    pur_sum_ro = sum((r["roundOff"] for r in pur_rows), Decimal("0.00"))
    pur_sum_total = sum((r["total"] for r in pur_rows), Decimal("0.00"))
    pur_sum_paid = sum((r["paid"] for r in pur_rows), Decimal("0.00"))
    pur_sum_bal = sum((r["bal"] for r in pur_rows), Decimal("0.00"))

    ws_pur.write_string(pur_tot_0, 0, "Total", f_bold)
    for ci in range(1, len(PURCHASE_REGISTER_HEADERS)):
        ws_pur.write_string(pur_tot_0, ci, "", f_bold)
    for col_idx, col_let, cached in (
        (8, "I", pur_sum_taxable),
        (10, "K", pur_sum_cgst),
        (11, "L", pur_sum_sgst),
        (12, "M", pur_sum_igst),
        (13, "N", pur_sum_cess),
        (14, "O", pur_sum_ro),
        (15, "P", pur_sum_total),
        (17, "R", pur_sum_paid),
        (18, "S", pur_sum_bal),
    ):
        formula = f"=SUM({col_let}2:{col_let}{pur_last})" if n_pur > 0 else "=0"
        ws_pur.write_formula(pur_tot_0, col_idx, formula, f_num_bold, _f(cached))
    ws_pur.freeze_panes(1, 0)
    _autofit_columns(ws_pur, PURCHASE_REGISTER_HEADERS, pur_fit_rows)

    # ------------------------------------------------------------------
    # Sheet 3: Expenses_NonStock (exact 26 cols A..Z)
    # ------------------------------------------------------------------
    ws_non = sheets["Expenses_NonStock"]
    for c, h in enumerate(EXPENSES_NONSTOCK_HEADERS):
        ws_non.write(0, c, h, f_hdr)
    ws_non.set_row(0, 26)

    non_fit_rows: list[list[Any]] = []
    for r_i, r in enumerate(non_rows, start=1):
        hl = r["highlightAmber"]
        ft = f_amber if hl else f_text
        fn = f_amber_num if hl else f_num
        fi = f_amber_int if hl else f_int
        fd = f_amber_date if hl else f_date

        ws_non.write_number(r_i, 0, r["sr"], fi)
        if r["date"]:
            ws_non.write_datetime(r_i, 1, datetime.combine(r["date"], datetime.min.time()), fd)
        else:
            ws_non.write_string(r_i, 1, r["rawDate"], ft)
        ws_non.write_string(r_i, 2, r["inv"], ft)
        ws_non.write_string(r_i, 3, r["vendor"], ft)
        ws_non.write_string(r_i, 4, r["gstin"], ft)
        ws_non.write_string(r_i, 5, r["invType"], ft)
        ws_non.write_string(r_i, 6, r["pos"], ft)
        ws_non.write_string(r_i, 7, r["hsn"], ft)
        ws_non.write_number(r_i, 8, _f(r["taxable"]), fn)
        ws_non.write_number(r_i, 9, r["rate"], fn)
        ws_non.write_number(r_i, 10, _f(r["cgst"]), fn)
        ws_non.write_number(r_i, 11, _f(r["sgst"]), fn)
        ws_non.write_number(r_i, 12, _f(r["igst"]), fn)
        ws_non.write_number(r_i, 13, _f(r["cess"]), fn)
        ws_non.write_number(r_i, 14, _f(r["roundOff"]), fn)
        ws_non.write_number(r_i, 15, _f(r["total"]), fn)
        ws_non.write_string(r_i, 16, r["category"], ft)
        ws_non.write_string(r_i, 17, r["rcm"], ft)
        ws_non.write_string(r_i, 18, r["payStatus"], ft)
        ws_non.write_number(r_i, 19, _f(r["paid"]), fn)
        ws_non.write_number(r_i, 20, _f(r["bal"]), fn)
        if r["dueDate"]:
            ws_non.write_datetime(r_i, 21, datetime.combine(r["dueDate"], datetime.min.time()), fd)
        else:
            ws_non.write_string(r_i, 21, "", ft)
        if r["daysUnpaid"] is not None:
            ws_non.write_number(r_i, 22, r["daysUnpaid"], fi)
        else:
            ws_non.write_string(r_i, 22, "", ft)
        ws_non.write_string(r_i, 23, r["itc"], ft)
        ws_non.write_string(r_i, 24, r["billFile"], ft)
        ws_non.write_string(r_i, 25, r["notes"], ft)

        non_fit_rows.append(
            [r["sr"], r["rawDate"], r["inv"], r["vendor"], r["gstin"], r["invType"], r["pos"], r["hsn"],
             f"{r['taxable']:.2f}", r["rate"], f"{r['cgst']:.2f}", f"{r['sgst']:.2f}", f"{r['igst']:.2f}",
             f"{r['cess']:.2f}", f"{r['roundOff']:.2f}", f"{r['total']:.2f}", r["category"], r["rcm"],
             r["payStatus"], f"{r['paid']:.2f}", f"{r['bal']:.2f}", "", r["daysUnpaid"], r["itc"], r["billFile"], r["notes"]]
        )

    n_non = len(non_rows)
    non_tot_0 = n_non + 1 if n_non > 0 else 1
    non_tot_excel = non_tot_0 + 1
    non_last = max(2, n_non + 1)

    non_sum_taxable = sum((r["taxable"] for r in non_rows), Decimal("0.00"))
    non_sum_cgst = sum((r["cgst"] for r in non_rows), Decimal("0.00"))
    non_sum_sgst = sum((r["sgst"] for r in non_rows), Decimal("0.00"))
    non_sum_igst = sum((r["igst"] for r in non_rows), Decimal("0.00"))
    non_sum_cess = sum((r["cess"] for r in non_rows), Decimal("0.00"))
    non_sum_ro = sum((r["roundOff"] for r in non_rows), Decimal("0.00"))
    non_sum_total = sum((r["total"] for r in non_rows), Decimal("0.00"))
    non_sum_paid = sum((r["paid"] for r in non_rows), Decimal("0.00"))
    non_sum_bal = sum((r["bal"] for r in non_rows), Decimal("0.00"))

    ws_non.write_string(non_tot_0, 0, "Total", f_bold)
    for ci in range(1, len(EXPENSES_NONSTOCK_HEADERS)):
        ws_non.write_string(non_tot_0, ci, "", f_bold)
    for col_idx, col_let, cached in (
        (8, "I", non_sum_taxable),
        (10, "K", non_sum_cgst),
        (11, "L", non_sum_sgst),
        (12, "M", non_sum_igst),
        (13, "N", non_sum_cess),
        (14, "O", non_sum_ro),
        (15, "P", non_sum_total),
        (19, "T", non_sum_paid),
        (20, "U", non_sum_bal),
    ):
        formula = f"=SUM({col_let}2:{col_let}{non_last})" if n_non > 0 else "=0"
        ws_non.write_formula(non_tot_0, col_idx, formula, f_num_bold, _f(cached))
    ws_non.freeze_panes(1, 0)
    _autofit_columns(ws_non, EXPENSES_NONSTOCK_HEADERS, non_fit_rows)

    # ------------------------------------------------------------------
    # Sheet 4: Credit_Debit_Notes (exact 14 cols A..N)
    # ------------------------------------------------------------------
    ws_cdn = sheets["Credit_Debit_Notes"]
    for c, h in enumerate(CREDIT_DEBIT_NOTES_HEADERS):
        ws_cdn.write(0, c, h, f_hdr)
    ws_cdn.set_row(0, 24)

    cdn_fit_rows: list[list[Any]] = []
    n_cdn = len(cdn_rows)
    cdn_sum_taxable = sum((r["taxable"] for r in cdn_rows), Decimal("0.00"))
    cdn_sum_cgst = sum((r["cgst"] for r in cdn_rows), Decimal("0.00"))
    cdn_sum_sgst = sum((r["sgst"] for r in cdn_rows), Decimal("0.00"))
    cdn_sum_igst = sum((r["igst"] for r in cdn_rows), Decimal("0.00"))
    cdn_sum_cess = sum((r["cess"] for r in cdn_rows), Decimal("0.00"))
    cdn_sum_total = sum((r["totalAdj"] for r in cdn_rows), Decimal("0.00"))

    if n_cdn == 0:
        ws_cdn.write_string(1, 0, "No credit/debit notes for this period", f_text)
        cdn_fit_rows.append(["No credit/debit notes for this period"])
        cdn_tot_excel = 2
    else:
        for r_i, cr in enumerate(cdn_rows, start=1):
            if cr["date"]:
                ws_cdn.write_datetime(r_i, 0, datetime.combine(cr["date"], datetime.min.time()), f_date)
            else:
                ws_cdn.write_string(r_i, 0, cr["rawDate"], f_text)
            ws_cdn.write_string(r_i, 1, cr["noteNo"], f_text)
            ws_cdn.write_string(r_i, 2, cr["noteType"], f_text)
            ws_cdn.write_string(r_i, 3, cr["origInvNo"], f_text)
            if cr["origDate"]:
                ws_cdn.write_datetime(r_i, 4, datetime.combine(cr["origDate"], datetime.min.time()), f_date)
            else:
                ws_cdn.write_string(r_i, 4, cr["rawOrigDate"], f_text)
            ws_cdn.write_string(r_i, 5, cr["vendor"], f_text)
            ws_cdn.write_string(r_i, 6, cr["gstin"], f_text)
            ws_cdn.write_number(r_i, 7, _f(cr["taxable"]), f_num)
            ws_cdn.write_number(r_i, 8, cr["rate"], f_num)
            ws_cdn.write_number(r_i, 9, _f(cr["cgst"]), f_num)
            ws_cdn.write_number(r_i, 10, _f(cr["sgst"]), f_num)
            ws_cdn.write_number(r_i, 11, _f(cr["igst"]), f_num)
            ws_cdn.write_number(r_i, 12, _f(cr["totalAdj"]), f_num)
            ws_cdn.write_string(r_i, 13, cr["reason"], f_text)
            cdn_fit_rows.append([cr["rawDate"], cr["noteNo"], cr["noteType"], cr["origInvNo"], cr["rawOrigDate"], cr["vendor"], cr["gstin"], f"{cr['taxable']:.2f}", cr["rate"], f"{cr['cgst']:.2f}", f"{cr['sgst']:.2f}", f"{cr['igst']:.2f}", f"{cr['totalAdj']:.2f}", cr["reason"]])

        cdn_tot_0 = n_cdn + 1
        cdn_tot_excel = cdn_tot_0 + 1
        cdn_last = n_cdn + 1
        ws_cdn.write_string(cdn_tot_0, 0, "Total", f_bold)
        for ci in range(1, len(CREDIT_DEBIT_NOTES_HEADERS)):
            ws_cdn.write_string(cdn_tot_0, ci, "", f_bold)
        for col_idx, col_let, cached in (
            (7, "H", cdn_sum_taxable),
            (9, "J", cdn_sum_cgst),
            (10, "K", cdn_sum_sgst),
            (11, "L", cdn_sum_igst),
            (12, "M", cdn_sum_total),
        ):
            ws_cdn.write_formula(cdn_tot_0, col_idx, f"=SUM({col_let}2:{col_let}{cdn_last})", f_num_bold, _f(cached))
    ws_cdn.freeze_panes(1, 0)
    _autofit_columns(ws_cdn, CREDIT_DEBIT_NOTES_HEADERS, cdn_fit_rows)

    # ------------------------------------------------------------------
    # Sheet 6: HSN_Summary (11 cols A..K)
    # ------------------------------------------------------------------
    ws_hsn = sheets["HSN_Summary"]
    for c, h in enumerate(HSN_SUMMARY_HEADERS):
        ws_hsn.write(0, c, h, f_hdr)
    ws_hsn.set_row(0, 24)

    hsn_sorted = sorted(hsn_agg.items(), key=lambda kv: abs(kv[1]["taxable"]), reverse=True)
    hsn_fit_rows: list[list[Any]] = []
    hsn_tot_qty = Decimal("0.00")
    hsn_tot_taxable = Decimal("0.00")
    hsn_tot_cgst = Decimal("0.00")
    hsn_tot_sgst = Decimal("0.00")
    hsn_tot_igst = Decimal("0.00")
    hsn_tot_cess = Decimal("0.00")
    hsn_tot_tax = Decimal("0.00")

    for r_i, ((hsn_c, desc, rate_f), hv) in enumerate(hsn_sorted, start=1):
        row_tax = hv["cgst"] + hv["sgst"] + hv["igst"] + hv["cess"]
        hsn_tot_qty += hv["qty"]
        hsn_tot_taxable += hv["taxable"]
        hsn_tot_cgst += hv["cgst"]
        hsn_tot_sgst += hv["sgst"]
        hsn_tot_igst += hv["igst"]
        hsn_tot_cess += hv["cess"]
        hsn_tot_tax += row_tax

        ws_hsn.write_string(r_i, 0, hsn_c, f_text)
        ws_hsn.write_string(r_i, 1, desc, f_text)
        ws_hsn.write_string(r_i, 2, hv["uqc"], f_text)
        ws_hsn.write_number(r_i, 3, rate_f, f_num)
        ws_hsn.write_number(r_i, 4, _f(hv["qty"]), f_num)
        ws_hsn.write_number(r_i, 5, _f(hv["taxable"]), f_num)
        ws_hsn.write_number(r_i, 6, _f(hv["cgst"]), f_num)
        ws_hsn.write_number(r_i, 7, _f(hv["sgst"]), f_num)
        ws_hsn.write_number(r_i, 8, _f(hv["igst"]), f_num)
        ws_hsn.write_number(r_i, 9, _f(hv["cess"]), f_num)
        ws_hsn.write_formula(r_i, 10, f"=SUM(G{r_i+1}:J{r_i+1})", f_num, _f(row_tax))
        hsn_fit_rows.append([hsn_c, desc, hv["uqc"], rate_f, f"{hv['qty']:.2f}", f"{hv['taxable']:.2f}", f"{hv['cgst']:.2f}", f"{hv['sgst']:.2f}", f"{hv['igst']:.2f}", f"{hv['cess']:.2f}", f"{row_tax:.2f}"])

    n_hsn = len(hsn_sorted)
    hsn_tot_0 = n_hsn + 1 if n_hsn > 0 else 1
    hsn_last = max(2, n_hsn + 1)
    ws_hsn.write_string(hsn_tot_0, 0, "Total", f_bold)
    for ci in range(1, 4):
        ws_hsn.write_string(hsn_tot_0, ci, "", f_bold)
    for col_idx, col_let, cached in (
        (4, "E", hsn_tot_qty),
        (5, "F", hsn_tot_taxable),
        (6, "G", hsn_tot_cgst),
        (7, "H", hsn_tot_sgst),
        (8, "I", hsn_tot_igst),
        (9, "J", hsn_tot_cess),
        (10, "K", hsn_tot_tax),
    ):
        formula = f"=SUM({col_let}2:{col_let}{hsn_last})" if n_hsn > 0 else "=0"
        ws_hsn.write_formula(hsn_tot_0, col_idx, formula, f_num_bold, _f(cached))
    ws_hsn.write_string(hsn_tot_0 + 2, 0, "Bills Missing HSN/SAC", f_bold)
    ws_hsn.write_number(hsn_tot_0 + 2, 1, readiness["missingHsnCount"], f_int_bold)
    ws_hsn.freeze_panes(1, 0)
    _autofit_columns(ws_hsn, HSN_SUMMARY_HEADERS, hsn_fit_rows)

    # ------------------------------------------------------------------
    # Sheet 5: GSTR3B_Summary
    # ------------------------------------------------------------------
    ws_3b = sheets["GSTR3B_Summary"]
    for c, h in enumerate(GSTR3B_HEADERS):
        ws_3b.write(0, c, h, f_hdr)
    ws_3b.set_row(0, 26)

    rcm_txb = sum((r["taxable"] for r in non_rows if r["rcm"] == "Yes"), Decimal("0.00"))
    rcm_igst = sum((r["igst"] for r in non_rows if r["rcm"] == "Yes"), Decimal("0.00"))
    rcm_cgst = sum((r["cgst"] for r in non_rows if r["rcm"] == "Yes"), Decimal("0.00"))
    rcm_sgst = sum((r["sgst"] for r in non_rows if r["rcm"] == "Yes"), Decimal("0.00"))
    rcm_cess = sum((r["cess"] for r in non_rows if r["rcm"] == "Yes"), Decimal("0.00"))

    p_elig_txb = sum((r["taxable"] for r in pur_rows if r["itc"] == "Eligible"), Decimal("0.00"))
    p_elig_igst = sum((r["igst"] for r in pur_rows if r["itc"] == "Eligible"), Decimal("0.00"))
    p_elig_cgst = sum((r["cgst"] for r in pur_rows if r["itc"] == "Eligible"), Decimal("0.00"))
    p_elig_sgst = sum((r["sgst"] for r in pur_rows if r["itc"] == "Eligible"), Decimal("0.00"))
    p_elig_cess = sum((r["cess"] for r in pur_rows if r["itc"] == "Eligible"), Decimal("0.00"))

    n_elig_txb = sum((r["taxable"] for r in non_rows if r["itc"] == "Eligible" and r["rcm"] == "No"), Decimal("0.00"))
    n_elig_igst = sum((r["igst"] for r in non_rows if r["itc"] == "Eligible" and r["rcm"] == "No"), Decimal("0.00"))
    n_elig_cgst = sum((r["cgst"] for r in non_rows if r["itc"] == "Eligible" and r["rcm"] == "No"), Decimal("0.00"))
    n_elig_sgst = sum((r["sgst"] for r in non_rows if r["itc"] == "Eligible" and r["rcm"] == "No"), Decimal("0.00"))
    n_elig_cess = sum((r["cess"] for r in non_rows if r["itc"] == "Eligible" and r["rcm"] == "No"), Decimal("0.00"))

    tot_4c_txb = rcm_txb + p_elig_txb + n_elig_txb + cdn_sum_taxable
    tot_4c_igst = rcm_igst + p_elig_igst + n_elig_igst + cdn_sum_igst
    tot_4c_cgst = rcm_cgst + p_elig_cgst + n_elig_cgst + cdn_sum_cgst
    tot_4c_sgst = rcm_sgst + p_elig_sgst + n_elig_sgst + cdn_sum_sgst
    tot_4c_cess = rcm_cess + p_elig_cess + n_elig_cess + cdn_sum_cess

    ex_types = ("Exempt", "Nil-Rated", "Non-GST")
    ex_txb = sum((r["taxable"] for r in pur_rows + non_rows if r["invType"] in ex_types), Decimal("0.00"))
    exc_txb = sum((r["taxable"] for r in pur_rows + non_rows if r["itc"] in ("Ineligible", "Review")), Decimal("0.00"))
    exc_igst = sum((r["igst"] for r in pur_rows + non_rows if r["itc"] in ("Ineligible", "Review")), Decimal("0.00"))
    exc_cgst = sum((r["cgst"] for r in pur_rows + non_rows if r["itc"] in ("Ineligible", "Review")), Decimal("0.00"))
    exc_sgst = sum((r["sgst"] for r in pur_rows + non_rows if r["itc"] in ("Ineligible", "Review")), Decimal("0.00"))
    exc_cess = sum((r["cess"] for r in pur_rows + non_rows if r["itc"] in ("Ineligible", "Review")), Decimal("0.00"))

    def _s3b_non_rcm(col_l: str, op_val: str = '"Yes"') -> str:
        if n_non == 0:
            return "=0"
        return f"=SUMIFS(Expenses_NonStock!{col_l}2:{col_l}{non_last},Expenses_NonStock!R2:R{non_last},{op_val})"

    def _s3b_pur_itc(col_l: str, elig: str = '"Eligible"') -> str:
        if n_pur == 0:
            return "=0"
        return f"=SUMIFS(Purchase_Register_GSTR2B!{col_l}2:{col_l}{pur_last},Purchase_Register_GSTR2B!V2:V{pur_last},{elig})"

    def _s3b_non_itc(col_l: str, elig: str = '"Eligible"', rcm_eq: str | None = '"No"') -> str:
        if n_non == 0:
            return "=0"
        if rcm_eq is None:
            return f"=SUMIFS(Expenses_NonStock!{col_l}2:{col_l}{non_last},Expenses_NonStock!X2:X{non_last},{elig})"
        return f"=SUMIFS(Expenses_NonStock!{col_l}2:{col_l}{non_last},Expenses_NonStock!X2:X{non_last},{elig},Expenses_NonStock!R2:R{non_last},{rcm_eq})"

    def _s3b_cdn(col_l: str) -> str:
        if n_cdn == 0:
            return "=0"
        return f"=Credit_Debit_Notes!{col_l}{cdn_tot_excel}"

    def _s3b_exempt_txb() -> str:
        parts: list[str] = []
        for t in ex_types:
            if n_pur > 0:
                parts.append(f'SUMIFS(Purchase_Register_GSTR2B!I2:I{pur_last},Purchase_Register_GSTR2B!F2:F{pur_last},"{t}")')
            if n_non > 0:
                parts.append(f'SUMIFS(Expenses_NonStock!I2:I{non_last},Expenses_NonStock!F2:F{non_last},"{t}")')
        return ("=" + "+".join(parts)) if parts else "=0"

    def _s3b_exceptions(col_l: str) -> str:
        parts: list[str] = []
        for st in ('"Ineligible"', '"Review"'):
            if n_pur > 0:
                parts.append(f"SUMIFS(Purchase_Register_GSTR2B!{col_l}2:{col_l}{pur_last},Purchase_Register_GSTR2B!V2:V{pur_last},{st})")
            if n_non > 0:
                parts.append(f"SUMIFS(Expenses_NonStock!{col_l}2:{col_l}{non_last},Expenses_NonStock!X2:X{non_last},{st})")
        return ("=" + "+".join(parts)) if parts else "=0"

    g3b_rows_spec = [
        # (row_idx 1-based list, section, label, f_txb, f_igst, f_cgst, f_sgst, f_cess, c_vals, is_bold, note)
        ("Table 3.1(d)", "Inward Supplies Liable to Reverse Charge (RCM)",
         _s3b_non_rcm("I"), _s3b_non_rcm("M"), _s3b_non_rcm("K"), _s3b_non_rcm("L"), _s3b_non_rcm("N"),
         (rcm_txb, rcm_igst, rcm_cgst, rcm_sgst, rcm_cess), False, "From Expenses_NonStock where RCM Applicable? = Yes"),
        ("Table 4(A)(3)", "ITC Available on Inward Supplies Liable to Reverse Charge (RCM)",
         "=C2", "=D2", "=E2", "=F2", "=G2",
         (rcm_txb, rcm_igst, rcm_cgst, rcm_sgst, rcm_cess), False, "Subject to cash ledger RCM payment in GSTR-3B"),
        ("Table 4(A)(5) - Purchases", "All Other Eligible ITC (Purchase_Register_GSTR2B)",
         _s3b_pur_itc("I"), _s3b_pur_itc("M"), _s3b_pur_itc("K"), _s3b_pur_itc("L"), _s3b_pur_itc("N"),
         (p_elig_txb, p_elig_igst, p_elig_cgst, p_elig_sgst, p_elig_cess), False, "Eligible B2B inventory/purchase bills (verify vs GSTR-2B)"),
        ("Table 4(A)(5) - Non-Stock", "All Other Eligible ITC (Expenses_NonStock, Non-RCM)",
         _s3b_non_itc("I"), _s3b_non_itc("M"), _s3b_non_itc("K"), _s3b_non_itc("L"), _s3b_non_itc("N"),
         (n_elig_txb, n_elig_igst, n_elig_cgst, n_elig_sgst, n_elig_cess), False, "Eligible operating expense bills (verify vs GSTR-2B)"),
        ("Table 4(B)", "Credit / Debit Note ITC Adjustments (Net)",
         _s3b_cdn("H"), _s3b_cdn("L"), _s3b_cdn("J"), _s3b_cdn("K"), "=0",
         (cdn_sum_taxable, cdn_sum_igst, cdn_sum_cgst, cdn_sum_sgst, Decimal("0.00")), False, "From Credit_Debit_Notes"),
        ("Table 4(C)", "Total Net Eligible ITC Claimable (4(A)(3) + 4(A)(5) + 4(B))",
         "=SUM(C3:C6)", "=SUM(D3:D6)", "=SUM(E3:E6)", "=SUM(F3:F6)", "=SUM(G3:G6)",
         (tot_4c_txb, tot_4c_igst, tot_4c_cgst, tot_4c_sgst, tot_4c_cess), True, "Net Eligible ITC for GSTR-3B Table 4(C)"),
        ("Table 5", "Exempt, Nil-Rated & Non-GST Inward Supplies",
         _s3b_exempt_txb(), "=0", "=0", "=0", "=0",
         (ex_txb, Decimal("0.00"), Decimal("0.00"), Decimal("0.00"), Decimal("0.00")), False, "From Purchase_Register_GSTR2B & Expenses_NonStock"),
        ("Exceptions", "Missing GSTIN / Ineligible / Needs CA Review",
         _s3b_exceptions("I"), _s3b_exceptions("M"), _s3b_exceptions("K"), _s3b_exceptions("L"), _s3b_exceptions("N"),
         (exc_txb, exc_igst, exc_cgst, exc_sgst, exc_cess), False, f"Includes {readiness['missingGstinCount']} missing GSTIN & {readiness['invalidGstinCount']} invalid/unverified GSTIN"),
    ]

    g3b_fit: list[list[Any]] = []
    for r_i, (sec, desc, ft, fi, fc, fs, fce, (ct, ci, cc, cs, cce), is_b, src) in enumerate(g3b_rows_spec, start=1):
        er = r_i + 1
        ftxt = f_bold if is_b else f_text
        famt = f_num_bold if is_b else f_num
        ctot = ci + cc + cs + cce
        ws_3b.write_string(r_i, 0, sec, ftxt)
        ws_3b.write_string(r_i, 1, desc, ftxt)
        ws_3b.write_formula(r_i, 2, ft, famt, _f(ct))
        ws_3b.write_formula(r_i, 3, fi, famt, _f(ci))
        ws_3b.write_formula(r_i, 4, fc, famt, _f(cc))
        ws_3b.write_formula(r_i, 5, fs, famt, _f(cs))
        ws_3b.write_formula(r_i, 6, fce, famt, _f(cce))
        ws_3b.write_formula(r_i, 7, f"=SUM(D{er}:G{er})", famt, _f(ctot))
        ws_3b.write_string(r_i, 8, src, ftxt)
        g3b_fit.append([sec, desc, f"{ct:.2f}", f"{ci:.2f}", f"{cc:.2f}", f"{cs:.2f}", f"{cce:.2f}", f"{ctot:.2f}", src])
    ws_3b.freeze_panes(1, 0)
    _autofit_columns(ws_3b, GSTR3B_HEADERS, g3b_fit)

    # ------------------------------------------------------------------
    # Sheet 1: Summary (Header, KPI Totals, Rate-wise Breakup, Filing Readiness)
    # ------------------------------------------------------------------
    ws_sum = sheets["Summary"]
    ws_sum.merge_range(0, 0, 0, 6, f"Receipt Agent - CA Filing Workbook ({period_tag})", f_title)
    ws_sum.set_row(0, 28)

    meta_rows = [
        ("Business / Shop Name", biz_name or "Not set"),
        ("User GSTIN", user_gstin or "Not set"),
        ("Filing Period", period_tag),
        ("Date Range", f"{from_date} to {to_date}"),
        ("Export Timestamp (IST)", ist_now().strftime("%d-%m-%Y %H:%M:%S IST")),
        ("Scope", "Confirmed bills only" if status_filter.upper() == "CONFIRMED" else "All statuses"),
    ]
    for r_i, (k, v) in enumerate(meta_rows, start=1):
        ws_sum.write_string(r_i, 0, k, f_bold)
        ws_sum.write_string(r_i, 1, str(v), f_text)

    # Totals Summary Block (Cols A-B starting row 8)
    tot_taxable = pur_sum_taxable + non_sum_taxable + cdn_sum_taxable
    tot_cgst = pur_sum_cgst + non_sum_cgst + cdn_sum_cgst
    tot_sgst = pur_sum_sgst + non_sum_sgst + cdn_sum_sgst
    tot_igst = pur_sum_igst + non_sum_igst + cdn_sum_igst
    tot_cess = pur_sum_cess + non_sum_cess + cdn_sum_cess
    tot_tax = tot_cgst + tot_sgst + tot_igst + tot_cess
    tot_grand = pur_sum_total + non_sum_total + cdn_sum_total
    tot_paid = pur_sum_paid + non_sum_paid
    tot_bal = pur_sum_bal + non_sum_bal

    ws_sum.write_string(8, 0, "Period Summary Metric", f_hdr)
    ws_sum.write_string(8, 1, "Value / Amount (INR)", f_hdr)

    def _sum_3(col_p: str, col_c: str | None = None) -> str:
        parts: list[str] = []
        if n_pur > 0:
            parts.append(f"Purchase_Register_GSTR2B!{col_p}{pur_tot_excel}")
        if n_non > 0:
            parts.append(f"Expenses_NonStock!{col_p}{non_tot_excel}")
        if col_c and n_cdn > 0:
            parts.append(f"Credit_Debit_Notes!{col_c}{cdn_tot_excel}")
        return ("=" + "+".join(parts)) if parts else "=0"

    kpi_rows = [
        ("Total Bills", f"={n_pur if n_pur else 0}+{n_non if n_non else 0}+{n_cdn if n_cdn else 0}", len(items), f_int_bold),
        ("Total Taxable Value", _sum_3("I", "H"), _f(tot_taxable), f_num),
        ("Total CGST", _sum_3("K", "J"), _f(tot_cgst), f_num),
        ("Total SGST", _sum_3("L", "K"), _f(tot_sgst), f_num),
        ("Total IGST", _sum_3("M", "L"), _f(tot_igst), f_num),
        ("Total Cess", _sum_3("N", None), _f(tot_cess), f_num),
        ("Total Tax", "=SUM(B12:B15)", _f(tot_tax), f_num_bold),
        ("Grand Total", _sum_3("P", "M"), _f(tot_grand), f_num_bold),
        ("Paid Total", _sum_3("R", None), _f(tot_paid), f_num),
        ("Credit / Udhaar Total (Balance Due)", _sum_3("S", None), _f(tot_bal), f_num),
    ]
    # Note: Expenses_NonStock Paid=T, Bal=U whereas Purchase Paid=R, Bal=S! Fix Paid/Balance formulas accurately:
    kpi_rows[8] = (
        "Paid Total",
        ("=" + "+".join(([f"Purchase_Register_GSTR2B!R{pur_tot_excel}"] if n_pur else []) + ([f"Expenses_NonStock!T{non_tot_excel}"] if n_non else []))) if (n_pur or n_non) else "=0",
        _f(tot_paid),
        f_num,
    )
    kpi_rows[9] = (
        "Credit / Udhaar Total (Balance Due)",
        ("=" + "+".join(([f"Purchase_Register_GSTR2B!S{pur_tot_excel}"] if n_pur else []) + ([f"Expenses_NonStock!U{non_tot_excel}"] if n_non else []))) if (n_pur or n_non) else "=0",
        _f(tot_bal),
        f_num_bold,
    )
    for off, (lbl, form, cval, fmt) in enumerate(kpi_rows, start=9):
        is_b = fmt in (f_num_bold, f_int_bold)
        ws_sum.write_string(off, 0, lbl, f_bold if is_b else f_text)
        ws_sum.write_formula(off, 1, form, fmt, cval)

    # Rate-wise GST Breakup Table (Cols D-I starting row 8: rows 9..14 = 0%, 5%, 12%, 18%, 28%, Other; row 15 = Total)
    rate_hdrs = ["GST Rate (%)", "Taxable Value", "CGST", "SGST", "IGST", "Total GST"]
    for c_off, h in enumerate(rate_hdrs):
        ws_sum.write_string(8, 3 + c_off, h, f_hdr)

    rate_specs = (("0%", 0), ("5%", 5), ("12%", 12), ("18%", 18), ("28%", 28))
    for idx_r, (b_lbl, r_num) in enumerate(rate_specs, start=9):
        er = idx_r + 1
        ba = rate_buckets[b_lbl]
        ws_sum.write_string(idx_r, 3, b_lbl, f_text)
        for c_off, col_l, key_n in ((4, "I", "taxable"), (5, "K", "cgst"), (6, "L", "sgst"), (7, "M", "igst")):
            parts: list[str] = []
            if n_pur > 0:
                parts.append(f"SUMIFS(Purchase_Register_GSTR2B!{col_l}2:{col_l}{pur_last},Purchase_Register_GSTR2B!J2:J{pur_last},{r_num})")
            if n_non > 0:
                parts.append(f"SUMIFS(Expenses_NonStock!{col_l}2:{col_l}{non_last},Expenses_NonStock!J2:J{non_last},{r_num})")
            if n_cdn > 0:
                cdn_col = {"taxable": "H", "cgst": "J", "sgst": "K", "igst": "L"}[key_n]
                parts.append(f"SUMIFS(Credit_Debit_Notes!{cdn_col}2:{cdn_col}{n_cdn+1},Credit_Debit_Notes!I2:I{n_cdn+1},{r_num})")
            form = ("=" + "+".join(parts)) if parts else "=0"
            ws_sum.write_formula(idx_r, c_off, form, f_num, _f(ba[key_n]))
        ws_sum.write_formula(idx_r, 8, f"=SUM(F{er}:H{er})", f_num, _f(ba["cgst"] + ba["sgst"] + ba["igst"]))

    # Row 14 (0-based 14, Excel 15): Other non-standard rates if present
    other_ba = rate_buckets["Other"]
    other_tax_sum = other_ba["cgst"] + other_ba["sgst"] + other_ba["igst"]
    ws_sum.write_string(14, 3, "Other", f_text)
    ws_sum.write_formula(14, 4, "=B11-SUM(E10:E14)", f_num, _f(other_ba["taxable"]))
    ws_sum.write_formula(14, 5, "=B12-SUM(F10:F14)", f_num, _f(other_ba["cgst"]))
    ws_sum.write_formula(14, 6, "=B13-SUM(G10:G14)", f_num, _f(other_ba["sgst"]))
    ws_sum.write_formula(14, 7, "=B14-SUM(H10:H14)", f_num, _f(other_ba["igst"]))
    ws_sum.write_formula(14, 8, "=SUM(F15:H15)", f_num, _f(other_tax_sum))

    # Row 15 (0-based 15, Excel 16): Bold Total Row for Rate-wise Breakup
    ws_sum.write_string(15, 3, "Total", f_bold)
    ws_sum.write_formula(15, 4, "=SUM(E10:E15)", f_num_bold, _f(tot_taxable))
    ws_sum.write_formula(15, 5, "=SUM(F10:F15)", f_num_bold, _f(tot_cgst))
    ws_sum.write_formula(15, 6, "=SUM(G10:G15)", f_num_bold, _f(tot_sgst))
    ws_sum.write_formula(15, 7, "=SUM(H10:H15)", f_num_bold, _f(tot_igst))
    ws_sum.write_formula(15, 8, "=SUM(I10:I15)", f_num_bold, _f(tot_cgst + tot_sgst + tot_igst))

    # Filing Readiness Checklist (Cols A-B starting row 21)
    ws_sum.write_string(20, 0, "CA Filing Readiness Checklist", f_hdr)
    ws_sum.write_string(20, 1, "Count", f_hdr)
    checklist = [
        ("Bills Missing Supplier GSTIN", readiness["missingGstinCount"]),
        ("Bills with Invalid / Unverified Supplier GSTIN", readiness["invalidGstinCount"]),
        ("Bills Missing Invoice Number", readiness["missingInvoiceNumberCount"]),
        ("Bills Missing HSN/SAC", readiness["missingHsnCount"]),
        ("Unpaid / Credit Bills (180-day ITC tracking)", readiness["creditBillsCount"]),
        ("Unpaid >= 150 Days (180-day Reversal Risk)", readiness["unpaidOver150DaysCount"]),
        ("Non-Stock Expenses Subject to RCM", readiness["rcmCount"]),
        ("Credit / Debit Notes Included", readiness["creditNotesCount"]),
    ]
    for off, (clbl, cnt) in enumerate(checklist, start=21):
        ws_sum.write_string(off, 0, clbl, f_amber if cnt > 0 else f_text)
        ws_sum.write_number(off, 1, cnt, f_amber_int if cnt > 0 else f_int)

    ws_sum.write_string(30, 0, f"Note: {EXPORT_DISCLAIMER}", f_text)
    ws_sum.freeze_panes(9, 0)
    for c_idx, w in enumerate((38, 22, 4, 15, 16, 14, 14, 14, 15)):
        ws_sum.set_column(c_idx, c_idx, w)

    wb.close()
    return buf.getvalue()
