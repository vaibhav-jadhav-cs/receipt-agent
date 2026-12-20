"""Deterministic analytics, Indian FY/IST date math, GST summary, and aggregation helpers.

All monetary calculations strictly use Decimal and never sum across distinct currencies.
"""

from __future__ import annotations

import calendar
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from config import (
    BUDGET_TOTAL_KEY,
    CREDIT_DOCUMENT_TYPES,
    DEFAULT_BUDGET_ALERT_PERCENT,
    DEFAULT_CURRENCY,
    GST_DISCLAIMER,
    INCLUDED_ANALYTICS_STATUSES,
    IST_TIMEZONE_NAME,
)

try:
    IST_TZ = ZoneInfo(IST_TIMEZONE_NAME)
except ZoneInfoNotFoundError:  # Windows environments without tzdata
    IST_TZ = timezone(timedelta(hours=5, minutes=30))

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_FY_YEAR_RE = re.compile(r"^(?:fy\s*)?(\d{4})(?:\s*[-/]\s*\d{2,4})?$", re.IGNORECASE)
_LAST_DAYS_RE = re.compile(r"\blast\s+(\d+)\s+days?\b", re.IGNORECASE)
_QUANT_2DP = Decimal("0.01")


def ist_now(now: datetime | None = None) -> datetime:
    """Return the current or supplied datetime converted to Asia/Kolkata."""
    base = now or datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return base.astimezone(IST_TZ)


def ist_today(now: datetime | None = None) -> date:
    """Return today's calendar date in Asia/Kolkata."""
    return ist_now(now).date()


def to_decimal(val: Any) -> Decimal | None:
    """Safely convert strings, ints, or Decimals to finite Decimal (never float math)."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    try:
        dec = Decimal(str(val).strip())
        return dec if dec.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def fmt_money(val: Decimal) -> str:
    """Format Decimal monetary value cleanly with 2 decimal places."""
    return format(val.quantize(_QUANT_2DP, rounding=ROUND_HALF_UP), "f")


def fmt_indian_number(val: Any) -> str:
    """
    Format a numeric/Decimal value using Indian digit grouping (e.g. 1,23,456.50).
    Shared across Excel exports, monthly summaries, and alert emails.
    """
    dec = to_decimal(val)
    if dec is None:
        return "0.00"
    q = dec.quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)
    neg = q < Decimal("0")
    q_abs = abs(q)
    whole_str, frac_str = format(q_abs, "f").split(".")
    if len(whole_str) > 3:
        last3 = whole_str[-3:]
        head = whole_str[:-3]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        grouped_whole = ",".join(groups) + "," + last3
    else:
        grouped_whole = whole_str
    prefix = "-" if neg else ""
    return f"{prefix}{grouped_whole}.{frac_str}"


def fmt_indian_currency(val: Any, currency: str = DEFAULT_CURRENCY) -> str:
    """Format currency amount using Indian digit grouping when INR (or plain 2dp commas otherwise)."""
    cur = normalize_currency(currency)
    if cur == "INR":
        return f"INR {fmt_indian_number(val)}"
    dec = to_decimal(val)
    if dec is None:
        return f"{cur} 0.00"
    q = dec.quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)
    return f"{cur} {q:,.2f}"


def is_credit_document(doc: dict[str, Any] | None) -> bool:
    """Return True if documentType is CREDIT_NOTE or RETURN."""
    if not isinstance(doc, dict):
        return False
    dt = str(doc.get("documentType") or "INVOICE").strip().upper()
    return dt in CREDIT_DOCUMENT_TYPES


def signed_expense_amount(doc: dict[str, Any], field: str = "total") -> Decimal | None:
    """Return positive Decimal for INVOICE/OTHER and negative `-abs(val)` for CREDIT_NOTE/RETURN."""
    dec = to_decimal(doc.get(field))
    if dec is None:
        return None
    return -abs(dec) if is_credit_document(doc) else dec


def parse_iso_date(raw: str | None) -> date:
    """Parse strict yyyy-mm-dd ISO date string."""
    if not isinstance(raw, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw.strip()):
        raise ValueError("Date must be in yyyy-mm-dd format.")
    return date.fromisoformat(raw.strip())


def month_range(month_str: str) -> tuple[str, str]:
    """Return inclusive (first_day, last_day) ISO dates for `YYYY-MM`."""
    match = _MONTH_RE.match((month_str or "").strip())
    if not match:
        raise ValueError("month must be in YYYY-MM format (e.g. 2026-12).")
    year = int(match.group(1))
    month = int(match.group(2))
    last_day = calendar.monthrange(year, month)[1]
    return f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{last_day:02d}"


def financial_year_range(year: int) -> tuple[str, str]:
    """
    Return inclusive (from_date, to_date) for an Indian financial year
    starting April 1 of `year` and ending March 31 of `year + 1`.
    """
    if isinstance(year, bool) or not isinstance(year, int) or year < 2000 or year > 2100:
        raise ValueError("Financial year must be a 4-digit year between 2000 and 2100.")
    return f"{year:04d}-04-01", f"{year + 1:04d}-03-31"


def current_financial_year_start(today: date | None = None) -> int:
    """Return the starting calendar year of the current Indian financial year."""
    ref = today or ist_today()
    return ref.year if ref.month >= 4 else ref.year - 1


def current_fy_quarter_range(today: date | None = None, *, offset_quarters: int = 0) -> tuple[str, str]:
    """Compute inclusive start/end dates for the Indian FY quarter (Apr-Jun, Jul-Sep, Oct-Dec, Jan-Mar)."""
    ref = today or ist_today()
    # Map calendar month 1..12 into 0-based quarter index within calendar year
    cal_q_start_month = ((ref.month - 1) // 3) * 3 + 1
    total_quarters = (ref.year * 4) + ((cal_q_start_month - 1) // 3) + offset_quarters
    q_year, q_idx = divmod(total_quarters, 4)
    start_month = q_idx * 3 + 1
    end_month = start_month + 2
    end_day = calendar.monthrange(q_year, end_month)[1]
    return (
        f"{q_year:04d}-{start_month:02d}-01",
        f"{q_year:04d}-{end_month:02d}-{end_day:02d}",
    )


def resolve_relative_period(text: str, today: date | None = None) -> dict[str, str]:
    """
    Resolve natural-language period phrases (computed in Asia/Kolkata) into
    inclusive `{"from": "YYYY-MM-DD", "to": "YYYY-MM-DD", "label": ...}`.
    """
    ref = today or ist_today()
    cleaned = " ".join((text or "").strip().lower().split())
    if not cleaned or cleaned in ("this month", "current month", "mtd"):
        last_day = calendar.monthrange(ref.year, ref.month)[1]
        return {
            "from": f"{ref.year:04d}-{ref.month:02d}-01",
            "to": f"{ref.year:04d}-{ref.month:02d}-{last_day:02d}",
            "label": f"{ref.year:04d}-{ref.month:02d} (this month)",
        }

    if cleaned in ("last month", "previous month"):
        prev_last = ref.replace(day=1) - timedelta(days=1)
        return {
            "from": f"{prev_last.year:04d}-{prev_last.month:02d}-01",
            "to": prev_last.isoformat(),
            "label": f"{prev_last.year:04d}-{prev_last.month:02d} (last month)",
        }

    if cleaned in ("this quarter", "current quarter"):
        start, end = current_fy_quarter_range(ref, offset_quarters=0)
        return {"from": start, "to": end, "label": "this quarter"}

    if cleaned in ("last quarter", "previous quarter"):
        start, end = current_fy_quarter_range(ref, offset_quarters=-1)
        return {"from": start, "to": end, "label": "last quarter"}

    if cleaned in ("this financial year", "this fy", "current financial year", "current fy", "ytd"):
        fy_start = current_financial_year_start(ref)
        start, end = financial_year_range(fy_start)
        return {"from": start, "to": end, "label": f"FY {fy_start}-{str(fy_start + 1)[-2:]}"}

    if cleaned in ("last financial year", "last fy", "previous financial year", "previous fy"):
        fy_start = current_financial_year_start(ref) - 1
        start, end = financial_year_range(fy_start)
        return {"from": start, "to": end, "label": f"FY {fy_start}-{str(fy_start + 1)[-2:]}"}

    if cleaned == "today":
        iso = ref.isoformat()
        return {"from": iso, "to": iso, "label": "today"}

    if cleaned == "yesterday":
        y = (ref - timedelta(days=1)).isoformat()
        return {"from": y, "to": y, "label": "yesterday"}

    days_match = _LAST_DAYS_RE.search(cleaned)
    if days_match:
        days = max(1, min(3650, int(days_match.group(1))))
        start = (ref - timedelta(days=days - 1)).isoformat()
        return {"from": start, "to": ref.isoformat(), "label": f"last {days} days"}

    if _MONTH_RE.match(cleaned):
        start, end = month_range(cleaned)
        return {"from": start, "to": end, "label": cleaned}

    fy_match = _FY_YEAR_RE.match(cleaned)
    if fy_match:
        start, end = financial_year_range(int(fy_match.group(1)))
        yr = int(fy_match.group(1))
        return {"from": start, "to": end, "label": f"FY {yr}-{str(yr + 1)[-2:]}"}

    # Fallback: default to current month cleanly
    last_day = calendar.monthrange(ref.year, ref.month)[1]
    return {
        "from": f"{ref.year:04d}-{ref.month:02d}-01",
        "to": f"{ref.year:04d}-{ref.month:02d}-{last_day:02d}",
        "label": "this month (default)",
    }


def previous_period_range(from_date: str, to_date: str) -> tuple[str, str]:
    """Return an immediately preceding period of identical inclusive day count."""
    d_from = parse_iso_date(from_date)
    d_to = parse_iso_date(to_date)
    if d_to < d_from:
        raise ValueError("'to' date must be on or after 'from' date.")
    span_days = (d_to - d_from).days + 1
    prev_to = d_from - timedelta(days=1)
    prev_from = prev_to - timedelta(days=span_days - 1)
    return prev_from.isoformat(), prev_to.isoformat()


def normalize_currency(raw: Any) -> str:
    if isinstance(raw, str) and raw.strip():
        return raw.strip().upper()
    return DEFAULT_CURRENCY


def filter_expenses_for_analytics(
    items: list[dict[str, Any]],
    *,
    include_unreviewed: bool = False,
    category: str | None = None,
    vendor: str | None = None,
    min_amount: Decimal | None = None,
    max_amount: Decimal | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """
    Apply deterministic status inclusion rule + optional attribute filters.

    VALIDATED and CONFIRMED are included by default; NEEDS_REVIEW is excluded
    unless `include_unreviewed=True`, and always counted before returning.
    """
    allowed_statuses = set(INCLUDED_ANALYTICS_STATUSES)
    if include_unreviewed:
        allowed_statuses.add("NEEDS_REVIEW")

    cat_needle = category.strip().lower() if isinstance(category, str) and category.strip() else None
    vendor_needle = vendor.strip().lower() if isinstance(vendor, str) and vendor.strip() else None

    included: list[dict[str, Any]] = []
    excluded_needs_review = 0

    for item in items:
        if cat_needle:
            item_cat = str(item.get("category") or "Uncategorised").strip().lower()
            if cat_needle == "__uncategorised__":
                if item.get("category"):
                    continue
            elif item_cat != cat_needle:
                continue

        if vendor_needle:
            vname = str(item.get("vendorName") or "").lower()
            vkey = str(item.get("vendorKey") or "").lower()
            if vendor_needle not in vname and vendor_needle not in vkey:
                continue

        total_dec = to_decimal(item.get("total"))
        if min_amount is not None:
            if total_dec is None or total_dec < min_amount:
                continue
        if max_amount is not None:
            if total_dec is None or total_dec > max_amount:
                continue

        status = str(item.get("status") or "").upper()
        if status in allowed_statuses:
            included.append(item)
        elif status == "NEEDS_REVIEW" and not include_unreviewed:
            excluded_needs_review += 1

    return included, excluded_needs_review


def _week_bucket_start(invoice_date_str: str) -> str:
    """Map an ISO date string to the Monday (yyyy-mm-dd) starting its ISO week."""
    dt = date.fromisoformat(invoice_date_str)
    monday = dt - timedelta(days=dt.weekday())
    return monday.isoformat()


def _currency_sort_key(cur: str) -> tuple[int, str]:
    return (0 if cur == DEFAULT_CURRENCY else 1, cur)


def _review_exclusion_message(count: int) -> str | None:
    if count <= 0:
        return None
    noun = "item still needs" if count == 1 else "items still need"
    return f"{count} {noun} review and {'is' if count == 1 else 'are'} not included"


def compute_analytics_summary(
    items: list[dict[str, Any]],
    prev_items: list[dict[str, Any]],
    *,
    from_date: str,
    to_date: str,
    prev_from: str,
    prev_to: str,
    include_unreviewed: bool = False,
    global_backlog_count: int | None = None,
) -> dict[str, Any]:
    """Compute complete analytics dashboard summary using pure Decimal arithmetic."""
    included, excluded_review = filter_expenses_for_analytics(
        items, include_unreviewed=include_unreviewed
    )
    prev_included, _ = filter_expenses_for_analytics(
        prev_items, include_unreviewed=include_unreviewed
    )

    cur_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    gross_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    credit_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_counts: dict[str, int] = defaultdict(int)
    invoice_counts: dict[str, int] = defaultdict(int)
    credit_counts: dict[str, int] = defaultdict(int)
    cur_tax_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    prev_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    prev_counts: dict[str, int] = defaultdict(int)

    cat_sums: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    cat_counts: dict[tuple[str, str], int] = defaultdict(int)
    month_sums: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    month_counts: dict[tuple[str, str], int] = defaultdict(int)
    week_sums: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    week_counts: dict[tuple[str, str], int] = defaultdict(int)
    vendor_sums: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    vendor_counts: dict[tuple[str, str], int] = defaultdict(int)
    vendor_labels: dict[tuple[str, str], str] = {}

    tag_sums: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    tag_counts: dict[tuple[str, str], int] = defaultdict(int)
    type_sums: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    type_counts: dict[tuple[str, str], int] = defaultdict(int)
    pm_sums: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    pm_counts: dict[tuple[str, str], int] = defaultdict(int)
    reimb_sums: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    reimb_counts: dict[str, int] = defaultdict(int)

    pending_refund_amt: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    pending_refund_cnt: dict[str, int] = defaultdict(int)
    overdue_refund_cnt: dict[str, int] = defaultdict(int)
    refunded_in_period: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))

    today_ist_str = ist_today().isoformat()
    uncategorised_in_period = 0

    for exp in included:
        cur = normalize_currency(exp.get("currency"))
        is_credit = is_credit_document(exp)
        raw_total = abs(to_decimal(exp.get("total")) or Decimal("0")) if is_credit else (to_decimal(exp.get("total")) or Decimal("0"))
        signed_total = -raw_total if is_credit else raw_total
        tax_dec = signed_expense_amount(exp, "tax") or Decimal("0")

        if is_credit:
            credit_totals[cur] += raw_total
            credit_counts[cur] += 1
            refunded_in_period[cur] += raw_total
        else:
            gross_totals[cur] += raw_total
            invoice_counts[cur] += 1

        cur_totals[cur] += signed_total
        cur_counts[cur] += 1
        cur_tax_totals[cur] += tax_dec

        ref_st = str(exp.get("refundStatus") or "NONE").strip().upper()
        if ref_st == "PENDING":
            expected_amt = to_decimal(exp.get("pendingRefundAmount")) or raw_total
            already_ref = to_decimal(exp.get("refundedAmount")) or Decimal("0")
            pending_rem = max(Decimal("0"), expected_amt - already_ref)
            pending_refund_amt[cur] += pending_rem
            pending_refund_cnt[cur] += 1
            exp_by = str(exp.get("refundExpectedBy") or "").strip()[:10]
            if exp_by and exp_by < today_ist_str:
                overdue_refund_cnt[cur] += 1

        pm = str(exp.get("paymentMethod") or "UNKNOWN").strip().upper() or "UNKNOWN"
        pm_sums[(cur, pm)] += signed_total
        pm_counts[(cur, pm)] += 1

        cat = str(exp.get("category") or "").strip() or "Uncategorised"
        if cat == "Uncategorised":
            uncategorised_in_period += 1
        cat_sums[(cur, cat)] += signed_total
        cat_counts[(cur, cat)] += 1

        inv_date = str(exp.get("invoiceDate") or "").strip()
        if len(inv_date) >= 7:
            month_key = inv_date[:7]
            month_sums[(cur, month_key)] += signed_total
            month_counts[(cur, month_key)] += 1
            try:
                wk = _week_bucket_start(inv_date[:10])
                week_sums[(cur, wk)] += signed_total
                week_counts[(cur, wk)] += 1
            except ValueError:
                pass

        vkey = str(exp.get("vendorKey") or "").strip() or str(exp.get("vendorName") or "Unknown").strip().lower()
        vname = str(exp.get("vendorName") or "Unknown").strip() or "Unknown"
        vendor_sums[(cur, vkey)] += signed_total
        vendor_counts[(cur, vkey)] += 1
        vendor_labels[(cur, vkey)] = vname

        seen_exp_tags: set[str] = set()
        for raw_tag in exp.get("tags") or []:
            if isinstance(raw_tag, str) and raw_tag.strip():
                t_norm = raw_tag.strip()
                if t_norm not in seen_exp_tags:
                    seen_exp_tags.add(t_norm)
                    tag_sums[(cur, t_norm)] += signed_total
                    tag_counts[(cur, t_norm)] += 1

        raw_type = str(exp.get("expenseType") or "").strip().upper()
        exp_type = raw_type if raw_type in ("BUSINESS", "PERSONAL") else "UNSET"
        type_sums[(cur, exp_type)] += signed_total
        type_counts[(cur, exp_type)] += 1

        if bool(exp.get("reimbursable", False)):
            reimb_sums[cur] += signed_total
            reimb_counts[cur] += 1

    for exp in prev_included:
        cur = normalize_currency(exp.get("currency"))
        prev_totals[cur] += signed_expense_amount(exp, "total") or Decimal("0")
        prev_counts[cur] += 1

    all_currencies = sorted(
        set(cur_totals.keys()) | set(prev_totals.keys()),
        key=_currency_sort_key,
    )
    if not all_currencies:
        all_currencies = [DEFAULT_CURRENCY]

    currency_summaries: list[dict[str, Any]] = []
    for cur in all_currencies:
        net = cur_totals[cur]
        gross = gross_totals[cur]
        cred = credit_totals[cur]
        cnt = cur_counts[cur]
        inv_cnt = invoice_counts[cur]
        cred_cnt = credit_counts[cur]
        tax_tot = cur_tax_totals[cur]
        # Average bill uses INVOICE documents only (never diluted/distorted by credit notes).
        avg = (gross / Decimal(inv_cnt)) if inv_cnt > 0 else Decimal("0")
        prev_tot = prev_totals[cur]
        prev_cnt = prev_counts[cur]
        change_amt = net - prev_tot
        change_pct: str | None = None
        if prev_tot > Decimal("0"):
            pct = (change_amt / prev_tot) * Decimal("100")
            change_pct = fmt_money(pct)

        currency_summaries.append(
            {
                "currency": cur,
                "totalSpend": fmt_money(net),
                "grossSpend": fmt_money(gross),
                "creditNotesTotal": fmt_money(cred),
                "netSpend": fmt_money(net),
                "totalTax": fmt_money(tax_tot),
                "expenseCount": cnt,
                "invoiceCount": inv_cnt,
                "creditNoteCount": cred_cnt,
                "averageBill": fmt_money(avg),
                "previousTotalSpend": fmt_money(prev_tot),
                "previousExpenseCount": prev_cnt,
                "changeAmount": fmt_money(change_amt),
                "changePercent": change_pct,
            }
        )

    by_category = [
        {
            "currency": cur,
            "category": cat,
            "totalSpend": fmt_money(total_dec),
            "count": cat_counts[(cur, cat)],
            "averageBill": fmt_money(total_dec / Decimal(cat_counts[(cur, cat)])),
        }
        for (cur, cat), total_dec in sorted(
            cat_sums.items(),
            key=lambda kv: (_currency_sort_key(kv[0][0]), -kv[1], kv[0][1]),
        )
    ]

    by_month = [
        {
            "currency": cur,
            "month": month_key,
            "totalSpend": fmt_money(total_dec),
            "count": month_counts[(cur, month_key)],
        }
        for (cur, month_key), total_dec in sorted(
            month_sums.items(),
            key=lambda kv: (_currency_sort_key(kv[0][0]), kv[0][1]),
        )
    ]

    by_week = [
        {
            "currency": cur,
            "weekStart": wk,
            "totalSpend": fmt_money(total_dec),
            "count": week_counts[(cur, wk)],
        }
        for (cur, wk), total_dec in sorted(
            week_sums.items(),
            key=lambda kv: (_currency_sort_key(kv[0][0]), kv[0][1]),
        )
    ]

    top_vendors: list[dict[str, Any]] = []
    for cur in all_currencies:
        cur_vendors = [
            ((cur_k, vkey), total_dec)
            for (cur_k, vkey), total_dec in vendor_sums.items()
            if cur_k == cur
        ]
        cur_vendors.sort(key=lambda kv: (-kv[1], vendor_labels[kv[0]].lower()))
        for (cur_k, vkey), total_dec in cur_vendors[:10]:
            cnt = vendor_counts[(cur_k, vkey)]
            top_vendors.append(
                {
                    "currency": cur_k,
                    "vendorKey": vkey,
                    "vendorName": vendor_labels[(cur_k, vkey)],
                    "totalSpend": fmt_money(total_dec),
                    "count": cnt,
                    "averageBill": fmt_money(total_dec / Decimal(cnt)),
                }
            )

    review_backlog = max(
        excluded_review,
        int(global_backlog_count) if global_backlog_count is not None else excluded_review,
    )

    by_tag: list[dict[str, Any]] = []
    for cur in all_currencies:
        cur_tags = [
            ((cur_k, tag), total_dec)
            for (cur_k, tag), total_dec in tag_sums.items()
            if cur_k == cur
        ]
        cur_tags.sort(key=lambda kv: (-kv[1], kv[0][1]))
        for (cur_k, tag), total_dec in cur_tags[:10]:
            cnt = tag_counts[(cur_k, tag)]
            by_tag.append(
                {
                    "currency": cur_k,
                    "tag": tag,
                    "totalSpend": fmt_money(total_dec),
                    "count": cnt,
                    "averageBill": fmt_money(total_dec / Decimal(cnt)),
                }
            )

    _type_order = {"BUSINESS": 0, "PERSONAL": 1, "UNSET": 2}
    by_type = [
        {
            "currency": cur,
            "type": exp_type,
            "totalSpend": fmt_money(total_dec),
            "count": type_counts[(cur, exp_type)],
            "averageBill": fmt_money(total_dec / Decimal(type_counts[(cur, exp_type)])),
        }
        for (cur, exp_type), total_dec in sorted(
            type_sums.items(),
            key=lambda kv: (_currency_sort_key(kv[0][0]), _type_order.get(kv[0][1], 9)),
        )
    ]

    reimbursable_total = [
        {
            "currency": cur,
            "totalSpend": fmt_money(reimb_sums[cur]),
            "count": reimb_counts[cur],
        }
        for cur in all_currencies
    ]

    by_payment_method = [
        {
            "currency": cur,
            "paymentMethod": pm,
            "totalSpend": fmt_money(total_dec),
            "count": pm_counts[(cur, pm)],
        }
        for (cur, pm), total_dec in sorted(
            pm_sums.items(),
            key=lambda kv: (_currency_sort_key(kv[0][0]), -kv[1], kv[0][1]),
        )
    ]

    refunds_by_currency = [
        {
            "currency": cur,
            "pendingAmount": fmt_money(pending_refund_amt[cur]),
            "pendingCount": pending_refund_cnt[cur],
            "overdueCount": overdue_refund_cnt[cur],
            "refundedInPeriod": fmt_money(refunded_in_period[cur]),
        }
        for cur in all_currencies
    ]
    primary_cur = all_currencies[0]
    refunds_summary = {
        "currency": primary_cur,
        "pendingAmount": fmt_money(pending_refund_amt[primary_cur]),
        "pendingCount": pending_refund_cnt[primary_cur],
        "overdueCount": overdue_refund_cnt[primary_cur],
        "refundedInPeriod": fmt_money(refunded_in_period[primary_cur]),
        "byCurrency": refunds_by_currency,
    }

    return {
        "period": {"from": from_date, "to": to_date},
        "previousPeriod": {"from": prev_from, "to": prev_to},
        "includeUnreviewed": include_unreviewed,
        "includedStatuses": list(INCLUDED_ANALYTICS_STATUSES)
        + (["NEEDS_REVIEW"] if include_unreviewed else []),
        "excludedNeedsReviewCount": excluded_review,
        "reviewNotice": _review_exclusion_message(excluded_review),
        "reviewBacklogCount": review_backlog,
        "uncategorisedCount": uncategorised_in_period,
        "expenseCount": sum(cur_counts.values()),
        "currencies": currency_summaries,
        "byCategory": by_category,
        "byMonth": by_month,
        "byWeek": by_week,
        "topVendors": top_vendors,
        "byTag": by_tag,
        "tagOverlapNote": True,
        "byTagOverlapMessage": (
            "Expenses with multiple tags are counted in each tag total, so tag totals can exceed overall spend."
        ),
        "byType": by_type,
        "reimbursableTotal": reimbursable_total,
        "byPaymentMethod": by_payment_method,
        "refunds": refunds_summary,
    }


def compute_gst_summary(
    items: list[dict[str, Any]],
    *,
    period_label: str,
    from_date: str,
    to_date: str,
    include_unreviewed: bool = False,
) -> dict[str, Any]:
    """Compute extracted GST/tax totals per currency, per vendor (with GSTIN), and missing-GSTIN rows."""
    included, excluded_review = filter_expenses_for_analytics(
        items, include_unreviewed=include_unreviewed
    )

    tax_by_currency: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    spend_by_currency: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    counts_by_currency: dict[str, int] = defaultdict(int)

    vendor_tax: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    vendor_spend: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    vendor_counts: dict[tuple[str, str, str], int] = defaultdict(int)
    vendor_names: dict[tuple[str, str, str], str] = {}

    slab_buckets: dict[tuple[str, str], dict[str, Any]] = {}
    itc_eligible_tax_by_currency: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))

    missing_gstin: list[dict[str, Any]] = []
    from validation import classify_gstin_issue

    for exp in included:
        cur = normalize_currency(exp.get("currency"))
        total_dec = signed_expense_amount(exp, "total") or Decimal("0")
        tax_dec = signed_expense_amount(exp, "tax") or Decimal("0")
        gstin = str(exp.get("gstin") or "").strip().upper()
        vname = str(exp.get("vendorName") or "Unknown").strip() or "Unknown"
        vkey = str(exp.get("vendorKey") or "").strip() or vname.lower()

        tax_by_currency[cur] += tax_dec
        spend_by_currency[cur] += total_dec
        counts_by_currency[cur] += 1

        exp_issues = exp.get("issues") or []
        has_tax_breakup_incomplete = (
            not exp.get("taxVerified")
            and (
                exp.get("taxBreakupIssueCode") == "TAX_BREAKUP_INCOMPLETE"
                or bool(exp.get("taxBreakupWarning"))
                or any(isinstance(i, dict) and i.get("code") == "TAX_BREAKUP_INCOMPLETE" for i in exp_issues)
            )
        )
        has_gstin_issue = False
        if gstin and not exp.get("gstinVerified"):
            g_code, _ = classify_gstin_issue(gstin)
            has_gstin_issue = bool(exp.get("gstinWarning") or g_code is not None)
        if gstin and not has_gstin_issue and not has_tax_breakup_incomplete:
            itc_eligible_tax_by_currency[cur] += tax_dec

        slabs = exp.get("taxSlabs")
        if isinstance(slabs, list) and slabs:
            for slab in slabs:
                if not isinstance(slab, dict):
                    continue
                rate_val = slab.get("rate")
                rate_label = f"{Decimal(str(rate_val)).normalize():f}%" if rate_val is not None else "Unspecified"
                s_key = (cur, rate_label)
                if s_key not in slab_buckets:
                    slab_buckets[s_key] = {
                        "currency": cur,
                        "rate": rate_label,
                        "taxableValue": Decimal("0"),
                        "cgst": Decimal("0"),
                        "sgst": Decimal("0"),
                        "igst": Decimal("0"),
                        "cess": Decimal("0"),
                        "totalTax": Decimal("0"),
                        "expenseCount": 0,
                    }
                b = slab_buckets[s_key]
                for fk in ("taxableValue", "cgst", "sgst", "igst", "cess"):
                    if slab.get(fk) is not None:
                        b[fk] += Decimal(str(slab[fk]))
                slab_tax = sum(
                    (Decimal(str(slab[fk])) for fk in ("cgst", "sgst", "igst", "cess") if slab.get(fk) is not None),
                    Decimal("0"),
                )
                b["totalTax"] += slab_tax
                b["expenseCount"] += 1

        bucket = (cur, vkey, gstin)
        vendor_tax[bucket] += tax_dec
        vendor_spend[bucket] += total_dec
        vendor_counts[bucket] += 1
        vendor_names[bucket] = vname

        if not gstin:
            missing_gstin.append(
                {
                    "expenseId": exp.get("expenseId"),
                    "receiptId": exp.get("receiptId") or exp.get("expenseId"),
                    "vendorName": vname,
                    "invoiceDate": exp.get("invoiceDate"),
                    "currency": cur,
                    "total": fmt_money(total_dec),
                    "tax": fmt_money(tax_dec),
                    "status": exp.get("status"),
                }
            )

    currencies_list = sorted(spend_by_currency.keys(), key=_currency_sort_key) or [DEFAULT_CURRENCY]
    currency_summaries = [
        {
            "currency": cur,
            "totalTax": fmt_money(tax_by_currency[cur]),
            "itcEligibleTax": fmt_money(itc_eligible_tax_by_currency[cur]),
            "totalSpend": fmt_money(spend_by_currency[cur]),
            "expenseCount": counts_by_currency[cur],
        }
        for cur in currencies_list
    ]

    by_vendor = [
        {
            "currency": cur,
            "vendorName": vendor_names[(cur, vkey, gstin)],
            "vendorKey": vkey,
            "gstin": gstin or None,
            "totalTax": fmt_money(tax_val),
            "totalSpend": fmt_money(vendor_spend[(cur, vkey, gstin)]),
            "expenseCount": vendor_counts[(cur, vkey, gstin)],
        }
        for (cur, vkey, gstin), tax_val in sorted(
            vendor_tax.items(),
            key=lambda kv: (_currency_sort_key(kv[0][0]), -kv[1], vendor_names[kv[0]].lower()),
        )
    ]

    missing_gstin.sort(key=lambda r: str(r.get("invoiceDate") or ""), reverse=True)

    needs_checking_gstin: list[dict[str, Any]] = []
    for exp in included:
        exp_issues = exp.get("issues") or []
        has_tax_breakup_incomplete = (
            not exp.get("taxVerified")
            and (
                exp.get("taxBreakupIssueCode") == "TAX_BREAKUP_INCOMPLETE"
                or bool(exp.get("taxBreakupWarning"))
                or any(isinstance(i, dict) and i.get("code") == "TAX_BREAKUP_INCOMPLETE" for i in exp_issues)
            )
        )
        raw_g = str(exp.get("gstin") or "").strip()
        g_code, g_msg = classify_gstin_issue(raw_g) if (raw_g and not exp.get("gstinVerified")) else (None, None)
        has_gstin_warn = bool(raw_g and not exp.get("gstinVerified") and (exp.get("gstinWarning") or g_code is not None))

        if has_gstin_warn:
            needs_checking_gstin.append({
                "expenseId": exp.get("expenseId"),
                "receiptId": exp.get("receiptId"),
                "vendorName": exp.get("vendorName") or "Unknown vendor",
                "invoiceDate": exp.get("invoiceDate"),
                "gstin": raw_g,
                "currency": normalize_currency(exp.get("currency")),
                "total": fmt_money(signed_expense_amount(exp, "total") or Decimal("0")),
                "tax": fmt_money(signed_expense_amount(exp, "tax") or Decimal("0")),
                "warning": str(exp.get("gstinWarning") or g_msg or "GSTIN could not be verified, please check the number"),
                "code": str(exp.get("gstinIssueCode") or g_code or "GSTIN_CHECKSUM_MISMATCH"),
            })
        elif has_tax_breakup_incomplete:
            needs_checking_gstin.append({
                "expenseId": exp.get("expenseId"),
                "receiptId": exp.get("receiptId"),
                "vendorName": exp.get("vendorName") or "Unknown vendor",
                "invoiceDate": exp.get("invoiceDate"),
                "gstin": raw_g or None,
                "currency": normalize_currency(exp.get("currency")),
                "total": fmt_money(signed_expense_amount(exp, "total") or Decimal("0")),
                "tax": fmt_money(signed_expense_amount(exp, "tax") or Decimal("0")),
                "warning": str(exp.get("taxBreakupWarning") or "The tax split could not be fully read; totals are consistent"),
                "code": "TAX_BREAKUP_INCOMPLETE",
            })

    by_slab = [
        {
            "currency": b["currency"],
            "rate": b["rate"],
            "taxableValue": fmt_money(b["taxableValue"]),
            "cgst": fmt_money(b["cgst"]),
            "sgst": fmt_money(b["sgst"]),
            "igst": fmt_money(b["igst"]),
            "cess": fmt_money(b["cess"]),
            "totalTax": fmt_money(b["totalTax"]),
            "expenseCount": b["expenseCount"],
        }
        for (_, _), b in sorted(
            slab_buckets.items(),
            key=lambda kv: (_currency_sort_key(kv[0][0]), kv[0][1]),
        )
    ]

    from ca_filing_workbook import compute_filing_readiness

    return {
        "disclaimer": GST_DISCLAIMER,
        "periodLabel": period_label,
        "period": {"from": from_date, "to": to_date},
        "includeUnreviewed": include_unreviewed,
        "excludedNeedsReviewCount": excluded_review,
        "reviewNotice": _review_exclusion_message(excluded_review),
        "currencies": currency_summaries,
        "byVendor": by_vendor,
        "bySlab": by_slab,
        "missingGstinExpenses": missing_gstin,
        "needsCheckingGstinExpenses": needs_checking_gstin,
        "filingReadiness": compute_filing_readiness(included),
    }


def aggregate_expenses(
    items: list[dict[str, Any]],
    *,
    group_by: str,
    metric: str,
    excluded_review_count: int = 0,
    include_unreviewed: bool = False,
) -> dict[str, Any]:
    """Deterministically group and aggregate pre-filtered expenses without mixing currencies."""
    valid_groups = {"category", "vendor", "month", "week"}
    valid_metrics = {"sum", "count", "avg"}
    if group_by not in valid_groups:
        raise ValueError(f"group_by must be one of {sorted(valid_groups)}.")
    if metric not in valid_metrics:
        raise ValueError(f"metric must be one of {sorted(valid_metrics)}.")

    sums: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    counts: dict[tuple[str, str], int] = defaultdict(int)
    currency_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    currency_counts: dict[str, int] = defaultdict(int)

    for exp in items:
        cur = normalize_currency(exp.get("currency"))
        amt = signed_expense_amount(exp, "total") or Decimal("0")
        inv_date = str(exp.get("invoiceDate") or "").strip()

        if group_by == "category":
            label = str(exp.get("category") or "").strip() or "Uncategorised"
        elif group_by == "vendor":
            label = str(exp.get("vendorName") or "Unknown").strip() or "Unknown"
        elif group_by == "month":
            label = inv_date[:7] if len(inv_date) >= 7 else "Unknown"
        else:
            try:
                label = _week_bucket_start(inv_date[:10]) if len(inv_date) >= 10 else "Unknown"
            except ValueError:
                label = "Unknown"

        sums[(cur, label)] += amt
        counts[(cur, label)] += 1
        currency_totals[cur] += amt
        currency_counts[cur] += 1

    rows: list[dict[str, Any]] = []
    for (cur, label), total_dec in sums.items():
        cnt = counts[(cur, label)]
        avg_dec = (total_dec / Decimal(cnt)) if cnt > 0 else Decimal("0")
        val = total_dec if metric == "sum" else (Decimal(cnt) if metric == "count" else avg_dec)
        rows.append(
            {
                "currency": cur,
                "group": label,
                "value": str(cnt) if metric == "count" else fmt_money(val),
                "sum": fmt_money(total_dec),
                "count": cnt,
                "avg": fmt_money(avg_dec),
                "formattedTotal": f"{cur} {fmt_money(total_dec)}",
            }
        )

    if group_by in ("month", "week"):
        rows.sort(key=lambda r: (_currency_sort_key(r["currency"]), r["group"]))
    else:
        rows.sort(key=lambda r: (_currency_sort_key(r["currency"]), -Decimal(r["value"]), r["group"]))

    totals_by_currency = [
        {
            "currency": cur,
            "total": fmt_money(currency_totals[cur]),
            "formattedTotal": f"{cur} {fmt_money(currency_totals[cur])}",
            "count": currency_counts[cur],
            "avg": fmt_money(
                currency_totals[cur] / Decimal(currency_counts[cur])
                if currency_counts[cur] > 0
                else Decimal("0")
            ),
        }
        for cur in sorted(currency_totals.keys(), key=_currency_sort_key)
    ]

    return {
        "groupBy": group_by,
        "metric": metric,
        "includeUnreviewed": include_unreviewed,
        "excludedNeedsReviewCount": excluded_review_count,
        "reviewNotice": _review_exclusion_message(excluded_review_count),
        "totalsByCurrency": totals_by_currency,
        "groups": rows,
    }


def compare_expense_periods(
    items_a: list[dict[str, Any]],
    items_b: list[dict[str, Any]],
    *,
    period_a: tuple[str, str],
    period_b: tuple[str, str],
    group_by: str | None = None,
    excluded_a: int = 0,
    excluded_b: int = 0,
    include_unreviewed: bool = False,
) -> dict[str, Any]:
    """Compare two periods deterministically in Decimal per currency (never mixed)."""
    sums_a: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cnts_a: dict[str, int] = defaultdict(int)
    sums_b: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cnts_b: dict[str, int] = defaultdict(int)

    for exp in items_a:
        cur = normalize_currency(exp.get("currency"))
        sums_a[cur] += signed_expense_amount(exp, "total") or Decimal("0")
        cnts_a[cur] += 1

    for exp in items_b:
        cur = normalize_currency(exp.get("currency"))
        sums_b[cur] += signed_expense_amount(exp, "total") or Decimal("0")
        cnts_b[cur] += 1

    currencies = sorted(set(sums_a.keys()) | set(sums_b.keys()), key=_currency_sort_key) or [DEFAULT_CURRENCY]
    comparisons: list[dict[str, Any]] = []
    for cur in currencies:
        a_tot = sums_a[cur]
        b_tot = sums_b[cur]
        diff = a_tot - b_tot
        pct_change = fmt_money((diff / b_tot) * Decimal("100")) if b_tot > Decimal("0") else None
        comparisons.append(
            {
                "currency": cur,
                "periodATotal": fmt_money(a_tot),
                "periodACount": cnts_a[cur],
                "periodBTotal": fmt_money(b_tot),
                "periodBCount": cnts_b[cur],
                "difference": fmt_money(diff),
                "percentChange": pct_change,
            }
        )

    breakdown: list[dict[str, Any]] = []
    if group_by in ("category", "vendor"):
        grp_a: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
        grp_b: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
        for exp in items_a:
            cur = normalize_currency(exp.get("currency"))
            lbl = str(exp.get("category" if group_by == "category" else "vendorName") or "Unknown").strip() or "Unknown"
            grp_a[(cur, lbl)] += signed_expense_amount(exp, "total") or Decimal("0")
        for exp in items_b:
            cur = normalize_currency(exp.get("currency"))
            lbl = str(exp.get("category" if group_by == "category" else "vendorName") or "Unknown").strip() or "Unknown"
            grp_b[(cur, lbl)] += signed_expense_amount(exp, "total") or Decimal("0")
        for cur, lbl in sorted(set(grp_a.keys()) | set(grp_b.keys()), key=lambda k: (_currency_sort_key(k[0]), -grp_a[k], k[1])):
            va = grp_a[(cur, lbl)]
            vb = grp_b[(cur, lbl)]
            breakdown.append(
                {
                    "currency": cur,
                    "group": lbl,
                    "periodATotal": fmt_money(va),
                    "periodBTotal": fmt_money(vb),
                    "difference": fmt_money(va - vb),
                }
            )

    return {
        "periodA": {"from": period_a[0], "to": period_a[1]},
        "periodB": {"from": period_b[0], "to": period_b[1]},
        "includeUnreviewed": include_unreviewed,
        "excludedNeedsReviewCount": {"periodA": excluded_a, "periodB": excluded_b},
        "comparisons": comparisons,
        "breakdown": breakdown[:25],
    }


def compute_budget_statuses(
    budgets: list[dict[str, Any]],
    month_expenses: list[dict[str, Any]],
    *,
    month_str: str,
    reference_date: date | None = None,
) -> dict[str, Any]:
    """
    Compute deterministic monthly budget usage, remaining amount, status
    (OK | NEAR | EXCEEDED), excluded unreviewed count, and current-month run-rate projection.
    Uses identical VALIDATED + CONFIRMED inclusion rules as analytics and never mixes currencies.
    """
    from_date, to_date = month_range(month_str)
    # Guard date boundaries defensively in case caller passes unfiltered expenses
    in_month = [
        exp
        for exp in month_expenses
        if isinstance(exp.get("invoiceDate"), str)
        and from_date <= exp["invoiceDate"][:10] <= to_date
    ]
    included, excluded_review = filter_expenses_for_analytics(
        in_month, include_unreviewed=False
    )

    total_spent: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cat_spent: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    for exp in included:
        cur = normalize_currency(exp.get("currency"))
        amt = signed_expense_amount(exp, "total") or Decimal("0")
        cat = str(exp.get("category") or "").strip() or "Uncategorised"
        total_spent[cur] += amt
        cat_spent[(cur, cat)] += amt

    total_unreviewed: dict[str, int] = defaultdict(int)
    cat_unreviewed: dict[tuple[str, str], int] = defaultdict(int)
    for exp in in_month:
        if str(exp.get("status") or "").upper() == "NEEDS_REVIEW":
            cur = normalize_currency(exp.get("currency"))
            cat = str(exp.get("category") or "").strip() or "Uncategorised"
            total_unreviewed[cur] += 1
            cat_unreviewed[(cur, cat)] += 1

    today_ist = reference_date or ist_today()
    current_ym = f"{today_ist.year:04d}-{today_ist.month:02d}"
    is_current_month = month_str == current_ym
    days_in_month = calendar.monthrange(today_ist.year, today_ist.month)[1]
    elapsed_days = max(1, today_ist.day)

    rows: list[dict[str, Any]] = []
    for budget in budgets:
        bkey = str(budget.get("budgetKey") or "").strip()
        if not bkey:
            continue
        limit_dec = to_decimal(budget.get("monthlyLimit"))
        if limit_dec is None or limit_dec <= Decimal("0"):
            continue

        cur = normalize_currency(budget.get("currency"))
        alert_pct_raw = budget.get("alertAtPercent")
        alert_pct_int = (
            int(alert_pct_raw)
            if alert_pct_raw is not None and not isinstance(alert_pct_raw, bool)
            else DEFAULT_BUDGET_ALERT_PERCENT
        )
        alert_pct_dec = Decimal(alert_pct_int)

        spent_dec = (
            total_spent[cur] if bkey == BUDGET_TOTAL_KEY else cat_spent[(cur, bkey)]
        )
        unrev_cnt = (
            total_unreviewed[cur]
            if bkey == BUDGET_TOTAL_KEY
            else cat_unreviewed[(cur, bkey)]
        )

        exact_pct = (spent_dec / limit_dec) * Decimal("100")
        pct_display = exact_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        if exact_pct >= Decimal("100"):
            budget_status = "EXCEEDED"
        elif exact_pct >= alert_pct_dec:
            budget_status = "NEAR"
        else:
            budget_status = "OK"

        remaining_dec = limit_dec - spent_dec
        projected_str: str | None = None
        if is_current_month:
            projected_dec = (spent_dec / Decimal(elapsed_days)) * Decimal(days_in_month)
            projected_str = fmt_money(projected_dec)

        rows.append(
            {
                "budgetKey": bkey,
                "label": "All Categories (Total)" if bkey == BUDGET_TOTAL_KEY else bkey,
                "currency": cur,
                "limit": fmt_money(limit_dec),
                "spent": fmt_money(spent_dec),
                "remaining": fmt_money(remaining_dec),
                "percent": int(pct_display) if pct_display % 1 == 0 else float(pct_display),
                "alertAtPercent": alert_pct_int,
                "status": budget_status,
                "unreviewedCount": unrev_cnt,
                "projectedMonthEnd": projected_str,
                "isProjection": is_current_month,
                "projectionLabel": (
                    f"Run-rate estimate ({elapsed_days}/{days_in_month} days elapsed)"
                    if is_current_month
                    else None
                ),
            }
        )

    rows.sort(
        key=lambda r: (
            0 if r["budgetKey"] == BUDGET_TOTAL_KEY else 1,
            -float(r["percent"]),
            str(r["budgetKey"]).lower(),
        )
    )
    return {
        "month": month_str,
        "period": {"from": from_date, "to": to_date},
        "budgets": rows,
        "excludedNeedsReviewCount": excluded_review,
        "unreviewedNotice": _review_exclusion_message(excluded_review),
        "spentDefinition": (
            "Spent includes VALIDATED and CONFIRMED expenses only; NEEDS_REVIEW items are excluded."
        ),
    }
