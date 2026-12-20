"""One-Tap Outputs: batch sessions, CA GST pack helpers, employee reimbursement, and exact Decimal splits."""

from __future__ import annotations

import io
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from export_workbook import sanitize_csv_text as csv_safe_cell
from guidance_engine import format_inr_short
from validation import is_valid_gstin


def validate_gstin(gstin: str | None) -> bool:
    return bool(is_valid_gstin(gstin)[0])
from vendor_key import normalize_vendor_key

DEFAULT_NON_REIMBURSABLE_KEYWORDS: tuple[str, ...] = (
    "alcohol",
    "liquor",
    "beer",
    "wine",
    "whisky",
    "vodka",
    "bar",
    "cigarette",
    "tobacco",
    "smoke",
)

_INJECTION_RE = re.compile(
    r"(?:ignore\s+(?:all\s+|previous\s+)?instructions|system\s*:|assistant\s*:|<\|.*?\|>|drop\s+table|delete\s+all)",
    re.IGNORECASE,
)


def _d(val: Any) -> Decimal:
    try:
        return Decimal(str(val))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0.00")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def sanitize_person_name(raw: str) -> str:
    cleaned = _INJECTION_RE.sub("", str(raw or ""))
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", cleaned)
    cleaned = re.sub(r"[^A-Za-z0-9\u0900-\u097F ._-]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:40]


def compute_batch_dup_key(vendor_name: str | None, invoice_date: str | None, total: Any) -> str:
    vk = normalize_vendor_key(vendor_name) or "unknown"
    dt = str(invoice_date or "").strip()[:10] or "nodate"
    tot = str(_q2(_d(total)))
    return f"{vk}|{dt}|{tot}"


def should_auto_close_batch(last_activity_epoch: int, now_epoch: int, quiet_seconds: int = 90) -> bool:
    if last_activity_epoch <= 0:
        return False
    return (now_epoch - last_activity_epoch) >= max(1, int(quiet_seconds))


def summarize_batch_progress(items: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(items)
    read_count = 0
    needs_look = 0
    processing = 0
    failed = 0

    for it in items:
        st = str(it.get("status") or "").upper()
        exp_st = str(it.get("expenseStatus") or "").upper()
        if st == "FAILED":
            failed += 1
            needs_look += 1
        elif st in ("PROCESSED", "EXTRACTED"):
            read_count += 1
            if exp_st == "NEEDS_REVIEW" or it.get("needsReview"):
                needs_look += 1
        else:
            processing += 1

    parts = [f"{total} bill{'s' if total != 1 else ''} received", f"{read_count} read"]
    if needs_look > 0:
        parts.append(f"{needs_look} needs a look")
    if processing > 0:
        parts.append(f"{processing} processing")

    return {
        "total": total,
        "read": read_count,
        "needsLook": needs_look,
        "processing": processing,
        "failed": failed,
        "summaryText": ", ".join(parts),
    }


def itc_eligibility_heuristic(expense: dict[str, Any]) -> str:
    """
    Heuristic-only ITC eligibility tag for CA review.
    Never claims legal or tax accuracy.
    """
    gstin = str(expense.get("gstin") or "").strip().upper()
    if not gstin:
        return "NEEDS_INFO (for CA review)"
    if not expense.get("gstinVerified") and (expense.get("gstinWarning") or not validate_gstin(gstin)):
        return "NEEDS_CHECKING (GSTIN unverified — for CA review)"
    exp_issues = expense.get("issues") or []
    if not expense.get("taxVerified") and (
        expense.get("taxBreakupIssueCode") == "TAX_BREAKUP_INCOMPLETE"
        or bool(expense.get("taxBreakupWarning"))
        or any(isinstance(i, dict) and i.get("code") == "TAX_BREAKUP_INCOMPLETE" for i in exp_issues)
    ):
        return "NEEDS_CHECKING (Tax breakup incomplete — for CA review)"
    cat = str(expense.get("category") or "").lower()
    if any(k in cat for k in ("food", "entertainment", "personal")):
        return "RESTRICTED_CHECK (for CA review)"
    return "ELIGIBLE_CANDIDATE (for CA review)"


def build_batch_gst_pack_extras(expenses: list[dict[str, Any]]) -> dict[str, Any]:
    """Build CA-ready GST breakup by rate, vendor GSTIN validity list, and attention items."""
    by_rate: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: {"taxable": Decimal("0"), "cgst": Decimal("0"), "sgst": Decimal("0"), "igst": Decimal("0")}
    )
    vendors_map: dict[str, dict[str, Any]] = {}
    missing_gstin: list[dict[str, Any]] = []
    needs_attention: list[dict[str, Any]] = []

    for exp in expenses:
        eid = str(exp.get("expenseId") or "")
        vendor = str(exp.get("vendorName") or "Unknown")
        gstin = str(exp.get("gstin") or "").strip().upper()
        total = _q2(_d(exp.get("total")))
        taxable = _q2(_d(exp.get("taxableValue") or exp.get("subtotal") or "0"))
        cgst = _q2(_d(exp.get("cgst") or "0"))
        sgst = _q2(_d(exp.get("sgst") or "0"))
        igst = _q2(_d(exp.get("igst") or "0"))
        rates = exp.get("rates") or {}

        if total <= Decimal("0"):
            needs_attention.append({"expenseId": eid, "vendorName": vendor, "issue": "Missing or zero total"})
        if not gstin:
            missing_gstin.append({"expenseId": eid, "vendorName": vendor, "total": str(total)})
            needs_attention.append({"expenseId": eid, "vendorName": vendor, "issue": "Missing GSTIN"})
        else:
            valid = validate_gstin(gstin)
            vendors_map[gstin] = {"gstin": gstin, "vendorName": vendor, "valid": valid}
            if not valid:
                needs_attention.append({"expenseId": eid, "vendorName": vendor, "issue": f"Invalid GSTIN format/checksum ({gstin})"})

        if cgst + sgst + igst == Decimal("0") and _d(exp.get("tax")) > Decimal("0"):
            needs_attention.append({"expenseId": eid, "vendorName": vendor, "issue": "Missing CGST/SGST/IGST breakup"})

        rate_label = "Unspecified"
        if rates.get("igst"):
            rate_label = f"{rates['igst']}% IGST"
        elif rates.get("cgst") or rates.get("sgst"):
            r_tot = _d(rates.get("cgst") or 0) + _d(rates.get("sgst") or 0)
            rate_label = f"{r_tot}% CGST+SGST"

        by_rate[rate_label]["taxable"] += taxable
        by_rate[rate_label]["cgst"] += cgst
        by_rate[rate_label]["sgst"] += sgst
        by_rate[rate_label]["igst"] += igst

    return {
        "needsAttention": needs_attention,
        "byRate": [
            {
                "rate": k,
                "taxable": str(_q2(v["taxable"])),
                "cgst": str(_q2(v["cgst"])),
                "sgst": str(_q2(v["sgst"])),
                "igst": str(_q2(v["igst"])),
            }
            for k, v in sorted(by_rate.items())
        ],
        "vendorGstins": list(vendors_map.values()),
        "missingGstin": missing_gstin,
        "disclaimer": "Heuristic summary for CA review only. Not legal or tax filing advice.",
    }


def build_reimbursement_summary(
    expenses: list[dict[str, Any]],
    *,
    employee_name: str = "",
    purpose: str = "",
    trip_dates: str = "",
    non_reimbursable_keywords: list[str] | None = None,
    per_diem: Decimal | None = None,
) -> dict[str, Any]:
    """Group expenses by category and day, flag non-reimbursable items, and compare per diem."""
    kw_list = [
        str(k).strip().lower()
        for k in (non_reimbursable_keywords or DEFAULT_NON_REIMBURSABLE_KEYWORDS)
        if str(k).strip()
    ]

    by_category: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    by_day: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    flagged_items: list[dict[str, Any]] = []
    claim_rows: list[dict[str, Any]] = []

    gross_total = Decimal("0.00")
    eligible_total = Decimal("0.00")

    for exp in expenses:
        amt = _q2(_d(exp.get("total")))
        cat = str(exp.get("category") or "Other")
        inv_date = str(exp.get("invoiceDate") or "Unknown")[:10]
        vendor = str(exp.get("vendorName") or "Unknown")
        line_text = " ".join(str(li.get("description") or "") for li in (exp.get("lineItems") or []))
        search_blob = f"{vendor} {cat} {exp.get('notes') or ''} {line_text}".lower()

        matched_kw = next((kw for kw in kw_list if kw in search_blob), None)
        is_flagged = matched_kw is not None

        gross_total += amt
        if not is_flagged:
            eligible_total += amt
        else:
            flagged_items.append(
                {
                    "expenseId": exp.get("expenseId"),
                    "vendorName": vendor,
                    "amount": str(amt),
                    "reason": f"Matches non-reimbursable rule '{matched_kw}'",
                }
            )

        by_category[cat] += amt
        by_day[inv_date] += amt
        claim_rows.append(
            {
                "expenseId": exp.get("expenseId"),
                "date": inv_date,
                "vendorName": vendor,
                "category": cat,
                "amount": str(amt),
                "reimbursableFlag": "FLAGGED" if is_flagged else "ELIGIBLE",
                "flagReason": f"Matched '{matched_kw}'" if matched_kw else "",
            }
        )

    per_diem_comparison: dict[str, Any] | None = None
    if per_diem is not None and _q2(per_diem) > Decimal("0.00"):
        num_days = max(1, len([d for d in by_day if d != "Unknown"]))
        allowance = _q2(_q2(per_diem) * Decimal(num_days))
        diff = _q2(eligible_total - allowance)
        per_diem_comparison = {
            "perDiemRate": str(_q2(per_diem)),
            "daysCount": num_days,
            "totalAllowance": str(allowance),
            "eligibleClaim": str(_q2(eligible_total)),
            "variance": str(diff),
            "withinPerDiem": eligible_total <= allowance,
        }

    return {
        "employeeName": sanitize_person_name(employee_name),
        "purpose": str(purpose or "").strip()[:120],
        "tripDates": str(trip_dates or "").strip()[:60],
        "grossTotal": str(_q2(gross_total)),
        "eligibleTotal": str(_q2(eligible_total)),
        "flaggedCount": len(flagged_items),
        "flaggedItems": flagged_items,
        "byCategory": [{"category": k, "total": str(_q2(v))} for k, v in sorted(by_category.items())],
        "byDay": [{"date": k, "total": str(_q2(v))} for k, v in sorted(by_day.items())],
        "rows": claim_rows,
        "perDiemComparison": per_diem_comparison,
    }


def render_reimbursement_xlsx(summary: dict[str, Any]) -> bytes:
    """Build a formula-injection-safe XLSX claim workbook."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Reimbursement Claim"

    bold = Font(bold=True)
    ws.append(["Employee", csv_safe_cell(summary.get("employeeName") or "—")])
    ws.append(["Purpose", csv_safe_cell(summary.get("purpose") or "—")])
    ws.append(["Trip Dates", csv_safe_cell(summary.get("tripDates") or "—")])
    ws.append(["Eligible Total (INR)", summary.get("eligibleTotal", "0.00")])
    ws.append(["Gross Total (INR)", summary.get("grossTotal", "0.00")])
    ws.append([])

    headers = ["Date", "Vendor", "Category", "Amount (INR)", "Status", "Flag Reason", "Expense ID"]
    ws.append(headers)
    for cell in ws[ws.max_row]:
        cell.font = bold

    for r in summary.get("rows") or []:
        ws.append(
            [
                csv_safe_cell(r.get("date")),
                csv_safe_cell(r.get("vendorName")),
                csv_safe_cell(r.get("category")),
                r.get("amount"),
                csv_safe_cell(r.get("reimbursableFlag")),
                csv_safe_cell(r.get("flagReason")),
                csv_safe_cell(r.get("expenseId")),
            ]
        )

    ws_cat = wb.create_sheet("By Category")
    ws_cat.append(["Category", "Total (INR)"])
    for row in summary.get("byCategory") or []:
        ws_cat.append([csv_safe_cell(row["category"]), row["total"]])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def parse_split_instruction(text: str) -> dict[str, Any]:
    """
    Parse split instructions like 'split with Rahul and Priya' or 'Aman 50, rest equal'.
    Strict validation; strips prompt-injection text.
    """
    cleaned = _INJECTION_RE.sub("", str(text or "")).strip()
    if not cleaned:
        raise ValueError("Please specify participants (e.g. 'split with Rahul and Priya').")

    fixed_shares: dict[str, Decimal] = {}
    participants: list[str] = []

    # Pattern 1: "<Name> <amount>, rest equal"
    m_fixed = re.findall(r"\b([A-Za-z\u0900-\u097F][A-Za-z0-9\u0900-\u097F_-]{1,25})\s+(?:₹|rs\.?\s*)?(\d+(?:\.\d{1,2})?)\b", cleaned, flags=re.IGNORECASE)
    for raw_name, raw_amt in m_fixed:
        if raw_name.lower() in ("split", "with", "rest", "equal", "and", "by", "for"):
            continue
        name = sanitize_person_name(raw_name)
        if name:
            fixed_shares[name] = _q2(Decimal(raw_amt))
            if name not in participants:
                participants.append(name)

    # Pattern 2: "split with A, B and C"
    body = re.sub(r"^(?:split\s+(?:with|between|among)\s+|with\s+)", "", cleaned, flags=re.IGNORECASE)
    body = re.sub(r"\brest\s+equal(?:\s+(?:with|between|among))?\b", "", body, flags=re.IGNORECASE)
    for part in re.split(r"[,&]|\band\b", body, flags=re.IGNORECASE):
        token = re.sub(r"\b\d+(?:\.\d{1,2})?\b", "", part).strip()
        name = sanitize_person_name(token)
        if name and name.lower() not in ("split", "with", "rest", "equal", "other", "all") and name not in participants:
            participants.append(name)

    if len(participants) < 2 and fixed_shares:
        # Ensure at least "Me" + named person if only one person given with fixed share
        if "Me" not in participants:
            participants.insert(0, "Me")

    if not participants:
        raise ValueError("Could not identify participant names. Try 'split with Rahul and Priya'.")

    return {
        "participants": participants,
        "rule": "fixed_plus_equal" if fixed_shares else "equal",
        "fixedShares": {k: str(v) for k, v in fixed_shares.items()},
    }


def compute_split_shares(
    expenses: list[dict[str, Any]],
    participants: list[str],
    *,
    fixed_shares: dict[str, Decimal] | None = None,
    exclusions: dict[str, list[str]] | None = None,
    paid_by: dict[str, Decimal] | None = None,
) -> dict[str, Any]:
    """
    Exact Decimal split with deterministic paise remainder allocation.
    Guarantees sum(shares.values()) == total and sum(transfers) balances debts to zero.
    """
    clean_people = [sanitize_person_name(p) for p in participants if sanitize_person_name(p)]
    # Deduplicate preserving order
    seen: set[str] = set()
    people: list[str] = []
    for p in clean_people:
        if p not in seen:
            seen.add(p)
            people.append(p)

    if not people:
        raise ValueError("At least one participant is required.")

    shares: dict[str, Decimal] = {p: Decimal("0.00") for p in people}
    excl_map = exclusions or {}
    total_amount = Decimal("0.00")

    if fixed_shares:
        fixed_total = sum((_q2(v) for v in fixed_shares.values()), Decimal("0.00"))
        total_amount = sum((_q2(_d(e.get("total"))) for e in expenses), Decimal("0.00"))
        if fixed_total > total_amount:
            raise ValueError("Fixed shares exceed total amount.")
        for name, amt in fixed_shares.items():
            if name in shares:
                shares[name] += _q2(amt)
        rem_people = [p for p in people if p not in fixed_shares] or people
        remaining = _q2(total_amount - fixed_total)
        total_paise = int((remaining * 100).to_integral_value())
        base_paise, extra_paise = divmod(total_paise, len(rem_people))
        for idx, p in enumerate(rem_people):
            p_paise = base_paise + (1 if idx < extra_paise else 0)
            shares[p] = _q2(shares[p] + Decimal(p_paise) / Decimal("100"))
    else:
        for exp in expenses:
            eid = str(exp.get("expenseId") or "")
            amt = _q2(_d(exp.get("total")))
            total_amount = _q2(total_amount + amt)
            excluded = {sanitize_person_name(x) for x in (excl_map.get(eid) or [])}
            eligible = [p for p in people if p not in excluded]
            if not eligible:
                eligible = people
            paise = int((amt * 100).to_integral_value())
            base_p, extra_p = divmod(paise, len(eligible))
            for idx, p in enumerate(eligible):
                p_paise = base_p + (1 if idx < extra_p else 0)
                shares[p] = _q2(shares[p] + Decimal(p_paise) / Decimal("100"))

    # Paid by mapping (default: first participant paid the full total)
    paid_map: dict[str, Decimal] = {p: Decimal("0.00") for p in people}
    if paid_by:
        for p, v in paid_by.items():
            if p in paid_map:
                paid_map[p] = _q2(v)
    else:
        paid_map[people[0]] = total_amount

    # Net balance = paid - share (+ means owed money, - means owes money)
    net_balances = {p: _q2(paid_map[p] - shares[p]) for p in people}
    transfers = simplify_debts(net_balances)

    share_lines = [f"Total: {format_inr_short(total_amount)}"]
    for t in transfers:
        share_lines.append(f"{t['from']} pays {format_inr_short(t['amount'])} to {t['to']}")
    if not transfers:
        share_lines.append("All settled — no transfers needed.")

    upi_lines = [
        f"{t['from']} -> {t['to']}: upi://pay?pa=merchant@upi&pn={t['to']}&am={t['amount']}&cu=INR&tn=TripSplit"
        for t in transfers
    ]

    return {
        "participants": people,
        "total": str(_q2(total_amount)),
        "shares": {k: str(_q2(v)) for k, v in shares.items()},
        "paidBy": {k: str(_q2(v)) for k, v in paid_map.items()},
        "netBalances": {k: str(_q2(v)) for k, v in net_balances.items()},
        "transfers": transfers,
        "shareText": "\n".join(share_lines),
        "upiText": "\n".join(upi_lines),
    }


def simplify_debts(net_balances: dict[str, Decimal]) -> list[dict[str, str]]:
    """Minimum-transfer debt simplification algorithm in Decimal."""
    debtors: list[list[Any]] = []
    creditors: list[list[Any]] = []
    for person, bal in sorted(net_balances.items()):
        q = _q2(bal)
        if q < Decimal("0.00"):
            debtors.append([person, -q])
        elif q > Decimal("0.00"):
            creditors.append([person, q])

    debtors.sort(key=lambda x: (-x[1], x[0]))
    creditors.sort(key=lambda x: (-x[1], x[0]))

    transfers: list[dict[str, str]] = []
    i = 0
    j = 0
    while i < len(debtors) and j < len(creditors):
        d_name, d_amt = debtors[i]
        c_name, c_amt = creditors[j]
        settle = min(d_amt, c_amt)
        if settle > Decimal("0.00"):
            transfers.append({"from": d_name, "to": c_name, "amount": str(_q2(settle))})
        debtors[i][1] = _q2(d_amt - settle)
        creditors[j][1] = _q2(c_amt - settle)
        if debtors[i][1] == Decimal("0.00"):
            i += 1
        if creditors[j][1] == Decimal("0.00"):
            j += 1

    return transfers
