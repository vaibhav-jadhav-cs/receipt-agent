"""Shared Price Memory synchronization logic for the pipeline, PATCH API, and backfill."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from analytics import normalize_currency, to_decimal
from config import (
    DEFAULT_CURRENCY,
    get_expenses_table_name,
    get_price_items_table_name,
    get_price_llm_enabled,
    get_price_llm_per_user_per_day,
    get_price_observations_table_name,
)
from db import (
    batch_write_price_observations,
    delete_price_item,
    get_expense_by_id,
    get_price_item,
    increment_daily_price_llm_counter,
    query_price_items_by_user,
    query_price_observations_for_expense,
    query_price_observations_for_item,
    upsert_price_item,
)
from item_key import (
    base_unit_label,
    compute_unit_price_per_base,
    match_existing_item_key,
    normalize_line_item,
    normalize_unmatched_items_with_llm,
    verify_line_item_pricing,
)
from utils import utc_now_iso
from vendor_key import normalize_vendor_key

_ELIGIBLE_STATUSES = frozenset({"VALIDATED", "CONFIRMED"})


def is_expense_price_eligible(expense: dict[str, Any] | None) -> bool:
    """
    Record observations ONLY when status is VALIDATED or CONFIRMED, documentType is INVOICE,
    and there is no LINE_ITEMS_SUM_MISMATCH issue.
    """
    if not isinstance(expense, dict):
        return False
    status = str(expense.get("status") or "").strip().upper()
    if status not in _ELIGIBLE_STATUSES:
        return False
    doc_type = str(expense.get("documentType") or "INVOICE").strip().upper()
    if doc_type != "INVOICE":
        return False
    for issue in expense.get("issues") or []:
        if isinstance(issue, dict) and issue.get("code") == "LINE_ITEMS_SUM_MISMATCH":
            return False
    inv_date = str(expense.get("invoiceDate") or "").strip()[:10]
    if len(inv_date) != 10:
        return False
    return bool(expense.get("lineItems"))


def _item_key_from_obs(obs: dict[str, Any]) -> str:
    if obs.get("itemKey"):
        return str(obs["itemKey"])
    okey = str(obs.get("obsKey") or "")
    return okey.split("#", 1)[0] if "#" in okey else ""


def recompute_price_item_summary(
    price_items_table: str,
    price_obs_table: str,
    user_id: str,
    item_key: str,
    *,
    seed_meta: dict[str, Any] | None = None,
    existing_item: dict[str, Any] | None = None,
    now_iso: str | None = None,
) -> dict[str, Any] | None:
    """Recompute and persist PriceItems summary for `item_key` from its observations."""
    obs_list = query_price_observations_for_item(price_obs_table, user_id, item_key)
    current = existing_item if existing_item is not None else get_price_item(price_items_table, user_id, item_key)
    now = now_iso or utc_now_iso()

    if not obs_list:
        if current and bool(current.get("ignored")):
            updated = {
                **current,
                "observationCount": 0,
                "version": int(current.get("version") or 1) + 1,
                "updatedAt": now,
            }
            upsert_price_item(price_items_table, updated)
            return updated
        if current:
            delete_price_item(price_items_table, user_id, item_key)
        return None

    obs_list.sort(key=lambda o: (str(o.get("date") or ""), str(o.get("obsKey") or "")))
    latest = obs_list[-1]
    meta = seed_meta or {}

    if current and current.get("customDisplayName") and current.get("displayName"):
        display_name = str(current["displayName"])
    else:
        display_name = str(
            meta.get("displayName")
            or (current or {}).get("displayName")
            or item_key.replace("-", " ").title()
        )[:80]

    size_unit = (
        meta.get("sizeUnit")
        if meta.get("sizeUnit") is not None
        else (current or {}).get("sizeUnit")
    )
    size_val = (
        to_decimal(meta.get("sizeValue"))
        if meta.get("sizeValue") is not None
        else to_decimal((current or {}).get("sizeValue"))
    )
    tokens = meta.get("tokens") or (current or {}).get("tokens") or normalize_line_item(display_name)["tokens"]

    summary: dict[str, Any] = {
        "userId": user_id,
        "itemKey": item_key,
        "displayName": display_name,
        "tokens": tokens,
        "sizeValue": size_val,
        "sizeUnit": size_unit,
        "baseUnitLabel": base_unit_label(size_unit),
        "lastUnitPrice": to_decimal(latest.get("unitPricePerBase")) or to_decimal(latest.get("unitPrice")) or Decimal("0"),
        "lastRawUnitPrice": to_decimal(latest.get("unitPrice")) or Decimal("0"),
        "currency": str(latest.get("currency") or DEFAULT_CURRENCY),
        "lastDate": str(latest.get("date") or ""),
        "lastVendorKey": str(latest.get("vendorKey") or "unknown"),
        "observationCount": len(obs_list),
        "ignored": bool((current or {}).get("ignored", False)),
        "customDisplayName": bool((current or {}).get("customDisplayName", False)),
        "version": (int(current.get("version") or 1) + 1) if current else 1,
        "createdAt": (current or {}).get("createdAt") or now,
        "updatedAt": now,
    }
    upsert_price_item(price_items_table, summary)
    return summary


def sync_prices_for_expense(
    user_id: str,
    expense_id: str,
    expense: dict[str, Any] | None = None,
    *,
    expenses_table: str | None = None,
    price_items_table: str | None = None,
    price_obs_table: str | None = None,
    usage_counters_table: str | None = None,
    llm_enabled: bool | None = None,
) -> dict[str, Any]:
    """
    Idempotently sync PriceObservations and PriceItems for a single expense.
    Deletes existing observations for `expense_id` and rewrites only when eligible.
    """
    p_items_tbl = price_items_table or get_price_items_table_name()
    p_obs_tbl = price_obs_table or get_price_observations_table_name()
    exp_tbl = expenses_table or get_expenses_table_name()

    exp_obj = expense if expense is not None else get_expense_by_id(exp_tbl, user_id, expense_id, raw=True)
    old_obs = query_price_observations_for_expense(p_obs_tbl, user_id, expense_id)
    impacted_keys: dict[str, dict[str, Any]] = {}
    delete_keys: list[dict[str, str]] = []
    for obs in old_obs:
        okey = str(obs.get("obsKey") or "")
        ikey = _item_key_from_obs(obs)
        if okey:
            delete_keys.append({"userId": user_id, "obsKey": okey})
        if ikey:
            impacted_keys.setdefault(ikey, {})

    if delete_keys:
        batch_write_price_observations(p_obs_tbl, delete_keys=delete_keys)

    if not is_expense_price_eligible(exp_obj):
        now = utc_now_iso()
        for ikey in impacted_keys:
            recompute_price_item_summary(p_items_tbl, p_obs_tbl, user_id, ikey, now_iso=now)
        return {
            "eligible": False,
            "deleted": len(delete_keys),
            "recorded": 0,
            "skippedMath": 0,
        }

    assert exp_obj is not None
    inv_date = str(exp_obj.get("invoiceDate") or "").strip()[:10]
    currency = normalize_currency(exp_obj.get("currency"))
    vendor_name = str(exp_obj.get("vendorName") or "").strip()
    vkey = str(exp_obj.get("vendorKey") or "").strip() or normalize_vendor_key(vendor_name) or "unknown"

    existing_items = query_price_items_by_user(p_items_tbl, user_id)
    existing_by_key = {str(it.get("itemKey") or ""): it for it in existing_items}

    parsed_lines: list[dict[str, Any]] = []
    unmatched_indices: list[int] = []
    skipped_math = 0

    for line_idx, li in enumerate(exp_obj.get("lineItems") or []):
        pricing = verify_line_item_pricing(li)
        if pricing is None:
            skipped_math += 1
            continue
        desc = str(li.get("description") or "").strip()
        if not desc:
            skipped_math += 1
            continue
        qty, unit_price, line_price = pricing
        norm = normalize_line_item(desc)
        if not norm["itemKey"]:
            skipped_math += 1
            continue

        matched_key = match_existing_item_key(norm, existing_items)
        parsed_idx = len(parsed_lines)
        parsed_lines.append(
            {
                "lineIndex": line_idx,
                "rawDescription": desc,
                "qty": qty,
                "unitPrice": unit_price,
                "linePrice": line_price,
                "norm": norm,
                "itemKey": matched_key,
            }
        )
        if matched_key not in existing_by_key:
            unmatched_indices.append(parsed_idx)

    use_llm = get_price_llm_enabled() if llm_enabled is None else bool(llm_enabled)
    if use_llm and unmatched_indices:
        counters_tbl = usage_counters_table or os.environ.get("USAGE_COUNTERS_TABLE", "").strip()

        def _cap_check() -> bool:
            if not counters_tbl:
                return True
            now_utc = datetime.now(timezone.utc)
            ttl = int((now_utc + timedelta(days=2)).timestamp())
            return increment_daily_price_llm_counter(
                counters_tbl,
                user_id,
                now_utc.strftime("%Y-%m-%d"),
                max_per_day=get_price_llm_per_user_per_day(),
                ttl_epoch=ttl,
            )

        overrides = normalize_unmatched_items_with_llm(
            [parsed_lines[i] for i in unmatched_indices],
            llm_enabled=True,
            daily_cap_check=_cap_check,
        )
        for batch_pos, parsed_idx in enumerate(unmatched_indices):
            override = overrides.get(batch_pos)
            if not override:
                continue
            re_matched = match_existing_item_key(override, existing_items)
            parsed_lines[parsed_idx]["norm"] = override
            parsed_lines[parsed_idx]["itemKey"] = re_matched

    put_obs: list[dict[str, Any]] = []
    for row in parsed_lines:
        ikey = row["itemKey"]
        norm = row["norm"]
        unit_per_base = compute_unit_price_per_base(
            row["unitPrice"],
            norm["sizeValue"],
            norm["sizeUnit"],
        )
        obs_key = f"{ikey}#{inv_date}#{expense_id}#{row['lineIndex']}"
        put_obs.append(
            {
                "userId": user_id,
                "obsKey": obs_key,
                "itemKey": ikey,
                "vendorKey": vkey,
                "expenseId": expense_id,
                "quantity": row["qty"],
                "unitPrice": row["unitPrice"],
                "unitPricePerBase": unit_per_base,
                "linePrice": row["linePrice"],
                "sizeValue": norm["sizeValue"],
                "sizeUnit": norm["sizeUnit"],
                "baseUnitLabel": norm["baseUnitLabel"],
                "currency": currency,
                "date": inv_date,
                "lineIndex": row["lineIndex"],
            }
        )
        impacted_keys[ikey] = norm

    if put_obs:
        batch_write_price_observations(p_obs_tbl, put_items=put_obs)

    now = utc_now_iso()
    for ikey, seed_meta in impacted_keys.items():
        recompute_price_item_summary(
            p_items_tbl,
            p_obs_tbl,
            user_id,
            ikey,
            seed_meta=seed_meta or None,
            existing_item=existing_by_key.get(ikey),
            now_iso=now,
        )

    return {
        "eligible": True,
        "deleted": len(delete_keys),
        "recorded": len(put_obs),
        "skippedMath": skipped_math,
        "itemCount": len(impacted_keys),
    }
