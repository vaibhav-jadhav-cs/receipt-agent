"""Zero-setup Adaptive Guidance engine: Decimal median/MAD baselines, outlier detection, and verified messaging."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable

_ONE_OFF_MIN_INR = Decimal("5000")
_ONE_OFF_MULTIPLIER = Decimal("3")
_MIN_CATEGORY_BASELINE_INR = Decimal("500")
_MIN_DELTA_INR = Decimal("500")
_MIN_DELTA_PCT = Decimal("15")
_MAX_MESSAGE_CHARS = 280

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_HANDLE_RE = re.compile(r"(?<![A-Za-z0-9._%+-])@[A-Za-z0-9_]{2,}")
_NUMBER_TOKEN_RE = re.compile(r"(?:₹\s*)?(\d[\d,]*(?:\.\d+)?)")


def _d(val: Any) -> Decimal:
    try:
        return Decimal(str(val))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def _q0(val: Decimal) -> Decimal:
    return val.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def format_inr_short(amount: Any) -> str:
    """Format INR with Indian digit grouping (e.g. ₹12,000 or ₹1,25,000.50)."""
    dec = _q2(_d(amount))
    sign = "-" if dec < Decimal("0") else ""
    abs_val = abs(dec)
    whole_str, frac_str = f"{abs_val:.2f}".split(".")
    if len(whole_str) <= 3:
        grouped = whole_str
    else:
        last3 = whole_str[-3:]
        rest = whole_str[:-3]
        pairs: list[str] = []
        while len(rest) > 2:
            pairs.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            pairs.append(rest)
        grouped = ",".join(reversed(pairs)) + "," + last3
    if frac_str == "00":
        return f"{sign}₹{grouped}"
    return f"{sign}₹{grouped}.{frac_str}"


def _median_decimal(values: list[Decimal]) -> Decimal:
    if not values:
        return Decimal("0")
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / Decimal("2")


def _mad_decimal(values: list[Decimal], med: Decimal) -> Decimal:
    if not values:
        return Decimal("0")
    devs = [abs(v - med) for v in values]
    return _median_decimal(devs)


def _week_start_monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _is_valid_expense(exp: dict[str, Any]) -> bool:
    if exp.get("status") not in ("VALIDATED", "CONFIRMED"):
        return False
    if str(exp.get("documentType") or "").upper() in ("CREDIT_NOTE", "RETURN"):
        return False
    amt = _d(exp.get("total"))
    return amt > Decimal("0")


def compute_guidance_facts(
    expenses: list[dict[str, Any]],
    today_ist: date,
    *,
    snoozed_categories: list[str] | None = None,
) -> dict[str, Any]:
    """
    Compute deterministic Adaptive Guidance facts from a user's expense history.
    Uses median + MAD over the prior 8 non-thin weeks, excludes refunds and one-off outliers.
    """
    snoozed_set = {str(c).strip().lower() for c in (snoozed_categories or []) if str(c).strip()}
    cur_week_start = _week_start_monday(today_ist)
    cur_week_end = cur_week_start + timedelta(days=6)
    baseline_start = cur_week_start - timedelta(weeks=8)

    valid_bills: list[dict[str, Any]] = []
    for exp in expenses:
        if not _is_valid_expense(exp):
            continue
        raw_date = str(exp.get("invoiceDate") or "")[:10]
        try:
            d_obj = date.fromisoformat(raw_date)
        except ValueError:
            continue
        if d_obj > today_ist:
            continue
        amt = _q2(_d(exp.get("total")))
        cat = str(exp.get("category") or "Other").strip() or "Other"
        vendor = str(exp.get("vendorName") or "Unknown").strip() or "Unknown"
        valid_bills.append(
            {
                "expenseId": exp.get("expenseId"),
                "invoiceDate": d_obj.isoformat(),
                "dateObj": d_obj,
                "weekStart": _week_start_monday(d_obj),
                "amount": amt,
                "category": cat,
                "vendorName": vendor,
            }
        )

    distinct_weeks = {b["weekStart"] for b in valid_bills}
    if len(distinct_weeks) < 3 or len(valid_bills) < 5:
        return {
            "headline_status": "LEARNING",
            "learning": True,
            "confidence": "LOW",
            "bill_count": len(valid_bills),
            "week_count": len(distinct_weeks),
            "items": [],
            "one_off_bills": [],
            "why_bills": [
                {
                    "expenseId": b["expenseId"],
                    "vendorName": b["vendorName"],
                    "amount": str(b["amount"]),
                    "amountFormatted": format_inr_short(b["amount"]),
                    "category": b["category"],
                    "invoiceDate": b["invoiceDate"],
                }
                for b in sorted(valid_bills, key=lambda x: x["invoiceDate"], reverse=True)[:3]
            ],
            "month_projection": None,
            "seasonality": None,
            "currency": "INR",
        }

    # Global bill median for outlier detection
    all_amounts = [b["amount"] for b in valid_bills]
    global_bill_median = _median_decimal(all_amounts)
    outlier_cutoff = max(_ONE_OFF_MIN_INR, _ONE_OFF_MULTIPLIER * global_bill_median)

    current_week_bills = [b for b in valid_bills if b["weekStart"] == cur_week_start]
    one_off_bills = [
        b for b in current_week_bills if b["amount"] > outlier_cutoff
    ]
    one_off_ids = {b["expenseId"] for b in one_off_bills}

    # Baseline over prior 8 weeks excluding one-off outliers and thin weeks (<2 bills)
    prior_bills = [
        b for b in valid_bills
        if baseline_start <= b["weekStart"] < cur_week_start and b["amount"] <= outlier_cutoff
    ]
    bills_by_week: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for b in prior_bills:
        bills_by_week[b["weekStart"]].append(b)

    non_thin_weeks = [wk for wk, w_bills in bills_by_week.items() if len(w_bills) >= 2]
    if not non_thin_weeks:
        non_thin_weeks = list(bills_by_week.keys())

    # Overall weekly baseline
    weekly_totals = [
        sum((b["amount"] for b in bills_by_week[wk]), Decimal("0"))
        for wk in non_thin_weeks
    ]
    overall_median = _median_decimal(weekly_totals)
    overall_mad = _mad_decimal(weekly_totals, overall_median)

    # Category baselines across non-thin weeks
    all_cats = {b["category"] for b in valid_bills if b["weekStart"] >= baseline_start}
    cur_week_regular = [b for b in current_week_bills if b["expenseId"] not in one_off_ids]

    cur_cat_spend: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for b in cur_week_regular:
        cur_cat_spend[b["category"]] += b["amount"]

    items: list[dict[str, Any]] = []
    for cat in sorted(all_cats):
        if cat.lower() in snoozed_set:
            continue
        cat_series = [
            sum((b["amount"] for b in bills_by_week[wk] if b["category"] == cat), Decimal("0"))
            for wk in non_thin_weeks
        ]
        cat_med = _median_decimal(cat_series)
        cur_amt = cur_cat_spend.get(cat, Decimal("0"))
        if cat_med < _MIN_CATEGORY_BASELINE_INR and cur_amt < _MIN_CATEGORY_BASELINE_INR:
            continue
        if cat_med <= Decimal("0"):
            continue

        cat_mad = _mad_decimal(cat_series, cat_med)
        delta_amt = _q2(cur_amt - cat_med)
        delta_pct = int(_q0((delta_amt / cat_med) * Decimal("100")))
        threshold = max(_MIN_DELTA_INR, Decimal("2") * cat_mad)

        if abs(delta_amt) >= threshold and abs(Decimal(delta_pct)) >= _MIN_DELTA_PCT:
            reason = "HIGH" if delta_amt > Decimal("0") else "LOW"
            items.append(
                {
                    "category": cat,
                    "currentAmount": str(cur_amt),
                    "baselineMedian": str(_q2(cat_med)),
                    "delta_amount": str(delta_amt),
                    "delta_pct": delta_pct,
                    "reason": reason,
                }
            )

    # New recurring vendors: >= 2 bills in last 30 days, 0 bills before 30 days ago
    cutoff_30 = today_ist - timedelta(days=30)
    recent_vendor_counts: dict[str, int] = defaultdict(int)
    older_vendors: set[str] = set()
    for b in valid_bills:
        v_key = b["vendorName"].lower()
        if b["dateObj"] >= cutoff_30:
            recent_vendor_counts[v_key] += 1
        else:
            older_vendors.add(v_key)
    for v_key, cnt in sorted(recent_vendor_counts.items()):
        if cnt >= 2 and v_key not in older_vendors:
            sample = next(b for b in valid_bills if b["vendorName"].lower() == v_key and b["dateObj"] >= cutoff_30)
            if sample["category"].lower() not in snoozed_set:
                items.append(
                    {
                        "category": sample["category"],
                        "vendorName": sample["vendorName"],
                        "count30d": cnt,
                        "delta_amount": "0",
                        "delta_pct": 0,
                        "reason": "NEW_RECURRING",
                    }
                )

    # Month-end projection from current month run-rate
    month_start = today_ist.replace(day=1)
    month_spend = sum(
        (b["amount"] for b in valid_bills if month_start <= b["dateObj"] <= today_ist),
        Decimal("0"),
    )
    days_elapsed = max(1, today_ist.day)
    if today_ist.month == 12:
        next_month = date(today_ist.year + 1, 1, 1)
    else:
        next_month = date(today_ist.year, today_ist.month + 1, 1)
    days_in_month = (next_month - month_start).days
    month_projection = str(_q0((month_spend / Decimal(days_elapsed)) * Decimal(days_in_month)))

    # Seasonality: compare to same month last year only if 12+ months of data exist
    earliest_date = min(b["dateObj"] for b in valid_bills)
    seasonality: dict[str, Any] | None = None
    if (today_ist - earliest_date).days >= 365:
        ly_year = today_ist.year - 1
        ly_month = today_ist.month
        ly_spend = sum(
            (b["amount"] for b in valid_bills if b["dateObj"].year == ly_year and b["dateObj"].month == ly_month),
            Decimal("0"),
        )
        if ly_spend > Decimal("0"):
            proj_dec = _d(month_projection)
            s_pct = int(_q0(((proj_dec - ly_spend) / ly_spend) * Decimal("100")))
            seasonality = {
                "sameMonthLastYear": str(_q2(ly_spend)),
                "deltaPct": s_pct,
            }

    # Headline status
    has_high = any(it["reason"] == "HIGH" and abs(int(it["delta_pct"])) >= 30 for it in items)
    if one_off_bills or has_high:
        headline_status = "UNUSUAL"
    elif items:
        headline_status = "WATCH"
    else:
        headline_status = "NORMAL"

    # Top 3 bills explaining this week's message
    why_pool = sorted(
        current_week_bills if current_week_bills else valid_bills,
        key=lambda x: x["amount"],
        reverse=True,
    )[:3]

    return {
        "headline_status": headline_status,
        "learning": False,
        "confidence": "HIGH" if len(non_thin_weeks) >= 5 else "MEDIUM",
        "bill_count": len(valid_bills),
        "week_count": len(distinct_weeks),
        "week_range": {"from": cur_week_start.isoformat(), "to": cur_week_end.isoformat()},
        "overall_weekly_median": str(_q2(overall_median)),
        "overall_weekly_mad": str(_q2(overall_mad)),
        "items": items,
        "one_off_bills": [
            {
                "expenseId": b["expenseId"],
                "vendorName": b["vendorName"],
                "amount": str(b["amount"]),
                "amountFormatted": format_inr_short(b["amount"]),
                "category": b["category"],
                "invoiceDate": b["invoiceDate"],
            }
            for b in one_off_bills
        ],
        "why_bills": [
            {
                "expenseId": b["expenseId"],
                "vendorName": b["vendorName"],
                "amount": str(b["amount"]),
                "amountFormatted": format_inr_short(b["amount"]),
                "category": b["category"],
                "invoiceDate": b["invoiceDate"],
            }
            for b in why_pool
        ],
        "month_projection": month_projection,
        "month_projection_formatted": format_inr_short(month_projection),
        "seasonality": seasonality,
        "currency": "INR",
    }


def compose_deterministic_message(facts: dict[str, Any], language: str = "en") -> str:
    """Render a short, jargon-free deterministic message (English or Hinglish)."""
    lang = "hinglish" if str(language or "").lower() in ("hi", "hinglish", "hi-in") else "en"

    if facts.get("learning"):
        bills = int(facts.get("bill_count") or 0)
        weeks = int(facts.get("week_count") or 0)
        if lang == "hinglish":
            return f"Abhi aapka pattern seekh rahe hain ({bills} bills, {weeks} weeks). Lagbhag 3 weeks baad comparison shuru hoga."
        return f"Still learning your pattern (I've seen {bills} bills across {weeks} weeks so far). I'll start comparing after about 3 weeks."

    one_offs = facts.get("one_off_bills") or []
    items = facts.get("items") or []

    if one_offs:
        top = one_offs[0]
        amt_fmt = top.get("amountFormatted") or format_inr_short(top.get("amount"))
        vendor = top.get("vendorName") or "a vendor"
        if lang == "hinglish":
            return f"{vendor} ka ek {amt_fmt} ka bada bill aaya hai, isliye is hafte kharch zyada lag raha hai. Baaki sab normal hai."
        return f"A one-off {amt_fmt} bill from {vendor} made this week look high. Nothing else changed."

    high_or_low = [it for it in items if it.get("reason") in ("HIGH", "LOW")]
    if high_or_low:
        it = high_or_low[0]
        cat = it["category"]
        pct = int(it["delta_pct"])
        sign = "+" if pct > 0 else ""
        if lang == "hinglish":
            return f"Aapka kharch normal hai siwaye {cat} ({sign}{pct}%). Koi tension ki baat nahi."
        return f"Your spending is normal except {cat} ({sign}{pct}%). No action needed."

    recurring = [it for it in items if it.get("reason") == "NEW_RECURRING"]
    if recurring:
        rec = recurring[0]
        vendor = rec.get("vendorName") or rec.get("category")
        cnt = int(rec.get("count30d") or 2)
        if lang == "hinglish":
            return f"{vendor} par pichle 30 din mein {cnt} baar kharch hua hai. Baaki sab normal hai."
        return f"Spotted {cnt} recent bills from {vendor} in the last 30 days. Everything else looks normal."

    proj_fmt = facts.get("month_projection_formatted") or format_inr_short(facts.get("month_projection") or 0)
    if lang == "hinglish":
        return f"Is hafte aapka kharch bilkul normal hai. Mahine ke ant tak lagbhag {proj_fmt} ka kharch ho sakta hai."
    return f"Your spending is normal this week. Month-end projection is {proj_fmt}."


def _extract_allowed_numbers_from_facts(facts: dict[str, Any]) -> set[str]:
    allowed: set[str] = set()
    for key in ("bill_count", "week_count", "month_projection", "overall_weekly_median", "overall_weekly_mad"):
        val = facts.get(key)
        if val is not None:
            allowed.add(str(val).replace(",", ""))
            allowed.add(str(abs(_q0(_d(val)))))
    for it in facts.get("items") or []:
        for k in ("delta_pct", "delta_amount", "currentAmount", "baselineMedian", "count30d"):
            if it.get(k) is not None:
                raw = str(it[k]).lstrip("+-").replace(",", "")
                allowed.add(raw)
                allowed.add(str(abs(_q0(_d(raw)))))
    for b in (facts.get("one_off_bills") or []) + (facts.get("why_bills") or []):
        if b.get("amount") is not None:
            raw = str(b["amount"]).replace(",", "")
            allowed.add(raw)
            allowed.add(str(abs(_q0(_d(raw)))))
    if isinstance(facts.get("seasonality"), dict):
        for k in ("sameMonthLastYear", "deltaPct"):
            if facts["seasonality"].get(k) is not None:
                allowed.add(str(facts["seasonality"][k]).lstrip("+-"))
    # Allow fixed 3-week / 30-day learning constants used in templates
    allowed.update({"3", "30"})
    return allowed


def verify_guidance_message(candidate_text: str, facts: dict[str, Any]) -> bool:
    """
    Validate LLM-rewritten guidance text:
    - Non-empty and < 280 chars
    - No URLs, @handles, or emails
    - Every number in candidate_text exists in the computed `facts`
    """
    if not isinstance(candidate_text, str):
        return False
    text = candidate_text.strip()
    if not text or len(text) >= _MAX_MESSAGE_CHARS:
        return False
    if _URL_RE.search(text) or _EMAIL_RE.search(text) or _HANDLE_RE.search(text):
        return False

    allowed_nums = _extract_allowed_numbers_from_facts(facts)
    for m in _NUMBER_TOKEN_RE.finditer(text):
        token = m.group(1).replace(",", "")
        if token not in allowed_nums:
            # Also check integer normalization (e.g. 12000.00 vs 12000)
            try:
                norm = str(int(Decimal(token))) if Decimal(token) == int(Decimal(token)) else str(_q2(Decimal(token)))
            except (InvalidOperation, ValueError):
                return False
            if norm not in allowed_nums:
                return False

    return True


def compose_guidance_message(
    facts: dict[str, Any],
    *,
    language: str = "en",
    llm_rewrite_fn: Callable[[dict[str, Any], str], str] | None = None,
) -> tuple[str, bool]:
    """
    Compose guidance message; returns (message, used_llm).
    Falls back to deterministic template if LLM is absent, fails, or fails output verification.
    """
    deterministic = compose_deterministic_message(facts, language=language)
    if llm_rewrite_fn is None or facts.get("learning"):
        return deterministic, False

    try:
        rewritten = llm_rewrite_fn(facts, language)
    except Exception:
        return deterministic, False

    if verify_guidance_message(rewritten, facts):
        return rewritten.strip(), True
    return deterministic, False
