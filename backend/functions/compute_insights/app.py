"""Lambda handler for deterministic Insights computation, listing, refresh, and dismissal."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

from config import (
    get_expenses_table_name,
    get_insights_table_name,
    get_new_vendor_large_threshold,
    get_price_increase_min_absolute,
    get_price_increase_threshold_percent,
    get_spend_spike_min_amount,
    get_subscription_cancel_grace_days,
    get_usage_counters_table_name,
)
from db import (
    dismiss_user_insight,
    increment_insights_refresh_counter,
    query_expenses_by_date_range,
    query_price_items_by_user,
    query_price_observations_by_user,
    query_user_budgets,
    query_user_insights,
    query_user_subscriptions,
    scan_distinct_expense_users,
    upsert_insight_preserving_dismissed,
    upsert_subscription,
)
from insights_engine import detect_insights
from subscriptions import reconcile_user_subscriptions
from utils import (
    error_response,
    extract_request_id,
    extract_user_id,
    get_logger,
    guard_not_deleting,
    json_response,
    utc_now_iso,
)

logger = get_logger(__name__)

_MAX_REFRESHES_PER_HOUR = 10


def compute_and_store_insights_for_user(user_id: str) -> int:
    """Run all deterministic detectors for `user_id` and idempotently upsert insights."""
    expenses = query_expenses_by_date_range(get_expenses_table_name(), user_id, raw=True)
    budgets_table = os.environ.get("BUDGETS_TABLE", "").strip()
    budgets = query_user_budgets(budgets_table, user_id) if budgets_table else []
    p_items_tbl = os.environ.get("PRICE_ITEMS_TABLE", "").strip()
    p_obs_tbl = os.environ.get("PRICE_OBSERVATIONS_TABLE", "").strip()
    price_items = query_price_items_by_user(p_items_tbl, user_id) if p_items_tbl else None
    price_obs = query_price_observations_by_user(p_obs_tbl, user_id) if p_obs_tbl else None
    detected = detect_insights(
        expenses,
        budgets=budgets,
        price_items=price_items,
        price_observations=price_obs,
        spend_spike_min_amount=get_spend_spike_min_amount(),
        new_vendor_large_threshold=get_new_vendor_large_threshold(),
        price_increase_percent=get_price_increase_threshold_percent(),
        price_increase_min_inr=get_price_increase_min_absolute(),
    )
    now = utc_now_iso()
    subs_table = os.environ.get("SUBSCRIPTIONS_TABLE", "").strip()
    if subs_table:
        existing_subs = query_user_subscriptions(subs_table, user_id)
        upserted_subs, sub_insights = reconcile_user_subscriptions(
            raw_expenses=expenses,
            existing_subscriptions=existing_subs,
            now_iso=now,
            cancel_grace_days=get_subscription_cancel_grace_days(),
        )
        for sub_item in upserted_subs:
            sub_item["userId"] = user_id
            upsert_subscription(subs_table, sub_item)
        detected.extend(sub_insights)

    insights_table = get_insights_table_name()
    for ins in detected:
        upsert_insight_preserving_dismissed(
            insights_table,
            user_id,
            ins["insightId"],
            insight_type=ins["type"],
            severity=ins["severity"],
            data=ins["data"],
            created_at=now,
        )
    # Extension point (Step 6): send SNS/SES email alerts when BUDGET_NEAR or BUDGET_EXCEEDED
    # (or HIGH-severity insights) are newly triggered. Do not implement email sending yet.
    return len(detected)


def _handle_scheduled_run(request_id: str | None) -> dict[str, Any]:
    users = scan_distinct_expense_users(get_expenses_table_name())
    total_detected = 0
    for uid in users:
        total_detected += compute_and_store_insights_for_user(uid)

    logger.info(
        "Completed scheduled nightly insights run",
        extra={
            "requestId": request_id,
            "usersProcessed": len(users),
            "insightsUpserted": total_detected,
        },
    )
    return {"usersProcessed": len(users), "insightsUpserted": total_detected}


def _handle_get_insights(
    user_id: str,
    params: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    include_dismissed = str(params.get("includeDismissed") or "").strip().lower() == "true"
    insights = query_user_insights(
        get_insights_table_name(),
        user_id,
        include_dismissed=include_dismissed,
    )
    active_count = sum(1 for item in insights if not item.get("dismissed", False))
    logger.info(
        "Listed user insights",
        extra={"requestId": request_id, "userId": user_id, "count": len(insights)},
    )
    return json_response(200, {"insights": insights, "activeCount": active_count})


def _handle_refresh_insights(user_id: str, request_id: str | None) -> dict[str, Any]:
    utc_now = datetime.now(timezone.utc)
    ttl_epoch = int((utc_now + timedelta(days=2)).timestamp())
    allowed = increment_insights_refresh_counter(
        get_usage_counters_table_name(),
        user_id,
        utc_now.strftime("%Y-%m-%dT%H"),
        max_per_hour=_MAX_REFRESHES_PER_HOUR,
        ttl_epoch=ttl_epoch,
    )
    if not allowed:
        return error_response(
            429,
            "RATE_LIMIT_EXCEEDED",
            "Insights refresh rate limit reached (max 10 per hour). Please wait before refreshing again.",
        )

    detected_count = compute_and_store_insights_for_user(user_id)
    insights = query_user_insights(get_insights_table_name(), user_id, include_dismissed=False)
    logger.info(
        "Refreshed user insights",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "detectedCount": detected_count,
            "activeCount": len(insights),
        },
    )
    return json_response(
        200,
        {
            "insights": insights,
            "activeCount": len(insights),
            "detectedCount": detected_count,
        },
    )


def _handle_dismiss_insight(
    user_id: str,
    raw_insight_id: str,
    request_id: str | None,
) -> dict[str, Any]:
    insight_id = unquote(raw_insight_id).strip()
    if not insight_id:
        return error_response(400, "INVALID_REQUEST", "insightId path parameter is required.")

    updated = dismiss_user_insight(
        get_insights_table_name(),
        user_id,
        insight_id,
        utc_now_iso(),
    )
    if not updated:
        return error_response(404, "NOT_FOUND", "Insight not found.")

    logger.info(
        "Dismissed insight",
        extra={"requestId": request_id, "userId": user_id, "insightId": insight_id},
    )
    return json_response(200, {"insight": updated})


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Handle EventBridge nightly schedule as well as HTTP API /insights routes."""
    request_id = extract_request_id(event)
    is_http = "requestContext" in event and (
        "http" in event.get("requestContext", {}) or "httpMethod" in event
    )
    if not is_http or event.get("source") == "aws.events":
        return _handle_scheduled_run(request_id)

    user_id = extract_user_id(event)
    if not user_id:
        logger.warning("Missing JWT sub claim", extra={"requestId": request_id})
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user claim.")

    method = (
        event.get("requestContext", {}).get("http", {}).get("method", "")
        or event.get("httpMethod", "")
    ).upper()
    blocked = guard_not_deleting(user_id, method=method)
    if blocked:
        return blocked
    raw_path = event.get("rawPath") or event.get("path") or ""
    path_params = event.get("pathParameters") or {}
    params = event.get("queryStringParameters") or {}

    if method == "GET" and raw_path.rstrip("/").endswith("/insights"):
        return _handle_get_insights(user_id, params, request_id)
    if method == "POST" and raw_path.endswith("/insights/refresh"):
        return _handle_refresh_insights(user_id, request_id)
    if method == "POST" and raw_path.endswith("/dismiss") and path_params.get("id"):
        return _handle_dismiss_insight(user_id, path_params["id"], request_id)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported method or route.")
