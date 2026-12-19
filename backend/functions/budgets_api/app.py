"""Lambda handler for /budgets CRUD and GET /budgets/status."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import unquote

from analytics import compute_budget_statuses, ist_today, month_range
from config import (
    BUDGET_TOTAL_KEY,
    DEFAULT_BUDGET_ALERT_PERCENT,
    DEFAULT_CURRENCY,
    MAX_BUDGETS_PER_USER,
    get_budgets_table_name,
    get_categories_table_name,
    get_expenses_table_name,
)
from db import (
    delete_user_budget,
    ensure_user_categories,
    query_expenses_by_date_range,
    query_user_budgets,
    upsert_user_budget,
)
from utils import (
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

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def _parse_monthly_limit(raw_val: Any) -> Decimal:
    if raw_val is None or isinstance(raw_val, bool):
        raise ValueError("monthlyLimit must be a positive decimal amount.")
    try:
        dec = Decimal(str(raw_val).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("monthlyLimit must be a valid decimal amount.") from exc
    if not dec.is_finite() or dec <= Decimal("0"):
        raise ValueError("monthlyLimit must be greater than zero.")
    quantized = dec.quantize(Decimal("0.01"))
    if dec != quantized:
        raise ValueError("monthlyLimit can have at most 2 decimal places.")
    return quantized


def _parse_alert_percent(raw_val: Any) -> int:
    if raw_val is None or raw_val == "":
        return DEFAULT_BUDGET_ALERT_PERCENT
    if isinstance(raw_val, bool):
        raise ValueError("alertAtPercent must be an integer between 50 and 99.")
    try:
        val = int(raw_val)
    except (ValueError, TypeError) as exc:
        raise ValueError("alertAtPercent must be an integer between 50 and 99.") from exc
    if str(raw_val).strip() != str(val) and not isinstance(raw_val, int):
        raise ValueError("alertAtPercent must be an integer between 50 and 99.")
    if val < 50 or val > 99:
        raise ValueError("alertAtPercent must be between 50 and 99.")
    return val


def _handle_get_budgets(user_id: str, request_id: str | None) -> dict[str, Any]:
    budgets = query_user_budgets(get_budgets_table_name(), user_id)
    logger.info(
        "Listed budgets",
        extra={"requestId": request_id, "userId": user_id, "count": len(budgets)},
    )
    return json_response(
        200,
        {
            "budgets": budgets,
            "count": len(budgets),
            "maxBudgets": MAX_BUDGETS_PER_USER,
        },
    )


def _handle_put_budget(
    user_id: str,
    raw_key: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    budget_key = unquote(raw_key).strip()
    if not budget_key or len(budget_key) > 60:
        return error_response(400, "INVALID_BUDGET_KEY", "budgetKey must be 1 to 60 characters.")

    try:
        payload = parse_json_body(event)
        monthly_limit = _parse_monthly_limit(payload.get("monthlyLimit"))
        raw_cur = payload.get("currency")
        currency = (
            str(raw_cur).strip().upper()
            if raw_cur is not None and str(raw_cur).strip()
            else DEFAULT_CURRENCY
        )
        if not _CURRENCY_RE.match(currency):
            raise ValueError("currency must be a 3-letter ISO code (e.g. INR, USD).")
        alert_pct = _parse_alert_percent(payload.get("alertAtPercent"))
    except ValueError as exc:
        return error_response(400, "INVALID_BUDGET", str(exc))

    now = utc_now_iso()
    if budget_key != BUDGET_TOTAL_KEY:
        allowed_cats = {
            c["categoryName"]
            for c in ensure_user_categories(get_categories_table_name(), user_id, now)
        }
        if budget_key not in allowed_cats:
            return error_response(
                400,
                "INVALID_CATEGORY",
                f"budgetKey '{budget_key}' must be '{BUDGET_TOTAL_KEY}' or one of your categories.",
            )

    try:
        budget = upsert_user_budget(
            get_budgets_table_name(),
            user_id,
            budget_key,
            monthly_limit=monthly_limit,
            currency=currency,
            alert_at_percent=alert_pct,
            now=now,
            max_budgets=MAX_BUDGETS_PER_USER,
        )
    except ValueError as exc:
        return error_response(400, "BUDGET_LIMIT_EXCEEDED", str(exc))

    logger.info(
        "Upserted user budget",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "budgetKey": budget_key,
            "currency": currency,
            "alertAtPercent": alert_pct,
        },
    )
    return json_response(200, {"budget": budget})


def _handle_delete_budget(
    user_id: str,
    raw_key: str,
    request_id: str | None,
) -> dict[str, Any]:
    budget_key = unquote(raw_key).strip()
    if not budget_key:
        return error_response(400, "INVALID_BUDGET_KEY", "budgetKey is required.")

    deleted = delete_user_budget(get_budgets_table_name(), user_id, budget_key)
    if not deleted:
        return error_response(404, "NOT_FOUND", "Budget not found.")

    logger.info(
        "Deleted user budget",
        extra={"requestId": request_id, "userId": user_id, "budgetKey": budget_key},
    )
    return json_response(200, {"deleted": budget_key})


def _handle_budget_status(
    user_id: str,
    params: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    raw_month = (params.get("month") or "").strip()
    month_str = raw_month or ist_today().strftime("%Y-%m")
    try:
        from_date, to_date = month_range(month_str)
    except ValueError as exc:
        return error_response(400, "INVALID_MONTH", str(exc))

    budgets = query_user_budgets(get_budgets_table_name(), user_id)
    month_expenses = query_expenses_by_date_range(
        get_expenses_table_name(),
        user_id,
        from_date,
        to_date,
        raw=True,
    )
    report = compute_budget_statuses(
        budgets,
        month_expenses,
        month_str=month_str,
    )

    logger.info(
        "Computed monthly budget status",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "month": month_str,
            "budgetCount": len(report["budgets"]),
            "excludedNeedsReviewCount": report["excludedNeedsReviewCount"],
        },
    )
    return json_response(200, report)


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Route /budgets, /budgets/{budgetKey}, and /budgets/status."""
    request_id = extract_request_id(event)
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
    params = event.get("queryStringParameters") or {}
    path_params = event.get("pathParameters") or {}

    if method == "GET" and raw_path.endswith("/budgets/status"):
        return _handle_budget_status(user_id, params, request_id)
    if method == "GET" and raw_path.endswith("/budgets"):
        return _handle_get_budgets(user_id, request_id)

    raw_key = path_params.get("budgetKey") or ""
    if not raw_key and "/budgets/" in raw_path:
        raw_key = raw_path.rsplit("/budgets/", 1)[-1]

    if method == "PUT" and raw_key:
        return _handle_put_budget(user_id, raw_key, event, request_id)
    if method == "DELETE" and raw_key:
        return _handle_delete_budget(user_id, raw_key, request_id)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported method or route.")
