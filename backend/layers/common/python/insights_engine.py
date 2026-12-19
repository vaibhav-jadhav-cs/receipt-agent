"""Deterministic anomaly, subscription, duplicate, and spike detectors (zero LLM calls)."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from analytics import (
    compute_budget_statuses,
    fmt_money,
    is_credit_document,
    ist_today,
    normalize_currency,
    to_decimal,
)
from config import (
    BUDGET_TOTAL_KEY,
    DEFAULT_NEW_VENDOR_LARGE_THRESHOLD,
    DEFAULT_PRICE_CHEAPER_PERCENT,
    DEFAULT_PRICE_INCREASE_MIN_INR,
    DEFAULT_PRICE_INCREASE_PERCENT,
    DEFAULT_SPEND_SPIKE_MIN_AMOUNT,
    PRICE_INSIGHT_CAP_PER_RUN,
)
from refunds import find_refund_match_candidates
from vendor_key import normalize_vendor_key

_ALLOWED_EXPENSE_STATUSES = frozenset({"VALIDATED", "CONFIRMED"})


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug or "item"


def _median_decimal(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / Decimal("2")


def _month_shift(year: int, month: int, delta_months: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta_months
    new_year, new_month_zero = divmod(total, 12)
    return new_year, new_month_zero + 1


def _detect_subscriptions(
    records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Detect recurring payments per (currency, vendorKey):
    same vendorKey, >= 3 occurrences, amounts within +-5% of median, intervals matching
    weekly (5-9d), monthly (25-35d), or yearly (355-375d).
    """
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        if rec["vendorKey"]:
            grouped[(rec["currency"], rec["vendorKey"])].append(rec)

    insights: list[dict[str, Any]] = []
    for (cur, vkey), group in grouped.items():
        if len(group) < 3:
            continue
        group.sort(key=lambda r: (r["date"], r["expenseId"]))
        amounts = [r["total"] for r in group]
        med_amt = _median_decimal(amounts)
        if med_amt <= Decimal("0"):
            continue
        if any(abs(a - med_amt) > med_amt * Decimal("0.05") for a in amounts):
            continue

        # Deduplicate same-day occurrences only for interval checks if consecutive dates exist
        intervals = [
            (group[i]["date"] - group[i - 1]["date"]).days
            for i in range(1, len(group))
        ]
        if not intervals or any(d <= 0 for d in intervals):
            continue

        cadence: str | None = None
        yearly_multiplier = Decimal("12")
        if all(25 <= d <= 35 for d in intervals):
            cadence = "monthly"
            yearly_multiplier = Decimal("12")
        elif all(5 <= d <= 9 for d in intervals):
            cadence = "weekly"
            yearly_multiplier = Decimal("52")
        elif all(355 <= d <= 375 for d in intervals):
            cadence = "yearly"
            yearly_multiplier = Decimal("1")

        if not cadence:
            continue

        med_interval = int(round(sum(intervals) / len(intervals)))
        last_rec = group[-1]
        next_expected = (last_rec["date"] + timedelta(days=med_interval)).isoformat()
        avg_amt = sum(amounts, Decimal("0")) / Decimal(len(amounts))
        est_yearly = avg_amt * yearly_multiplier
        vname = last_rec["vendorName"]

        insight_id = f"SUBSCRIPTION#{cur}#{_slugify(vkey)}"
        insights.append(
            {
                "insightId": insight_id,
                "type": "SUBSCRIPTION",
                "severity": "INFO",
                "data": {
                    "title": f"Recurring {cadence} charge: {vname}",
                    "message": (
                        f"{vname} shows {len(group)} {cadence} charges around "
                        f"{cur} {fmt_money(avg_amt)} (est. {cur} {fmt_money(est_yearly)}/year). "
                        f"Next expected around {next_expected}."
                    ),
                    "currency": cur,
                    "vendorKey": vkey,
                    "vendorName": vname,
                    "cadence": cadence,
                    "occurrenceCount": len(group),
                    "averageAmount": fmt_money(avg_amt),
                    "estimatedYearlyCost": fmt_money(est_yearly),
                    "lastDate": last_rec["dateStr"],
                    "nextExpectedDate": next_expected,
                    "expenseIds": [r["expenseId"] for r in group],
                },
            }
        )
    return insights


def _detect_spend_spikes(
    records: list[dict[str, Any]],
    *,
    reference_date: date,
    min_amount: Decimal,
) -> list[dict[str, Any]]:
    """
    Detect category spend spikes: current month-to-date OR last full month is
    > 1.5x its trailing 3-month average AND >= `min_amount` (with >= 2 prior
    history expenses in the trailing 3 months so sparse data does not false-fire).
    """
    cat_month_totals: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    cat_month_ids: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    cat_month_counts: dict[tuple[str, str, str], int] = defaultdict(int)
    seen_cur_cats: set[tuple[str, str]] = set()

    for rec in records:
        cur = rec["currency"]
        cat = rec["category"] or "Uncategorised"
        ym = rec["dateStr"][:7]
        cat_month_totals[(cur, cat, ym)] += rec["total"]
        cat_month_ids[(cur, cat, ym)].append(rec["expenseId"])
        cat_month_counts[(cur, cat, ym)] += 1
        seen_cur_cats.add((cur, cat))

    cur_ym = f"{reference_date.year:04d}-{reference_date.month:02d}"
    prev_y, prev_m = _month_shift(reference_date.year, reference_date.month, -1)
    prev_ym = f"{prev_y:04d}-{prev_m:02d}"
    target_months = [
        (reference_date.year, reference_date.month, cur_ym, "month-to-date"),
        (prev_y, prev_m, prev_ym, "last month"),
    ]

    insights: list[dict[str, Any]] = []
    for cur, cat in sorted(seen_cur_cats):
        for y, m, ym, label in target_months:
            target_total = cat_month_totals.get((cur, cat, ym), Decimal("0"))
            if target_total < min_amount:
                continue

            prior_months = []
            prior_count = 0
            for delta in (-3, -2, -1):
                py, pm = _month_shift(y, m, delta)
                pym = f"{py:04d}-{pm:02d}"
                prior_months.append(cat_month_totals.get((cur, cat, pym), Decimal("0")))
                prior_count += cat_month_counts.get((cur, cat, pym), 0)

            trailing_sum = sum(prior_months, Decimal("0"))
            trailing_avg = trailing_sum / Decimal("3")
            if prior_count < 2 or trailing_avg <= Decimal("0"):
                continue

            if target_total > trailing_avg * Decimal("1.5"):
                ratio = (target_total / trailing_avg).quantize(Decimal("0.01"))
                insight_id = f"SPEND_SPIKE#{cur}#{ym}#{_slugify(cat)}"
                insights.append(
                    {
                        "insightId": insight_id,
                        "type": "SPEND_SPIKE",
                        "severity": "WARNING",
                        "data": {
                            "title": f"Spending spike in {cat} ({ym})",
                            "message": (
                                f"{cat} spend in {ym} ({label}) reached {cur} {fmt_money(target_total)}, "
                                f"which is {ratio}x your trailing 3-month average ({cur} {fmt_money(trailing_avg)})."
                            ),
                            "currency": cur,
                            "category": cat,
                            "month": ym,
                            "monthTotal": fmt_money(target_total),
                            "trailingThreeMonthAvg": fmt_money(trailing_avg),
                            "multiplier": str(ratio),
                            "expenseIds": cat_month_ids[(cur, cat, ym)],
                        },
                    }
                )
    return insights


def _detect_duplicate_payments(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Detect possible duplicate payments: same normalised vendor, same currency,
    same exact amount, within <= 3 days from different receipts.
    """
    by_vendor_amount: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        if not rec["vendorKey"] or rec["total"] <= Decimal("0"):
            continue
        by_vendor_amount[(rec["currency"], rec["vendorKey"], fmt_money(rec["total"]))].append(rec)

    insights: list[dict[str, Any]] = []
    for (cur, vkey, amt_str), group in by_vendor_amount.items():
        if len(group) < 2:
            continue
        group.sort(key=lambda r: (r["date"], r["expenseId"]))
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                if a["receiptId"] == b["receiptId"]:
                    continue
                gap_days = abs((b["date"] - a["date"]).days)
                if gap_days <= 3:
                    id_pair = sorted([a["expenseId"], b["expenseId"]])
                    pair_hash = hashlib.sha256(f"{id_pair[0]}|{id_pair[1]}".encode("utf-8")).hexdigest()[:12]
                    insight_id = f"POSSIBLE_DUPLICATE_PAYMENT#{cur}#{pair_hash}"
                    insights.append(
                        {
                            "insightId": insight_id,
                            "type": "POSSIBLE_DUPLICATE_PAYMENT",
                            "severity": "HIGH",
                            "data": {
                                "title": f"Possible duplicate payment: {a['vendorName']}",
                                "message": (
                                    f"Two separate receipts from {a['vendorName']} for {cur} {amt_str} "
                                    f"occurred {gap_days} day(s) apart ({a['dateStr']} and {b['dateStr']})."
                                ),
                                "currency": cur,
                                "vendorKey": vkey,
                                "vendorName": a["vendorName"],
                                "amount": amt_str,
                                "daysApart": gap_days,
                                "dates": [a["dateStr"], b["dateStr"]],
                                "expenseIds": id_pair,
                            },
                        }
                    )
    return insights


def _detect_unusual_amounts(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Detect outliers per (currency, vendorKey):
    only when >= 5 prior expenses exist for that vendor, flag if amount > median + 3*MAD.
    When MAD == 0, require total > median + max(1.00, 25% of median).
    """
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        if rec["vendorKey"] and rec["total"] > Decimal("0"):
            grouped[(rec["currency"], rec["vendorKey"])].append(rec)

    insights: list[dict[str, Any]] = []
    for (cur, vkey), group in grouped.items():
        if len(group) < 6:
            continue
        group.sort(key=lambda r: (r["date"], r["createdAt"], r["expenseId"]))
        for idx in range(5, len(group)):
            prior_amounts = [r["total"] for r in group[:idx]]
            target = group[idx]
            med = _median_decimal(prior_amounts)
            deviations = [abs(x - med) for x in prior_amounts]
            mad = _median_decimal(deviations)
            threshold = (
                med + Decimal("3") * mad
                if mad > Decimal("0")
                else med + max(Decimal("1.00"), med * Decimal("0.25"))
            )
            if target["total"] > threshold:
                insights.append(
                    {
                        "insightId": f"UNUSUAL_AMOUNT#{target['expenseId']}",
                        "type": "UNUSUAL_AMOUNT",
                        "severity": "WARNING",
                        "data": {
                            "title": f"Unusually high bill from {target['vendorName']}",
                            "message": (
                                f"Bill of {cur} {fmt_money(target['total'])} on {target['dateStr']} "
                                f"exceeds typical {target['vendorName']} spend "
                                f"(median {cur} {fmt_money(med)}, MAD {cur} {fmt_money(mad)} across {len(prior_amounts)} prior bills)."
                            ),
                            "currency": cur,
                            "vendorKey": vkey,
                            "vendorName": target["vendorName"],
                            "amount": fmt_money(target["total"]),
                            "median": fmt_money(med),
                            "mad": fmt_money(mad),
                            "threshold": fmt_money(threshold),
                            "priorCount": len(prior_amounts),
                            "date": target["dateStr"],
                            "expenseIds": [target["expenseId"]],
                        },
                    }
                )
    return insights


def _detect_new_vendor_large(
    records: list[dict[str, Any]],
    *,
    threshold: Decimal,
) -> list[dict[str, Any]]:
    """
    Detect first-time vendor with an expense >= `threshold` (only a single occurrence
    for that vendorKey in that currency).
    """
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        if rec["vendorKey"]:
            grouped[(rec["currency"], rec["vendorKey"])].append(rec)

    insights: list[dict[str, Any]] = []
    for (cur, vkey), group in grouped.items():
        if len(group) != 1:
            continue
        rec = group[0]
        if rec["total"] >= threshold:
            insights.append(
                {
                    "insightId": f"NEW_VENDOR_LARGE#{rec['expenseId']}",
                    "type": "NEW_VENDOR_LARGE",
                    "severity": "INFO",
                    "data": {
                        "title": f"Large first-time vendor: {rec['vendorName']}",
                        "message": (
                            f"First-time expense with {rec['vendorName']} on {rec['dateStr']} "
                            f"for {cur} {fmt_money(rec['total'])} (threshold {cur} {fmt_money(threshold)})."
                        ),
                        "currency": cur,
                        "vendorKey": vkey,
                        "vendorName": rec["vendorName"],
                        "amount": fmt_money(rec["total"]),
                        "threshold": fmt_money(threshold),
                        "date": rec["dateStr"],
                        "expenseIds": [rec["expenseId"]],
                    },
                }
            )
    return insights


def _detect_budget_alerts(
    raw_expenses: list[dict[str, Any]],
    budgets: list[dict[str, Any]],
    *,
    reference_date: date,
) -> list[dict[str, Any]]:
    """
    Detect monthly budget thresholds (BUDGET_NEAR and BUDGET_EXCEEDED).
    Uses stable idempotent insightId per (budgetKey, month, type) so dismissed
    insights remain dismissed, while moving from NEAR to EXCEEDED creates a new insight.
    """
    if not budgets:
        return []

    ym = f"{reference_date.year:04d}-{reference_date.month:02d}"
    status_report = compute_budget_statuses(
        budgets,
        raw_expenses,
        month_str=ym,
        reference_date=reference_date,
    )

    insights: list[dict[str, Any]] = []
    for row in status_report["budgets"]:
        b_status = row["status"]
        if b_status not in ("NEAR", "EXCEEDED"):
            continue

        bkey = row["budgetKey"]
        b_slug = "total" if bkey == BUDGET_TOTAL_KEY else _slugify(bkey)
        cur = row["currency"]
        label = row["label"]

        if b_status == "EXCEEDED":
            insight_type = "BUDGET_EXCEEDED"
            severity = "HIGH"
            title = f"Budget exceeded: {label} ({ym})"
            message = (
                f"{label} spend in {ym} reached {cur} {row['spent']} ({row['percent']}% of "
                f"your {cur} {row['limit']} budget)."
            )
        else:
            insight_type = "BUDGET_NEAR"
            severity = "WARNING"
            title = f"Approaching budget: {label} ({ym})"
            message = (
                f"{label} spend in {ym} reached {cur} {row['spent']} ({row['percent']}% of "
                f"your {cur} {row['limit']} budget; alert threshold {row['alertAtPercent']}%)."
            )

        insights.append(
            {
                "insightId": f"{insight_type}#{ym}#{b_slug}",
                "type": insight_type,
                "severity": severity,
                "data": {
                    "title": title,
                    "message": message,
                    "budgetKey": bkey,
                    "month": ym,
                    "currency": cur,
                    "limit": row["limit"],
                    "spent": row["spent"],
                    "remaining": row["remaining"],
                    "percent": row["percent"],
                    "alertAtPercent": row["alertAtPercent"],
                    "unreviewedCount": row["unreviewedCount"],
                },
            }
        )

    return insights


def _detect_overdue_refunds(
    raw_expenses: list[dict[str, Any]],
    *,
    reference_date: date,
) -> list[dict[str, Any]]:
    """Detect expenses marked PENDING refund past refundExpectedBy (idempotent per expense & week)."""
    today_iso = reference_date.isoformat()
    iso_year, iso_week, _ = reference_date.isocalendar()
    week_key = f"{iso_year}-W{iso_week:02d}"
    insights: list[dict[str, Any]] = []

    for exp in raw_expenses:
        if str(exp.get("refundStatus") or "NONE").strip().upper() != "PENDING":
            continue
        expected_by = str(exp.get("refundExpectedBy") or "").strip()[:10]
        if not expected_by or expected_by >= today_iso:
            continue

        exp_id = str(exp.get("expenseId") or "")
        if not exp_id:
            continue
        cur = normalize_currency(exp.get("currency"))
        amt = to_decimal(exp.get("pendingRefundAmount")) or to_decimal(exp.get("total")) or Decimal("0")
        vname = str(exp.get("vendorName") or "Unknown vendor").strip() or "Unknown vendor"
        days_overdue = (reference_date - date.fromisoformat(expected_by)).days

        insights.append(
            {
                "insightId": f"REFUND_OVERDUE#{exp_id}#{week_key}",
                "type": "REFUND_OVERDUE",
                "severity": "WARNING",
                "data": {
                    "title": f"Refund overdue from {vname}",
                    "message": (
                        f"Pending refund of {cur} {fmt_money(amt)} from {vname} was expected by "
                        f"{expected_by} ({days_overdue} day(s) overdue)."
                    ),
                    "expenseId": exp_id,
                    "expenseIds": [exp_id],
                    "vendorName": vname,
                    "currency": cur,
                    "amount": fmt_money(amt),
                    "expectedBy": expected_by,
                    "daysOverdue": days_overdue,
                    "week": week_key,
                },
            }
        )
    return insights


def _detect_refund_match_suggestions(
    raw_expenses: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Detect unlinked CREDIT_NOTE/RETURN expenses with candidate original invoices."""
    insights: list[dict[str, Any]] = []
    for exp in raw_expenses:
        if not is_credit_document(exp):
            continue
        if exp.get("linkedExpenseId"):
            continue
        exp_id = str(exp.get("expenseId") or "")
        if not exp_id:
            continue

        candidates = list(exp.get("suggestedMatches") or [])
        if not candidates:
            candidates = find_refund_match_candidates(exp, raw_expenses)
        if not candidates:
            continue

        top = candidates[0]
        cur = normalize_currency(exp.get("currency"))
        amt = abs(to_decimal(exp.get("total")) or Decimal("0"))
        vname = str(exp.get("vendorName") or "Unknown").strip() or "Unknown"

        insights.append(
            {
                "insightId": f"REFUND_MATCH_SUGGESTED#{exp_id}",
                "type": "REFUND_MATCH_SUGGESTED",
                "severity": "INFO",
                "data": {
                    "title": f"Possible refund match for {vname}",
                    "message": (
                        f"Unlinked credit note ({cur} {fmt_money(amt)}) matches invoice from "
                        f"{top.get('vendorName', vname)} on {top.get('invoiceDate', 'unknown date')}: "
                        f"{top.get('reason', '')}."
                    ),
                    "expenseId": exp_id,
                    "expenseIds": [exp_id, str(top.get("expenseId") or "")],
                    "creditId": exp_id,
                    "suggestedOriginalId": top.get("expenseId"),
                    "currency": cur,
                    "amount": fmt_money(amt),
                    "candidateCount": len(candidates),
                },
            }
        )
    return insights


def _detect_price_insights(
    price_items: list[dict[str, Any]],
    price_observations: list[dict[str, Any]],
    *,
    reference_date: date,
    increase_percent_threshold: Decimal = DEFAULT_PRICE_INCREASE_PERCENT,
    increase_min_absolute: Decimal = DEFAULT_PRICE_INCREASE_MIN_INR,
    cheaper_percent_threshold: Decimal = DEFAULT_PRICE_CHEAPER_PERCENT,
    max_per_run: int = PRICE_INSIGHT_CAP_PER_RUN,
) -> list[dict[str, Any]]:
    """
    Detect PRICE_INCREASE (WARNING) and CHEAPER_ELSEWHERE (INFO), ranked by rupee impact
    and capped at `max_per_run` (10). Ignores items marked `ignored=True`.
    """
    if not price_observations:
        return []

    items_by_key = {str(it.get("itemKey") or ""): it for it in (price_items or []) if it.get("itemKey")}
    obs_by_item: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for obs in price_observations:
        ikey = str(obs.get("itemKey") or "").strip()
        if not ikey and "#" in str(obs.get("obsKey") or ""):
            ikey = str(obs["obsKey"]).split("#", 1)[0]
        if not ikey:
            continue
        meta = items_by_key.get(ikey)
        if meta and bool(meta.get("ignored")):
            continue
        d_str = str(obs.get("date") or "").strip()[:10]
        try:
            d_obj = date.fromisoformat(d_str)
        except ValueError:
            continue
        upb = to_decimal(obs.get("unitPricePerBase")) or to_decimal(obs.get("unitPrice"))
        if upb is None or upb <= Decimal("0"):
            continue
        obs_by_item[ikey].append(
            {
                **obs,
                "itemKey": ikey,
                "_date": d_obj,
                "_dateStr": d_str,
                "_upb": upb,
                "_linePrice": to_decimal(obs.get("linePrice")) or upb,
                "_vendorKey": str(obs.get("vendorKey") or "unknown").strip() or "unknown",
                "_currency": normalize_currency(obs.get("currency")),
                "_sizeUnit": obs.get("sizeUnit") or (meta or {}).get("sizeUnit"),
                "_baseLabel": str(obs.get("baseUnitLabel") or (meta or {}).get("baseUnitLabel") or "per unit"),
            }
        )

    candidates: list[tuple[Decimal, dict[str, Any]]] = []
    window_60d_start = reference_date - timedelta(days=60)

    for ikey, rows in obs_by_item.items():
        meta = items_by_key.get(ikey) or {}
        display_name = str(meta.get("displayName") or ikey.replace("-", " ").title())
        rows.sort(key=lambda r: (r["_date"], str(r.get("obsKey") or "")))

        # 1. PRICE_INCREASE: same itemKey + same vendor + >=7 days separation + >= pct% and >= abs min
        by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            by_vendor[r["_vendorKey"]].append(r)

        for vkey, v_rows in by_vendor.items():
            if len(v_rows) < 2:
                continue
            latest = v_rows[-1]
            cur = latest["_currency"]
            prior_candidates = [
                p
                for p in v_rows[:-1]
                if p["_currency"] == cur
                and p["_sizeUnit"] == latest["_sizeUnit"]
                and (latest["_date"] - p["_date"]).days >= 7
            ]
            if not prior_candidates:
                continue
            prev = prior_candidates[-1]
            delta = latest["_upb"] - prev["_upb"]
            if delta < increase_min_absolute:
                continue
            pct = (delta / prev["_upb"]) * Decimal("100")
            if pct < increase_percent_threshold:
                continue

            rupee_impact = (
                latest["_linePrice"] * delta / latest["_upb"]
                if latest["_upb"] > Decimal("0")
                else delta
            )
            days_apart = (latest["_date"] - prev["_date"]).days
            candidates.append(
                (
                    rupee_impact,
                    {
                        "insightId": f"PRICE_INCREASE#{_slugify(ikey)}#{_slugify(vkey)}#{latest['_dateStr']}",
                        "type": "PRICE_INCREASE",
                        "severity": "WARNING",
                        "data": {
                            "title": f"Price change noticed for {display_name}",
                            "message": (
                                f"Unit price for {display_name} at {vkey} rose from {cur} {fmt_money(prev['_upb'])} "
                                f"on {prev['_dateStr']} to {cur} {fmt_money(latest['_upb'])} on {latest['_dateStr']} "
                                f"(+{fmt_money(pct)}% {latest['_baseLabel']}, {days_apart} days later). "
                                f"This may be a price change, a different pack, or the end of a promotion."
                            ),
                            "itemKey": ikey,
                            "displayName": display_name,
                            "vendorKey": vkey,
                            "currency": cur,
                            "previousUnitPrice": fmt_money(prev["_upb"]),
                            "latestUnitPrice": fmt_money(latest["_upb"]),
                            "percentIncrease": fmt_money(pct),
                            "rupeeImpact": fmt_money(rupee_impact),
                            "baseUnitLabel": latest["_baseLabel"],
                            "previousDate": prev["_dateStr"],
                            "latestDate": latest["_dateStr"],
                            "expenseId": latest.get("expenseId"),
                            "expenseIds": [latest.get("expenseId"), prev.get("expenseId")],
                        },
                    },
                )
            )

        # 2. CHEAPER_ELSEWHERE: same itemKey, same base units, seen at another vendor in last 60 days >=10% cheaper
        recent_rows = [r for r in rows if window_60d_start <= r["_date"] <= reference_date]
        if len(recent_rows) >= 2:
            latest = recent_rows[-1]
            cur = latest["_currency"]
            other_vendor_rows = [
                r
                for r in recent_rows
                if r["_vendorKey"] != latest["_vendorKey"]
                and r["_currency"] == cur
                and r["_sizeUnit"] == latest["_sizeUnit"]
            ]
            if other_vendor_rows:
                cheapest = min(other_vendor_rows, key=lambda r: r["_upb"])
                diff = latest["_upb"] - cheapest["_upb"]
                pct_lower = (diff / latest["_upb"]) * Decimal("100") if latest["_upb"] > Decimal("0") else Decimal("0")
                if pct_lower >= cheaper_percent_threshold:
                    rupee_impact = (
                        latest["_linePrice"] * diff / latest["_upb"]
                        if latest["_upb"] > Decimal("0")
                        else diff
                    )
                    candidates.append(
                        (
                            rupee_impact,
                            {
                                "insightId": (
                                    f"CHEAPER_ELSEWHERE#{_slugify(ikey)}#{_slugify(latest['_vendorKey'])}"
                                    f"#{_slugify(cheapest['_vendorKey'])}#{latest['_dateStr'][:7]}"
                                ),
                                "type": "CHEAPER_ELSEWHERE",
                                "severity": "INFO",
                                "data": {
                                    "title": f"Lower unit price seen for {display_name}",
                                    "message": (
                                        f"{display_name} was observed at {cur} {fmt_money(cheapest['_upb'])} {latest['_baseLabel']} "
                                        f"from {cheapest['_vendorKey']} on {cheapest['_dateStr']} "
                                        f"({fmt_money(pct_lower)}% lower than {cur} {fmt_money(latest['_upb'])} at {latest['_vendorKey']}). "
                                        f"Promotions or pack sizes may explain part of the difference."
                                    ),
                                    "itemKey": ikey,
                                    "displayName": display_name,
                                    "vendorKey": latest["_vendorKey"],
                                    "cheaperVendorKey": cheapest["_vendorKey"],
                                    "currency": cur,
                                    "latestUnitPrice": fmt_money(latest["_upb"]),
                                    "cheaperUnitPrice": fmt_money(cheapest["_upb"]),
                                    "percentLower": fmt_money(pct_lower),
                                    "rupeeImpact": fmt_money(rupee_impact),
                                    "baseUnitLabel": latest["_baseLabel"],
                                    "expenseId": latest.get("expenseId"),
                                    "expenseIds": [latest.get("expenseId"), cheapest.get("expenseId")],
                                },
                            },
                        )
                    )

    candidates.sort(key=lambda pair: (-pair[0], str(pair[1].get("insightId") or "")))
    return [ins for _, ins in candidates[:max_per_run]]


def detect_insights(
    raw_expenses: list[dict[str, Any]],
    *,
    budgets: list[dict[str, Any]] | None = None,
    price_items: list[dict[str, Any]] | None = None,
    price_observations: list[dict[str, Any]] | None = None,
    reference_date: date | None = None,
    spend_spike_min_amount: Decimal = DEFAULT_SPEND_SPIKE_MIN_AMOUNT,
    new_vendor_large_threshold: Decimal = DEFAULT_NEW_VENDOR_LARGE_THRESHOLD,
    price_increase_percent: Decimal = DEFAULT_PRICE_INCREASE_PERCENT,
    price_increase_min_inr: Decimal = DEFAULT_PRICE_INCREASE_MIN_INR,
) -> list[dict[str, Any]]:
    """
    Run all deterministic insight detectors over VALIDATED and CONFIRMED expenses.
    """
    ref_date = reference_date or ist_today()
    records: list[dict[str, Any]] = []
    for item in raw_expenses:
        if is_credit_document(item):
            continue
        status = str(item.get("status") or "").upper()
        if status not in _ALLOWED_EXPENSE_STATUSES:
            continue
        inv_date_str = str(item.get("invoiceDate") or "").strip()
        if not inv_date_str:
            continue
        try:
            inv_date = date.fromisoformat(inv_date_str[:10])
        except ValueError:
            continue
        total_dec = to_decimal(item.get("total"))
        if total_dec is None or total_dec <= Decimal("0"):
            continue

        vname = str(item.get("vendorName") or "Unknown").strip() or "Unknown"
        vkey = str(item.get("vendorKey") or "").strip() or normalize_vendor_key(vname)
        records.append(
            {
                "expenseId": str(item.get("expenseId") or ""),
                "receiptId": str(item.get("receiptId") or item.get("expenseId") or ""),
                "vendorName": vname,
                "vendorKey": vkey,
                "category": item.get("category"),
                "currency": normalize_currency(item.get("currency")),
                "total": total_dec,
                "date": inv_date,
                "dateStr": inv_date.isoformat(),
                "createdAt": str(item.get("createdAt") or ""),
            }
        )

    detected: list[dict[str, Any]] = []
    detected.extend(_detect_subscriptions(records))
    detected.extend(
        _detect_spend_spikes(
            records,
            reference_date=ref_date,
            min_amount=spend_spike_min_amount,
        )
    )
    detected.extend(_detect_duplicate_payments(records))
    detected.extend(_detect_unusual_amounts(records))
    detected.extend(
        _detect_new_vendor_large(
            records,
            threshold=new_vendor_large_threshold,
        )
    )
    if budgets:
        detected.extend(
            _detect_budget_alerts(
                raw_expenses,
                budgets,
                reference_date=ref_date,
            )
        )
    detected.extend(_detect_overdue_refunds(raw_expenses, reference_date=ref_date))
    detected.extend(_detect_refund_match_suggestions(raw_expenses))
    if price_observations is not None:
        detected.extend(
            _detect_price_insights(
                price_items or [],
                price_observations,
                reference_date=ref_date,
                increase_percent_threshold=price_increase_percent,
                increase_min_absolute=price_increase_min_inr,
            )
        )
    return detected
