"""Lambda handler for Price Memory API: /prices/items, /prices/items/{itemKey}, /prices/items/merge."""

from __future__ import annotations

import base64
import json
import re
from collections import defaultdict
from decimal import Decimal
from typing import Any
from urllib.parse import unquote

from analytics import fmt_money, to_decimal
from config import get_price_items_table_name, get_price_observations_table_name
from db import (
    batch_write_price_observations,
    delete_price_item,
    get_price_item,
    query_price_items_by_user,
    query_price_observations_for_item,
    serialize_dynamodb_item,
    update_price_item_fields,
)
from price_sync import recompute_price_item_summary
from utils import (
    decode_user_cursor,
    encode_user_cursor,
    error_response,
    extract_request_id,
    extract_user_id,
    get_logger,
    guard_not_deleting,
    json_response,
    parse_json_body,
    utc_now_iso,
)

logger = get_logger(__name__)

_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_LIMIT = 100
_DEFAULT_LIMIT = 25


def _encode_cursor(offset: int, user_id: str) -> str:
    return encode_user_cursor({"offset": offset}, user_id)


def _decode_cursor(raw: str | None, user_id: str) -> int:
    if not raw:
        return 0
    data = decode_user_cursor(raw, user_id)
    try:
        off = int(data.get("offset", 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid cursor parameter.") from exc
    if off < 0:
        raise ValueError("Invalid cursor parameter.")
    return off


def _compute_item_change_stats(observations: list[dict[str, Any]]) -> dict[str, Any]:
    if not observations:
        return {
            "latestUnitPrice": None,
            "previousUnitPrice": None,
            "changePercent": None,
            "direction": "flat",
        }
    ordered = sorted(observations, key=lambda o: (str(o.get("date") or ""), str(o.get("obsKey") or "")))
    latest = ordered[-1]
    latest_val = to_decimal(latest.get("unitPricePerBase")) or to_decimal(latest.get("unitPrice"))
    latest_vendor = str(latest.get("vendorKey") or "")

    # Prefer comparing latest price against previous observation from the same vendor, else previous overall
    same_vendor_prior = [o for o in ordered[:-1] if str(o.get("vendorKey") or "") == latest_vendor]
    prev_obs = same_vendor_prior[-1] if same_vendor_prior else (ordered[-2] if len(ordered) >= 2 else None)
    prev_val = (
        to_decimal(prev_obs.get("unitPricePerBase")) or to_decimal(prev_obs.get("unitPrice"))
        if prev_obs
        else None
    )

    change_pct: str | None = None
    direction = "flat"
    if latest_val is not None and prev_val is not None and prev_val > Decimal("0"):
        pct = ((latest_val - prev_val) / prev_val) * Decimal("100")
        change_pct = fmt_money(pct)
        if pct > Decimal("0.01"):
            direction = "up"
        elif pct < Decimal("-0.01"):
            direction = "down"

    return {
        "latestUnitPrice": fmt_money(latest_val) if latest_val is not None else None,
        "previousUnitPrice": fmt_money(prev_val) if prev_val is not None else None,
        "changePercent": change_pct,
        "direction": direction,
    }


def _handle_list_price_items(
    user_id: str,
    params: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    q = str(params.get("q") or "").strip().casefold()
    raw_limit = str(params.get("limit") or _DEFAULT_LIMIT).strip()
    try:
        limit = int(raw_limit)
        if limit < 1 or limit > _MAX_LIMIT:
            return error_response(400, "INVALID_LIMIT", f"limit must be between 1 and {_MAX_LIMIT}.")
    except ValueError:
        return error_response(400, "INVALID_LIMIT", "limit must be an integer.")

    try:
        offset = _decode_cursor(params.get("cursor"), user_id)
    except ValueError as exc:
        return error_response(400, "INVALID_CURSOR", str(exc))

    p_items_tbl = get_price_items_table_name()
    p_obs_tbl = get_price_observations_table_name()
    all_items = query_price_items_by_user(p_items_tbl, user_id)

    filtered = [
        it
        for it in all_items
        if not q
        or q in str(it.get("displayName") or "").casefold()
        or q in str(it.get("itemKey") or "").casefold()
        or q in str(it.get("lastVendorKey") or "").casefold()
    ]
    filtered.sort(
        key=lambda it: (
            0 if it.get("ignored") else 1,
            str(it.get("lastDate") or ""),
            str(it.get("itemKey") or ""),
        ),
        reverse=True,
    )

    page = filtered[offset : offset + limit]
    next_cursor = _encode_cursor(offset + limit, user_id) if (offset + limit) < len(filtered) else None

    enriched_page: list[dict[str, Any]] = []
    for it in page:
        ikey = str(it.get("itemKey") or "")
        obs = query_price_observations_for_item(p_obs_tbl, user_id, ikey)
        stats = _compute_item_change_stats(obs)
        enriched_page.append({**it, **stats})

    logger.info(
        "Listed price items",
        extra={"requestId": request_id, "userId": user_id, "count": len(enriched_page), "total": len(filtered)},
    )
    return json_response(
        200,
        {
            "items": enriched_page,
            "total": len(filtered),
            "nextCursor": next_cursor,
        },
    )


def _handle_get_price_item(
    user_id: str,
    item_key: str,
    request_id: str | None,
) -> dict[str, Any]:
    p_items_tbl = get_price_items_table_name()
    p_obs_tbl = get_price_observations_table_name()
    item = get_price_item(p_items_tbl, user_id, item_key)
    if not item:
        return error_response(404, "NOT_FOUND", "Price item not found.")

    obs = query_price_observations_for_item(p_obs_tbl, user_id, item_key)
    obs.sort(key=lambda o: (str(o.get("date") or ""), str(o.get("obsKey") or "")))

    by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    all_prices: list[Decimal] = []
    for o in obs:
        vkey = str(o.get("vendorKey") or "unknown")
        by_vendor[vkey].append(o)
        val = to_decimal(o.get("unitPricePerBase")) or to_decimal(o.get("unitPrice"))
        if val is not None:
            all_prices.append(val)

    vendors_summary: list[dict[str, Any]] = []
    for vkey, v_obs in sorted(by_vendor.items()):
        vals = [
            to_decimal(x.get("unitPricePerBase")) or to_decimal(x.get("unitPrice"))
            for x in v_obs
        ]
        dec_vals = [v for v in vals if v is not None]
        vendors_summary.append(
            {
                "vendorKey": vkey,
                "count": len(v_obs),
                "minUnitPrice": fmt_money(min(dec_vals)) if dec_vals else None,
                "maxUnitPrice": fmt_money(max(dec_vals)) if dec_vals else None,
                "lastUnitPrice": fmt_money(dec_vals[-1]) if dec_vals else None,
                "lastDate": str(v_obs[-1].get("date") or ""),
                "series": [
                    {
                        "date": str(x.get("date") or ""),
                        "unitPricePerBase": str(x.get("unitPricePerBase") or x.get("unitPrice") or "0"),
                        "unitPrice": str(x.get("unitPrice") or "0"),
                        "quantity": str(x.get("quantity") or "1"),
                        "expenseId": x.get("expenseId"),
                        "currency": x.get("currency") or "INR",
                    }
                    for x in v_obs
                ],
            }
        )

    change_stats = _compute_item_change_stats(obs)
    logger.info(
        "Fetched price item detail",
        extra={"requestId": request_id, "userId": user_id, "itemKey": item_key, "observations": len(obs)},
    )
    return json_response(
        200,
        {
            "item": {**item, **change_stats},
            "summary": {
                "minUnitPrice": fmt_money(min(all_prices)) if all_prices else None,
                "maxUnitPrice": fmt_money(max(all_prices)) if all_prices else None,
                "lastUnitPrice": fmt_money(all_prices[-1]) if all_prices else None,
                "observationCount": len(obs),
            },
            "vendors": vendors_summary,
            "observations": obs,
        },
    )


def _handle_patch_price_item(
    user_id: str,
    item_key: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        payload = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    updates: dict[str, Any] = {"updatedAt": utc_now_iso()}
    has_change = False
    if "ignored" in payload:
        if not isinstance(payload["ignored"], bool):
            return error_response(400, "INVALID_IGNORED", "ignored must be a boolean.")
        updates["ignored"] = payload["ignored"]
        has_change = True

    if "displayName" in payload:
        raw_name = payload["displayName"]
        if not isinstance(raw_name, str):
            return error_response(400, "INVALID_DISPLAY_NAME", "displayName must be a string.")
        cleaned = re.sub(r"\s+", " ", raw_name.strip())
        if not cleaned or len(cleaned) > 80 or _CTRL_CHARS_RE.search(cleaned):
            return error_response(
                400,
                "INVALID_DISPLAY_NAME",
                "displayName must be 1-80 characters without control characters.",
            )
        updates["displayName"] = cleaned
        has_change = True

    if not has_change:
        return error_response(400, "NO_UPDATES", "Provide ignored or displayName to update.")

    updated = update_price_item_fields(get_price_items_table_name(), user_id, item_key, updates)
    if not updated:
        return error_response(404, "NOT_FOUND", "Price item not found.")

    logger.info(
        "Updated price item",
        extra={"requestId": request_id, "userId": user_id, "itemKey": item_key, "ignored": updated.get("ignored")},
    )
    return json_response(200, {"item": updated})


def _handle_merge_price_items(
    user_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        payload = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    raw_sources = payload.get("sourceKeys")
    target_key = str(payload.get("targetKey") or "").strip()
    dry_run = bool(payload.get("dryRun", True))

    if not isinstance(raw_sources, list) or not raw_sources:
        return error_response(400, "INVALID_SOURCE_KEYS", "sourceKeys must be a non-empty list.")
    source_keys = []
    seen: set[str] = set()
    for sk in raw_sources:
        if not isinstance(sk, str) or not sk.strip():
            return error_response(400, "INVALID_SOURCE_KEYS", "Each sourceKey must be a non-empty string.")
        clean_sk = sk.strip()
        if clean_sk == target_key:
            return error_response(400, "INVALID_MERGE", "sourceKeys cannot contain targetKey.")
        if clean_sk not in seen:
            seen.add(clean_sk)
            source_keys.append(clean_sk)

    if not target_key:
        return error_response(400, "INVALID_TARGET_KEY", "targetKey is required.")

    p_items_tbl = get_price_items_table_name()
    p_obs_tbl = get_price_observations_table_name()

    target_item = get_price_item(p_items_tbl, user_id, target_key)
    if not target_item:
        return error_response(404, "NOT_FOUND", "Target price item not found.")

    source_items: list[dict[str, Any]] = []
    obs_to_move: list[dict[str, Any]] = []
    for sk in source_keys:
        s_item = get_price_item(p_items_tbl, user_id, sk)
        if not s_item:
            return error_response(404, "NOT_FOUND", f"Source price item '{sk}' not found.")
        if s_item.get("sizeUnit") != target_item.get("sizeUnit"):
            return error_response(
                400,
                "INCOMPATIBLE_UNITS",
                f"Cannot merge item with unit '{s_item.get('sizeUnit')}' into unit '{target_item.get('sizeUnit')}'.",
            )
        source_items.append(s_item)
        obs_to_move.extend(query_price_observations_for_item(p_obs_tbl, user_id, sk))

    if dry_run:
        return json_response(
            200,
            {
                "dryRun": True,
                "targetKey": target_key,
                "sourceKeys": source_keys,
                "sourceCount": len(source_items),
                "observationsToMove": len(obs_to_move),
            },
        )

    delete_keys: list[dict[str, str]] = []
    put_items: list[dict[str, Any]] = []
    for obs in obs_to_move:
        old_obs_key = str(obs.get("obsKey") or "")
        if not old_obs_key:
            continue
        delete_keys.append({"userId": user_id, "obsKey": old_obs_key})
        date_str = str(obs.get("date") or "")
        exp_id = str(obs.get("expenseId") or "")
        line_idx = int(obs.get("lineIndex") or 0)
        new_obs_key = f"{target_key}#{date_str}#{exp_id}#{line_idx}"
        put_items.append({**obs, "userId": user_id, "obsKey": new_obs_key, "itemKey": target_key})

    if delete_keys:
        batch_write_price_observations(p_obs_tbl, delete_keys=delete_keys)
    if put_items:
        batch_write_price_observations(p_obs_tbl, put_items=put_items)

    for sk in source_keys:
        delete_price_item(p_items_tbl, user_id, sk)

    updated_target = recompute_price_item_summary(
        p_items_tbl,
        p_obs_tbl,
        user_id,
        target_key,
        existing_item=target_item,
        now_iso=utc_now_iso(),
    )
    logger.info(
        "Merged price items",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "targetKey": target_key,
            "sourceCount": len(source_keys),
            "movedObservations": len(put_items),
        },
    )
    return json_response(
        200,
        {
            "dryRun": False,
            "targetKey": target_key,
            "mergedSourceKeys": source_keys,
            "movedObservations": len(put_items),
            "item": serialize_dynamodb_item(updated_target) if updated_target else None,
        },
    )


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Dispatch JWT-authorised Price Watch API routes."""
    request_id = extract_request_id(event)
    try:
        user_id = extract_user_id(event)
    except ValueError as exc:
        return error_response(401, "UNAUTHORIZED", str(exc))
    if not user_id:
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user subject.")

    http_ctx = (event.get("requestContext") or {}).get("http") or {}
    method = (http_ctx.get("method") or event.get("httpMethod") or "").upper()
    blocked = guard_not_deleting(user_id, method=method)
    if blocked:
        return blocked
    path = (event.get("rawPath") or http_ctx.get("path") or event.get("path") or "").rstrip("/")
    params = event.get("queryStringParameters") or {}
    path_params = event.get("pathParameters") or {}

    if method == "POST" and path == "/prices/items/merge":
        return _handle_merge_price_items(user_id, event, request_id)
    if method == "GET" and path == "/prices/items":
        return _handle_list_price_items(user_id, params, request_id)

    raw_item_key = path_params.get("itemKey")
    if not raw_item_key and path.startswith("/prices/items/"):
        raw_item_key = path.split("/prices/items/", 1)[1]
    item_key = unquote(str(raw_item_key or "")).strip()
    if not item_key:
        return error_response(404, "NOT_FOUND", "Route not found.")

    if method == "GET":
        return _handle_get_price_item(user_id, item_key, request_id)
    if method == "PATCH":
        return _handle_patch_price_item(user_id, item_key, event, request_id)
    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported HTTP method.")
