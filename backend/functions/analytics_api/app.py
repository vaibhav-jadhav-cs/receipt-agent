"""Lambda handler for GET /analytics/summary, /analytics/gst, /analytics/guidance, and POST /analytics/guidance/snooze."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Any

from analytics import (
    compute_analytics_summary,
    compute_gst_summary,
    current_financial_year_start,
    financial_year_range,
    ist_today,
    month_range,
    parse_iso_date,
    previous_period_range,
    resolve_relative_period,
)
from config import get_expenses_table_name
from db import (
    batch_get_expenses,
    count_user_expense_backlog,
    get_dynamodb_resource,
    query_expenses_by_date_range,
)
from guidance_engine import compute_guidance_facts, compose_guidance_message
from utils import (
    error_response,
    extract_request_id,
    extract_user_id,
    get_logger,
    json_response,
    parse_json_body,
    utc_now_iso,
)

logger = get_logger(__name__)


def _parse_bool_param(raw: Any) -> bool:
    if raw is None or str(raw).strip() == "":
        return False
    val = str(raw).strip().lower()
    if val in ("true", "1", "yes"):
        return True
    if val in ("false", "0", "no"):
        return False
    raise ValueError("includeUnreviewed must be 'true' or 'false'.")


def _handle_summary(user_id: str, params: dict[str, Any], request_id: str | None) -> dict[str, Any]:
    raw_from = (params.get("from") or "").strip() or None
    raw_to = (params.get("to") or "").strip() or None

    try:
        include_unreviewed = _parse_bool_param(params.get("includeUnreviewed"))
        if raw_from and raw_to:
            d_from = parse_iso_date(raw_from)
            d_to = parse_iso_date(raw_to)
            if d_to < d_from:
                raise ValueError("'to' must be on or after 'from'.")
            from_date, to_date = d_from.isoformat(), d_to.isoformat()
        elif not raw_from and not raw_to:
            default_period = resolve_relative_period("this month")
            from_date, to_date = default_period["from"], default_period["to"]
        else:
            raise ValueError("Both 'from' and 'to' query parameters are required together.")
        prev_from, prev_to = previous_period_range(from_date, to_date)
    except ValueError as exc:
        return error_response(400, "INVALID_PARAMETERS", str(exc))

    expenses_table = get_expenses_table_name()
    index_items = query_expenses_by_date_range(expenses_table, user_id, from_date, to_date, raw=True)
    index_prev = query_expenses_by_date_range(expenses_table, user_id, prev_from, prev_to, raw=True)

    # Batch-fetch full items from base table because ByDate GSI does not project tags/expenseType/reimbursable.
    item_ids = [str(it["expenseId"]) for it in index_items if it.get("expenseId")]
    prev_ids = [str(it["expenseId"]) for it in index_prev if it.get("expenseId")]
    items = batch_get_expenses(expenses_table, user_id, item_ids, raw=True) if item_ids else []
    prev_items = batch_get_expenses(expenses_table, user_id, prev_ids, raw=True) if prev_ids else []
    backlog = count_user_expense_backlog(expenses_table, user_id)

    summary = compute_analytics_summary(
        items,
        prev_items,
        from_date=from_date,
        to_date=to_date,
        prev_from=prev_from,
        prev_to=prev_to,
        include_unreviewed=include_unreviewed,
        global_backlog_count=backlog["needsReviewCount"],
    )

    logger.info(
        "Computed analytics summary",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "from": from_date,
            "to": to_date,
            "expenseCount": summary["expenseCount"],
            "excludedNeedsReviewCount": summary["excludedNeedsReviewCount"],
        },
    )
    return json_response(200, summary)


def _handle_gst(user_id: str, params: dict[str, Any], request_id: str | None) -> dict[str, Any]:
    raw_month = (params.get("month") or "").strip() or None
    raw_fy = (params.get("fy") or "").strip() or None

    try:
        include_unreviewed = _parse_bool_param(params.get("includeUnreviewed"))
        if raw_month and raw_fy:
            raise ValueError("Provide either 'month' or 'fy', not both.")
        if raw_month:
            from_date, to_date = month_range(raw_month)
            period_label = raw_month
        elif raw_fy:
            if not raw_fy.isdigit() or len(raw_fy) != 4:
                raise ValueError("fy must be a 4-digit start year (e.g. 2026 for FY 2026-27).")
            fy_year = int(raw_fy)
            from_date, to_date = financial_year_range(fy_year)
            period_label = f"FY {fy_year}-{str(fy_year + 1)[-2:]}"
        else:
            fy_year = current_financial_year_start()
            from_date, to_date = financial_year_range(fy_year)
            period_label = f"FY {fy_year}-{str(fy_year + 1)[-2:]}"
    except ValueError as exc:
        return error_response(400, "INVALID_PARAMETERS", str(exc))

    items = query_expenses_by_date_range(
        get_expenses_table_name(), user_id, from_date, to_date, raw=True
    )
    report = compute_gst_summary(
        items,
        period_label=period_label,
        from_date=from_date,
        to_date=to_date,
        include_unreviewed=include_unreviewed,
    )

    logger.info(
        "Computed GST analytics",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "from": from_date,
            "to": to_date,
            "vendorCount": len(report["byVendor"]),
            "missingGstinCount": len(report["missingGstinExpenses"]),
        },
    )
    return json_response(200, report)


def _load_guidance_prefs(user_id: str) -> dict[str, Any]:
    table_name = os.environ.get("USER_PREFS_TABLE", "").strip()
    if not table_name:
        return {"language": "en", "snoozed": [], "enabled": True}
    item = get_dynamodb_resource().Table(table_name).get_item(Key={"userId": user_id}).get("Item") or {}
    return {
        "language": str(item.get("guidanceLanguage") or "en"),
        "snoozed": list(item.get("guidanceSnoozedCategories") or []),
        "enabled": bool(item.get("guidanceEnabled", True)),
    }


def _handle_guidance(user_id: str, request_id: str | None) -> dict[str, Any]:
    today = ist_today()
    from_date = (today - timedelta(days=400)).isoformat()
    to_date = today.isoformat()
    prefs = _load_guidance_prefs(user_id)
    expenses_table = get_expenses_table_name()
    index_items = query_expenses_by_date_range(expenses_table, user_id, from_date, to_date, raw=True)
    item_ids = [str(it["expenseId"]) for it in index_items if it.get("expenseId")]
    items = batch_get_expenses(expenses_table, user_id, item_ids, raw=True) if item_ids else []

    facts = compute_guidance_facts(
        items,
        today,
        snoozed_categories=prefs["snoozed"],
    )
    message, used_llm = compose_guidance_message(facts, language=prefs["language"])
    logger.info(
        "Computed adaptive guidance",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "status": facts["headline_status"],
            "learning": facts["learning"],
        },
    )
    return json_response(
        200,
        {
            "enabled": prefs["enabled"],
            "language": prefs["language"],
            "snoozedCategories": prefs["snoozed"],
            "message": message,
            "usedLlm": used_llm,
            "facts": facts,
        },
    )


def _handle_guidance_snooze(
    user_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        body = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    category = str(body.get("category") or "").strip()
    if not category or len(category) > 60:
        return error_response(400, "INVALID_CATEGORY", "category is required (1-60 chars).")

    action = str(body.get("action") or "snooze").strip().lower()
    if action not in ("snooze", "unsnooze"):
        return error_response(400, "INVALID_ACTION", "action must be 'snooze' or 'unsnooze'.")

    table_name = os.environ.get("USER_PREFS_TABLE", "").strip()
    if not table_name:
        return error_response(500, "CONFIG_ERROR", "USER_PREFS_TABLE is not configured.")

    prefs = _load_guidance_prefs(user_id)
    current = [c for c in prefs["snoozed"] if str(c).lower() != category.lower()]
    if action == "snooze":
        current.append(category)

    get_dynamodb_resource().Table(table_name).update_item(
        Key={"userId": user_id},
        UpdateExpression="SET guidanceSnoozedCategories = :s, updatedAt = :now",
        ExpressionAttributeValues={":s": current, ":now": utc_now_iso()},
    )
    logger.info(
        "Updated guidance snooze list",
        extra={"requestId": request_id, "userId": user_id, "action": action, "count": len(current)},
    )
    return json_response(200, {"snoozedCategories": current})


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Route GET /analytics/summary, /analytics/gst, /analytics/guidance, and POST /analytics/guidance/snooze."""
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
    params = event.get("queryStringParameters") or {}

    if method == "GET" and raw_path.endswith("/analytics/summary"):
        return _handle_summary(user_id, params, request_id)
    if method == "GET" and raw_path.endswith("/analytics/gst"):
        return _handle_gst(user_id, params, request_id)
    if method == "GET" and raw_path.endswith("/analytics/guidance"):
        return _handle_guidance(user_id, request_id)
    if method == "POST" and raw_path.endswith("/analytics/guidance/snooze"):
        return _handle_guidance_snooze(user_id, event, request_id)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported method or route.")
