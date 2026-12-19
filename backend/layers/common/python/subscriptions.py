"""Deterministic Subscription Manager engine (zero LLM calls, Decimal money math only)."""

from __future__ import annotations

import calendar
import hashlib
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from analytics import (
    _currency_sort_key,
    fmt_money,
    is_credit_document,
    ist_today,
    normalize_currency,
    to_decimal,
)
from config import DEFAULT_CURRENCY, SUBSCRIPTION_CADENCES, SUBSCRIPTION_STATUSES
from vendor_key import normalize_vendor_key

_ALLOWED_EXPENSE_STATUSES = frozenset({"VALIDATED", "CONFIRMED"})
_QUANT_2DP = Decimal("0.01")

_CADENCE_MULTIPLIERS: dict[str, Decimal] = {
    "WEEKLY": Decimal("52"),
    "MONTHLY": Decimal("12"),
    "QUARTERLY": Decimal("4"),
    "YEARLY": Decimal("1"),
}

_MONTHLY_DIVISORS: dict[str, Decimal] = {
    "WEEKLY": Decimal("52") / Decimal("12"),
    "MONTHLY": Decimal("1"),
    "QUARTERLY": Decimal("1") / Decimal("3"),
    "YEARLY": Decimal("1") / Decimal("12"),
}


def compute_subscription_id(vendor_key: str, cadence: str) -> str:
    """Stable deterministic subscription ID from normalised `vendorKey` + `cadence`."""
    payload = f"{vendor_key.strip().lower()}|{cadence.strip().upper()}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:24]


def compute_yearly_cost(typical_amount: Decimal, cadence: str) -> Decimal:
    mult = _CADENCE_MULTIPLIERS[cadence.strip().upper()]
    return (typical_amount * mult).quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)


def compute_monthly_equivalent(typical_amount: Decimal, cadence: str) -> Decimal:
    factor = _MONTHLY_DIVISORS[cadence.strip().upper()]
    return (typical_amount * factor).quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)


def _median_decimal(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid].quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)
    return ((ordered[mid - 1] + ordered[mid]) / Decimal("2")).quantize(
        _QUANT_2DP, rounding=ROUND_HALF_UP
    )


def _is_month_end_pair(d1: date, d2: date) -> bool:
    """Check whether d1 -> d2 shifts cleanly between consecutive month-ends (or 28-31 aligned days)."""
    next_month = 1 if d1.month == 12 else d1.month + 1
    next_year = d1.year + 1 if d1.month == 12 else d1.year
    if d2.year != next_year or d2.month != next_month:
        return False
    d1_last = calendar.monthrange(d1.year, d1.month)[1]
    d2_last = calendar.monthrange(d2.year, d2.month)[1]
    if d1.day >= d1_last - 1 and d2.day >= d2_last - 1:
        return True
    return abs(d2.day - d1.day) <= 3


def _classify_cadence(dates: list[date]) -> str | None:
    """
    Classify sorted dates into WEEKLY | MONTHLY | QUARTERLY | YEARLY:
    - WEEKLY: 6-8 days, min 3 occurrences
    - MONTHLY: 27-33 days (or consecutive month-end shift), min 3 occurrences
    - QUARTERLY: 85-95 days, min 3 occurrences
    - YEARLY: 355-375 days, min 2 occurrences
    """
    if len(dates) < 2:
        return None
    intervals = [(dates[i] - dates[i - 1]).days for i in range(1, len(dates))]
    if any(gap <= 0 for gap in intervals):
        return None

    if len(dates) >= 2 and all(355 <= gap <= 375 for gap in intervals):
        return "YEARLY"
    if len(dates) >= 3:
        if all(6 <= gap <= 8 for gap in intervals):
            return "WEEKLY"
        if all(
            (27 <= intervals[i - 1] <= 33) or _is_month_end_pair(dates[i - 1], dates[i])
            for i in range(1, len(dates))
        ):
            return "MONTHLY"
        if all(85 <= gap <= 95 for gap in intervals):
            return "QUARTERLY"
    return None


def advance_next_expected_date(last_date: date, cadence: str) -> date:
    """Compute the next billing date from `last_date` preserving month-ends when monthly/yearly/quarterly."""
    c = cadence.strip().upper()
    if c == "WEEKLY":
        return last_date + timedelta(days=7)
    if c in ("MONTHLY", "QUARTERLY"):
        delta_m = 1 if c == "MONTHLY" else 3
        total_m = (last_date.year * 12 + (last_date.month - 1)) + delta_m
        ny, nm0 = divmod(total_m, 12)
        nm = nm0 + 1
        max_d = calendar.monthrange(ny, nm)[1]
        is_end = last_date.day == calendar.monthrange(last_date.year, last_date.month)[1]
        day = max_d if is_end else min(last_date.day, max_d)
        return date(ny, nm, day)
    # YEARLY
    ny = last_date.year + 1
    max_d = calendar.monthrange(ny, last_date.month)[1]
    return date(ny, last_date.month, min(last_date.day, max_d))


def _valid_invoice_records(raw_expenses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for exp in raw_expenses:
        if is_credit_document(exp):
            continue
        if str(exp.get("status") or "").upper() not in _ALLOWED_EXPENSE_STATUSES:
            continue
        d_str = str(exp.get("invoiceDate") or "").strip()[:10]
        try:
            d_obj = date.fromisoformat(d_str)
        except ValueError:
            continue
        tot = to_decimal(exp.get("total"))
        if tot is None or tot <= Decimal("0"):
            continue
        vname = str(exp.get("vendorName") or "").strip()
        vkey = str(exp.get("vendorKey") or "").strip() or normalize_vendor_key(vname)
        if not vkey:
            continue
        records.append(
            {
                "expenseId": str(exp.get("expenseId") or ""),
                "vendorName": vname or vkey,
                "vendorKey": vkey,
                "category": str(exp.get("category") or "").strip(),
                "currency": normalize_currency(exp.get("currency")),
                "total": tot.quantize(_QUANT_2DP, rounding=ROUND_HALF_UP),
                "date": d_obj,
                "dateStr": d_str,
            }
        )
    return records


def _detect_stable_amounts_and_price_change(
    amounts: list[Decimal],
    *,
    category: str = "",
) -> tuple[bool, Decimal, Decimal | None]:
    """
    Verify recurring stability within +-10%:
    - Baseline charges (all except latest if >=3, else all) must stay within +-10% of median
      (strictly <=5% variance for 'Groceries' so variable grocery runs are never flagged).
    - If latest charge diverges from baseline median by >10%, record `priceChangePct`
      without splitting into a second subscription (as long as baseline itself was stable).
    Returns `(is_stable_recurring, typical_baseline_amount, latest_price_change_pct)`.
    """
    if len(amounts) < 2:
        return False, Decimal("0"), None

    baseline = amounts[:-1] if len(amounts) >= 3 else amounts
    base_med = _median_decimal(baseline)
    if base_med <= Decimal("0"):
        return False, Decimal("0"), None

    base_tol = Decimal("0.05") if category.strip().casefold() == "groceries" else Decimal("0.10")
    if any(abs(a - base_med) > base_med * base_tol for a in baseline):
        return False, Decimal("0"), None

    latest = amounts[-1]
    pct_diff = ((latest - base_med) / base_med * Decimal("100")).quantize(
        _QUANT_2DP, rounding=ROUND_HALF_UP
    )

    # For 2-item yearly series, require the two charges themselves to match within 10%
    if len(amounts) == 2 and abs(latest - base_med) > base_med * base_tol:
        return False, Decimal("0"), None

    # Variable groceries with even a >10% jump are likely normal variable grocery shopping, not fixed billing
    if category.strip().casefold() == "groceries" and abs(pct_diff) > Decimal("10.00"):
        return False, Decimal("0"), None

    return True, base_med, pct_diff if pct_diff != Decimal("0.00") else None


def reconcile_user_subscriptions(
    *,
    raw_expenses: list[dict[str, Any]],
    existing_subscriptions: list[dict[str, Any]],
    now_iso: str,
    cancel_grace_days: int = 5,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Reconcile deterministic subscription detection + manual USER subscriptions against
    VALIDATED/CONFIRMED INVOICE expenses.
    NEVER overrides user decisions (`status`, `cancelledOn`, `userEdited` amount/cadence).
    Returns `(upserted_subscriptions, subscription_insights)`.
    """
    records = _valid_invoice_records(raw_expenses)
    by_vendor_cur: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        by_vendor_cur[(rec["currency"], rec["vendorKey"])].append(rec)
        by_vendor[rec["vendorKey"]].append(rec)

    existing_by_id: dict[str, dict[str, Any]] = {
        str(s["subscriptionId"]): dict(s)
        for s in existing_subscriptions
        if s.get("subscriptionId")
    }
    to_upsert: dict[str, dict[str, Any]] = {}

    # 1. Process detected recurring vendors
    for (cur, vkey), group in by_vendor_cur.items():
        group.sort(key=lambda r: (r["date"], r["expenseId"]))
        cadence = _classify_cadence([r["date"] for r in group])
        if not cadence:
            continue

        # Dominant category if any
        cats = [r["category"] for r in group if r["category"]]
        dom_cat = max(set(cats), key=cats.count) if cats else ""
        ok_amt, typical_amt, price_change_pct = _detect_stable_amounts_and_price_change(
            [r["total"] for r in group],
            category=dom_cat,
        )
        if not ok_amt:
            continue

        sub_id = compute_subscription_id(vkey, cadence)
        prev = existing_by_id.get(sub_id)
        last_rec = group[-1]
        next_dt = advance_next_expected_date(last_rec["date"], cadence).isoformat()
        last_ids = [r["expenseId"] for r in group[-5:]]

        if prev:
            # Preserve user-controlled fields (status, cancelledOn, manual edits)
            user_edited = bool(prev.get("userEdited", False)) or str(prev.get("source") or "") == "USER"
            eff_typical = to_decimal(prev.get("typicalAmount")) if user_edited else typical_amt
            eff_typical = eff_typical or typical_amt
            eff_cadence = str(prev.get("cadence") or cadence).upper() if user_edited else cadence
            eff_display = str(prev.get("displayName") or last_rec["vendorName"])
            eff_next = (
                str(prev.get("nextExpectedDate") or next_dt)
                if user_edited and str(prev.get("lastChargeDate") or "") >= last_rec["dateStr"]
                else next_dt
            )
            eff_status = str(prev.get("status") or "ACTIVE").upper()
            eff_source = str(prev.get("source") or "DETECTED").upper()
            # Recompute priceChangePct vs user's typicalAmount if manual
            if user_edited and eff_typical > Decimal("0"):
                pct_val = ((last_rec["total"] - eff_typical) / eff_typical * Decimal("100")).quantize(
                    _QUANT_2DP, rounding=ROUND_HALF_UP
                )
                eff_pct = pct_val if pct_val != Decimal("0.00") else None
            else:
                eff_pct = price_change_pct

            updated = {
                **prev,
                "userId": str(prev.get("userId") or ""),
                "subscriptionId": sub_id,
                "vendorKey": vkey,
                "displayName": eff_display,
                "cadence": eff_cadence,
                "typicalAmount": eff_typical,
                "currency": cur,
                "lastChargeDate": last_rec["dateStr"],
                "nextExpectedDate": eff_next,
                "occurrences": max(len(group), int(prev.get("occurrences") or 0)),
                "yearlyCost": compute_yearly_cost(eff_typical, eff_cadence),
                "status": eff_status,
                "source": eff_source,
                "lastExpenseIds": last_ids,
                "priceChangePct": eff_pct,
                "updatedAt": now_iso,
            }
            to_upsert[sub_id] = updated
            existing_by_id[sub_id] = updated
        else:
            new_sub = {
                "subscriptionId": sub_id,
                "vendorKey": vkey,
                "displayName": last_rec["vendorName"],
                "cadence": cadence,
                "typicalAmount": typical_amt,
                "currency": cur,
                "lastChargeDate": last_rec["dateStr"],
                "nextExpectedDate": next_dt,
                "occurrences": len(group),
                "yearlyCost": compute_yearly_cost(typical_amt, cadence),
                "status": "ACTIVE",
                "cancelledOn": None,
                "source": "DETECTED",
                "lastExpenseIds": last_ids,
                "priceChangePct": price_change_pct,
                "updatedAt": now_iso,
                "version": 1,
            }
            to_upsert[sub_id] = new_sub
            existing_by_id[sub_id] = new_sub

    # 2. Match & auto-advance manual/USER subscriptions on new matching expenses
    for sub_id, sub in list(existing_by_id.items()):
        if sub_id in to_upsert:
            pass
        elif str(sub.get("source") or "").upper() == "USER":
            vkey = str(sub.get("vendorKey") or "").strip()
            typical = to_decimal(sub.get("typicalAmount")) or Decimal("0")
            sub_cur = normalize_currency(sub.get("currency"))
            cadence = str(sub.get("cadence") or "MONTHLY").upper()
            last_recorded = str(sub.get("lastChargeDate") or "").strip()
            matches = [
                r
                for r in by_vendor.get(vkey, [])
                if r["currency"] == sub_cur
                and typical > Decimal("0")
                and abs(r["total"] - typical) <= typical * Decimal("0.10")
                and (not last_recorded or r["dateStr"] > last_recorded)
            ]
            if matches:
                matches.sort(key=lambda r: (r["date"], r["expenseId"]))
                latest = matches[-1]
                prev_ids = [str(eid) for eid in (sub.get("lastExpenseIds") or [])]
                merged_ids = (prev_ids + [m["expenseId"] for m in matches if m["expenseId"] not in prev_ids])[-5:]
                pct_val = ((latest["total"] - typical) / typical * Decimal("100")).quantize(
                    _QUANT_2DP, rounding=ROUND_HALF_UP
                )
                updated_manual = {
                    **sub,
                    "lastChargeDate": latest["dateStr"],
                    "nextExpectedDate": advance_next_expected_date(latest["date"], cadence).isoformat(),
                    "occurrences": int(sub.get("occurrences") or 0) + len(matches),
                    "lastExpenseIds": merged_ids,
                    "priceChangePct": pct_val if pct_val != Decimal("0.00") else sub.get("priceChangePct"),
                    "updatedAt": now_iso,
                }
                to_upsert[sub_id] = updated_manual
                existing_by_id[sub_id] = updated_manual

    # 3. Generate digest-eligible insights for CANCELLED still-charging & ACTIVE price-change >= 5%
    insights: list[dict[str, Any]] = []
    for sub_id, sub in existing_by_id.items():
        st = str(sub.get("status") or "ACTIVE").upper()
        vkey = str(sub.get("vendorKey") or "")
        display = str(sub.get("displayName") or vkey or "Subscription")
        cur = normalize_currency(sub.get("currency"))

        if st == "CANCELLED" and sub.get("cancelledOn"):
            try:
                cancel_dt = date.fromisoformat(str(sub["cancelledOn"])[:10])
            except ValueError:
                cancel_dt = None
            if cancel_dt:
                cutoff_dt = cancel_dt + timedelta(days=max(0, int(cancel_grace_days)))
                late_charges = [
                    r
                    for r in by_vendor_cur.get((cur, vkey), [])
                    if r["date"] > cutoff_dt
                ]
                late_charges.sort(key=lambda r: (r["date"], r["expenseId"]))
                if late_charges:
                    ch = late_charges[-1]
                    insights.append(
                        {
                            "insightId": f"SUBSCRIPTION_STILL_CHARGING#{sub_id}#{ch['dateStr']}",
                            "type": "SUBSCRIPTION_STILL_CHARGING",
                            "severity": "WARNING",
                            "data": {
                                "title": f"Cancelled subscription still charging: {display}",
                                "message": (
                                    f"Charged {cur} {fmt_money(ch['total'])} on {ch['dateStr']} "
                                    f"(after cancellation date {cancel_dt.isoformat()} + {cancel_grace_days}d grace)."
                                ),
                                "subscriptionId": sub_id,
                                "vendorKey": vkey,
                                "displayName": display,
                                "currency": cur,
                                "amount": fmt_money(ch["total"]),
                                "chargeDate": ch["dateStr"],
                                "cancelledOn": cancel_dt.isoformat(),
                                "expenseIds": [ch["expenseId"]],
                            },
                        }
                    )

        if st == "ACTIVE":
            pct_dec = to_decimal(sub.get("priceChangePct"))
            last_ch = str(sub.get("lastChargeDate") or "")
            if pct_dec is not None and pct_dec >= Decimal("5.00") and last_ch:
                # Look up latest amount for clear message
                latest_amt = to_decimal(sub.get("typicalAmount")) or Decimal("0")
                matching = by_vendor_cur.get((cur, vkey), [])
                if matching:
                    matching.sort(key=lambda r: (r["date"], r["expenseId"]))
                    latest_amt = matching[-1]["total"]
                insights.append(
                    {
                        "insightId": f"SUBSCRIPTION_PRICE_CHANGE#{sub_id}#{last_ch}",
                        "type": "SUBSCRIPTION_PRICE_CHANGE",
                        "severity": "WARNING",
                        "data": {
                            "title": f"Subscription price increased: {display}",
                            "message": (
                                f"{display} rose by {fmt_money(pct_dec)}% to {cur} {fmt_money(latest_amt)} "
                                f"on {last_ch} (previous baseline {cur} {fmt_money(to_decimal(sub.get('typicalAmount')) or Decimal('0'))})."
                            ),
                            "subscriptionId": sub_id,
                            "vendorKey": vkey,
                            "displayName": display,
                            "currency": cur,
                            "priceChangePct": fmt_money(pct_dec),
                            "latestAmount": fmt_money(latest_amt),
                            "chargeDate": last_ch,
                        },
                    }
                )

    return list(to_upsert.values()), insights


def compute_subscriptions_summary(
    subscriptions: list[dict[str, Any]],
    *,
    reference_date: date | None = None,
) -> dict[str, Any]:
    """Compute per-currency monthly burn, yearly committed total, counts, and 30d/7d upcoming renewals."""
    ref_today = reference_date or ist_today()
    cur_monthly: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_yearly: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_active: dict[str, int] = defaultdict(int)
    active_count = 0
    cancelled_count = 0
    ignored_count = 0
    upcoming_30: list[dict[str, Any]] = []

    for sub in subscriptions:
        st = str(sub.get("status") or "ACTIVE").upper()
        if st == "CANCELLED":
            cancelled_count += 1
            continue
        if st == "IGNORED":
            ignored_count += 1
            continue
        active_count += 1
        cur = normalize_currency(sub.get("currency"))
        cadence = str(sub.get("cadence") or "MONTHLY").upper()
        if cadence not in SUBSCRIPTION_CADENCES:
            cadence = "MONTHLY"
        amt = to_decimal(sub.get("typicalAmount")) or Decimal("0")
        yearly = to_decimal(sub.get("yearlyCost")) or compute_yearly_cost(amt, cadence)
        monthly_eq = compute_monthly_equivalent(amt, cadence)

        cur_active[cur] += 1
        cur_monthly[cur] += monthly_eq
        cur_yearly[cur] += yearly

        next_str = str(sub.get("nextExpectedDate") or "").strip()[:10]
        if next_str:
            try:
                days_left = (date.fromisoformat(next_str) - ref_today).days
            except ValueError:
                days_left = None
            if days_left is not None and 0 <= days_left <= 30:
                upcoming_30.append(
                    {
                        "subscriptionId": sub.get("subscriptionId"),
                        "displayName": sub.get("displayName"),
                        "vendorKey": sub.get("vendorKey"),
                        "cadence": cadence,
                        "currency": cur,
                        "typicalAmount": fmt_money(amt),
                        "nextExpectedDate": next_str,
                        "daysUntil": days_left,
                        "within7Days": days_left <= 7,
                    }
                )

    upcoming_30.sort(key=lambda r: (r["daysUntil"], str(r["displayName"] or "")))
    all_currencies = sorted(cur_monthly.keys(), key=_currency_sort_key) or [DEFAULT_CURRENCY]
    currencies = [
        {
            "currency": cur,
            "activeCount": cur_active[cur],
            "monthlyCommittedTotal": fmt_money(cur_monthly[cur]),
            "yearlyTotal": fmt_money(cur_yearly[cur]),
        }
        for cur in all_currencies
    ]

    return {
        "activeCount": active_count,
        "cancelledCount": cancelled_count,
        "ignoredCount": ignored_count,
        "currencies": currencies,
        "upcomingRenewals": upcoming_30,
        "upcomingCount": len(upcoming_30),
        "upcoming7DaysCount": sum(1 for r in upcoming_30 if r["within7Days"]),
    }
