"""Lambda handler for GET /expenses (search, filters, cursor pagination) and GET /tags."""

from __future__ import annotations

import base64
import json
import time
from collections import Counter
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs

from analytics import parse_iso_date, to_decimal
from config import (
    DOCUMENT_TYPES,
    MAX_SEARCH_SCAN_ITEMS,
    PAYMENT_METHODS,
    REFUND_STATUSES,
    TAGS_CACHE_TTL_SECONDS,
    CategorySource,
    ExpenseStatus,
    get_expenses_table_name,
)
from db import (
    query_expenses_by_date_capped,
    query_user_expenses_capped,
    serialize_dynamodb_item,
)
from models import ValidationError
from organise import matches_search_query, normalize_tag
from utils import (
    error_response,
    extract_request_id,
    extract_user_id,
    get_logger,
    json_response,
)
from validation import is_missing_gst_breakup

logger = get_logger(__name__)

_VALID_STATUSES = frozenset(status.value for status in ExpenseStatus)
_VALID_CATEGORY_SOURCES = frozenset(src.value for src in CategorySource)
_VALID_EXPENSE_TYPE_FILTERS = frozenset({"BUSINESS", "PERSONAL", "UNSET"})

# Warm-Lambda in-memory cache: user_id -> (expires_monotonic, response_dict)
_TAGS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def clear_tags_cache() -> None:
    """Clear in-memory GET /tags cache (useful for unit tests)."""
    _TAGS_CACHE.clear()


def _extract_multi_param(event: dict[str, Any], name: str) -> list[str]:
    """Extract repeatable query params from rawQueryString, multiValueQueryStringParameters, or CSV."""
    raw_qs = event.get("rawQueryString")
    if isinstance(raw_qs, str) and raw_qs:
        parsed = parse_qs(raw_qs, keep_blank_values=False)
        if name in parsed:
            out: list[str] = []
            for entry in parsed[name]:
                if entry and entry.strip():
                    out.append(entry.strip())
            return out

    mv_params = event.get("multiValueQueryStringParameters") or {}
    if isinstance(mv_params, dict) and isinstance(mv_params.get(name), list):
        return [str(v).strip() for v in mv_params[name] if str(v).strip()]

    params = event.get("queryStringParameters") or {}
    raw_val = params.get(name)
    if isinstance(raw_val, str) and raw_val.strip():
        return [part.strip() for part in raw_val.split(",") if part.strip()]
    return []


def _encode_cursor(created_at: str, expense_id: str) -> str:
    payload = json.dumps({"createdAt": created_at, "expenseId": expense_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def _decode_cursor(raw_cursor: str) -> tuple[str, str]:
    try:
        decoded = json.loads(base64.urlsafe_b64decode(raw_cursor.encode("ascii")).decode("utf-8"))
        if (
            not isinstance(decoded, dict)
            or not isinstance(decoded.get("createdAt"), str)
            or not isinstance(decoded.get("expenseId"), str)
            or not decoded["expenseId"]
        ):
            raise ValueError("Invalid cursor shape")
        return decoded["createdAt"], decoded["expenseId"]
    except Exception as exc:
        raise ValueError("cursor is invalid.") from exc


def _parse_bool_filter(raw: Any, param_name: str) -> bool | None:
    if raw is None or str(raw).strip() == "":
        return None
    val = str(raw).strip().lower()
    if val in ("true", "1", "yes"):
        return True
    if val in ("false", "0", "no"):
        return False
    raise ValueError(f"{param_name} must be 'true' or 'false'.")


def _handle_list_expenses(
    user_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    params = event.get("queryStringParameters") or {}

    try:
        status_filter = (params.get("status") or "").strip().upper() or None
        if status_filter == "ALL":
            status_filter = None
        if status_filter and status_filter not in _VALID_STATUSES:
            return error_response(400, "INVALID_STATUS", f"Unsupported status filter '{status_filter}'.")

        category_filter = (params.get("category") or "").strip() or None
        if category_filter == "ALL":
            category_filter = None

        vendor_filter = (params.get("vendor") or "").strip() or None

        category_source_filter = (params.get("categorySource") or "").strip().upper() or None
        if category_source_filter == "ALL":
            category_source_filter = None
        if category_source_filter and category_source_filter not in _VALID_CATEGORY_SOURCES:
            return error_response(
                400,
                "INVALID_CATEGORY_SOURCE",
                f"Unsupported categorySource filter '{category_source_filter}'.",
            )

        missing_breakup = bool(_parse_bool_filter(params.get("missingTaxBreakup"), "missingTaxBreakup"))

        type_filter = (params.get("type") or "").strip().upper() or None
        if type_filter == "ALL":
            type_filter = None
        if type_filter and type_filter not in _VALID_EXPENSE_TYPE_FILTERS:
            return error_response(
                400,
                "INVALID_TYPE",
                "type filter must be BUSINESS, PERSONAL, or UNSET.",
            )

        reimbursable_filter = _parse_bool_filter(params.get("reimbursable"), "reimbursable")

        doc_type_filter = (params.get("documentType") or "").strip().upper() or None
        if doc_type_filter == "ALL":
            doc_type_filter = None
        if doc_type_filter and doc_type_filter not in DOCUMENT_TYPES:
            return error_response(
                400,
                "INVALID_DOCUMENT_TYPE",
                f"documentType must be one of {list(DOCUMENT_TYPES)}.",
            )

        payment_method_filter = (params.get("paymentMethod") or "").strip().upper() or None
        if payment_method_filter == "ALL":
            payment_method_filter = None
        if payment_method_filter and payment_method_filter not in PAYMENT_METHODS:
            return error_response(
                400,
                "INVALID_PAYMENT_METHOD",
                f"paymentMethod must be one of {list(PAYMENT_METHODS)}.",
            )

        refund_status_filter = (params.get("refundStatus") or "").strip().upper() or None
        if refund_status_filter == "ALL":
            refund_status_filter = None
        if refund_status_filter and refund_status_filter not in REFUND_STATUSES:
            return error_response(
                400,
                "INVALID_REFUND_STATUS",
                f"refundStatus must be one of {list(REFUND_STATUSES)}.",
            )

        raw_tags = _extract_multi_param(event, "tag")
        required_tags: list[str] = []
        for rt in raw_tags:
            required_tags.append(normalize_tag(rt))

        raw_q = params.get("q")
        search_q = ""
        if raw_q is not None and str(raw_q).strip():
            search_q = str(raw_q).strip()
            if len(search_q) > 200:
                return error_response(400, "INVALID_QUERY", "Search query q must be 200 characters or fewer.")

        raw_from = (params.get("from") or "").strip() or None
        raw_to = (params.get("to") or "").strip() or None
        from_date = parse_iso_date(raw_from).isoformat() if raw_from else None
        to_date = parse_iso_date(raw_to).isoformat() if raw_to else None
        if from_date and to_date and to_date < from_date:
            return error_response(400, "INVALID_DATE_RANGE", "'to' date must be on or after 'from' date.")

        raw_min = (params.get("minAmount") or "").strip() or None
        raw_max = (params.get("maxAmount") or "").strip() or None
        min_amount: Decimal | None = None
        max_amount: Decimal | None = None
        if raw_min is not None:
            min_amount = to_decimal(raw_min)
            if min_amount is None:
                return error_response(400, "INVALID_AMOUNT", "minAmount must be a valid decimal number.")
        if raw_max is not None:
            max_amount = to_decimal(raw_max)
            if max_amount is None:
                return error_response(400, "INVALID_AMOUNT", "maxAmount must be a valid decimal number.")
        if min_amount is not None and max_amount is not None and max_amount < min_amount:
            return error_response(400, "INVALID_AMOUNT_RANGE", "maxAmount must be >= minAmount.")

        raw_limit = params.get("limit")
        limit = 25
        if raw_limit is not None and str(raw_limit).strip() != "":
            try:
                limit = int(str(raw_limit).strip())
            except ValueError:
                return error_response(400, "INVALID_LIMIT", "limit must be an integer between 1 and 100.")
            if limit < 1 or limit > 100:
                return error_response(400, "INVALID_LIMIT", "limit must be an integer between 1 and 100.")

        raw_cursor = (params.get("cursor") or params.get("nextToken") or "").strip() or None
        cursor_key = _decode_cursor(raw_cursor) if raw_cursor else None
    except ValidationError as exc:
        return error_response(400, exc.code, exc.message)
    except ValueError as exc:
        return error_response(400, "INVALID_PARAMETERS", str(exc))

    try:
        table_name = get_expenses_table_name()
        if from_date or to_date:
            raw_items, truncated = query_expenses_by_date_capped(
                table_name,
                user_id,
                from_date,
                to_date,
                max_scan=MAX_SEARCH_SCAN_ITEMS,
            )
        else:
            raw_items, truncated = query_user_expenses_capped(
                table_name,
                user_id,
                max_scan=MAX_SEARCH_SCAN_ITEMS,
            )
    except Exception:
        logger.exception(
            "Failed to query user expenses",
            extra={"requestId": request_id, "userId": user_id},
        )
        return error_response(500, "INTERNAL_ERROR", "Unable to list expenses.")

    serialized = [serialize_dynamodb_item(item) for item in raw_items]
    counts: dict[str, int] = {}
    for item in serialized:
        st = item.get("status") or "UNKNOWN"
        counts[st] = counts.get(st, 0) + 1

    filtered: list[dict[str, Any]] = []
    for item in serialized:
        if status_filter and item.get("status") != status_filter:
            continue

        if category_filter:
            if category_filter == "__UNCATEGORISED__":
                if item.get("category"):
                    continue
            elif item.get("category") != category_filter:
                continue

        if category_source_filter and item.get("categorySource") != category_source_filter:
            continue

        if vendor_filter:
            needle = vendor_filter.lower()
            if (
                needle not in str(item.get("vendorName") or "").lower()
                and needle not in str(item.get("vendorKey") or "").lower()
            ):
                continue

        if missing_breakup and not is_missing_gst_breakup(item):
            continue

        if type_filter:
            item_type = str(item.get("expenseType") or "").strip().upper()
            if type_filter == "UNSET":
                if item_type:
                    continue
            elif item_type != type_filter:
                continue

        if reimbursable_filter is not None:
            if bool(item.get("reimbursable", False)) is not reimbursable_filter:
                continue

        if doc_type_filter:
            item_dt = str(item.get("documentType") or "INVOICE").strip().upper()
            if item_dt != doc_type_filter:
                continue

        if payment_method_filter:
            item_pm = str(item.get("paymentMethod") or "UNKNOWN").strip().upper()
            if item_pm != payment_method_filter:
                continue

        if refund_status_filter:
            item_rs = str(item.get("refundStatus") or "NONE").strip().upper()
            if item_rs != refund_status_filter:
                continue

        if required_tags:
            exp_tags = {str(t).strip().lower() for t in (item.get("tags") or [])}
            if not all(rt in exp_tags for rt in required_tags):
                continue

        if from_date or to_date:
            inv_date = str(item.get("invoiceDate") or "").strip()
            if not inv_date:
                continue
            if from_date and inv_date < from_date:
                continue
            if to_date and inv_date > to_date:
                continue

        if min_amount is not None or max_amount is not None:
            tot = to_decimal(item.get("total"))
            if tot is None:
                continue
            if min_amount is not None and tot < min_amount:
                continue
            if max_amount is not None and tot > max_amount:
                continue

        if search_q and not matches_search_query(item, search_q):
            continue

        filtered.append(item)

    filtered.sort(
        key=lambda item: (str(item.get("createdAt") or ""), str(item.get("expenseId") or "")),
        reverse=True,
    )

    after_cursor = (
        [
            item
            for item in filtered
            if (str(item.get("createdAt") or ""), str(item.get("expenseId") or "")) < cursor_key
        ]
        if cursor_key is not None
        else filtered
    )

    page_items = after_cursor[:limit]
    out_cursor: str | None = None
    if len(after_cursor) > limit and page_items:
        last = page_items[-1]
        out_cursor = _encode_cursor(str(last.get("createdAt") or ""), str(last.get("expenseId") or ""))

    logger.info(
        "Listed/searched expenses",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "statusFilter": status_filter,
            "hasSearchQuery": bool(search_q),
            "tagFilterCount": len(required_tags),
            "count": len(page_items),
            "total": len(filtered),
            "truncated": truncated,
        },
    )
    return json_response(
        200,
        {
            "expenses": page_items,
            "count": len(page_items),
            "total": len(filtered),
            "counts": counts,
            "cursor": out_cursor,
            "nextToken": out_cursor,
            "truncated": truncated,
            "truncatedMessage": (
                f"Showing results from the first {MAX_SEARCH_SCAN_ITEMS:,} scanned expenses. Narrow your date range to search older items."
                if truncated
                else None
            ),
        },
    )


def _handle_get_tags(user_id: str, request_id: str | None) -> dict[str, Any]:
    now_mono = time.monotonic()
    cached = _TAGS_CACHE.get(user_id)
    if cached and cached[0] > now_mono:
        payload = {**cached[1], "cached": True}
        return json_response(200, payload)

    raw_items, truncated = query_user_expenses_capped(
        get_expenses_table_name(),
        user_id,
        max_scan=MAX_SEARCH_SCAN_ITEMS,
    )
    # Sort newest first so if >5,000 scanned, summary describes most recent slice consistently.
    raw_items.sort(
        key=lambda item: (str(item.get("createdAt") or ""), str(item.get("expenseId") or "")),
        reverse=True,
    )
    tag_counter: Counter[str] = Counter()
    for item in raw_items[:MAX_SEARCH_SCAN_ITEMS]:
        for t in item.get("tags") or []:
            if isinstance(t, str) and t.strip():
                tag_counter[t.strip()] += 1

    tags_list = [
        {"tag": tag, "count": cnt}
        for tag, cnt in sorted(tag_counter.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    result = {
        "tags": tags_list,
        "totalDistinct": len(tags_list),
        "scannedCount": len(raw_items),
        "capped": truncated,
        "capMessage": (
            f"Computed from the {MAX_SEARCH_SCAN_ITEMS:,} most recent expenses."
            if truncated
            else None
        ),
        "cached": False,
    }
    _TAGS_CACHE[user_id] = (now_mono + TAGS_CACHE_TTL_SECONDS, result)
    logger.info(
        "Listed distinct user tags",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "distinctCount": len(tags_list),
            "scannedCount": len(raw_items),
            "capped": truncated,
        },
    )
    return json_response(200, result)


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Route GET /expenses and GET /tags."""
    request_id = extract_request_id(event)
    user_id = extract_user_id(event)
    if not user_id:
        logger.warning("Missing JWT sub claim", extra={"requestId": request_id})
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user claim.")

    method = (
        event.get("requestContext", {}).get("http", {}).get("method", "")
        or event.get("httpMethod", "")
    ).upper()
    raw_path = event.get("rawPath") or event.get("path") or ""

    if method == "GET" and raw_path.endswith("/tags"):
        return _handle_get_tags(user_id, request_id)
    if method == "GET":
        return _handle_list_expenses(user_id, event, request_id)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported method or route.")
