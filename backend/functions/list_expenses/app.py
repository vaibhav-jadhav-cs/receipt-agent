"""Lambda handler for GET /expenses with status, category, categorySource filters and pagination."""

from __future__ import annotations

from typing import Any

from config import CategorySource, ExpenseStatus, get_expenses_table_name
from db import query_user_expenses_paginated
from utils import (
    error_response,
    extract_request_id,
    extract_user_id,
    get_logger,
    json_response,
)

logger = get_logger(__name__)

_VALID_STATUSES = frozenset(status.value for status in ExpenseStatus)
_VALID_CATEGORY_SOURCES = frozenset(src.value for src in CategorySource)


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Return the caller's expenses ordered newest first with optional filters & pagination."""
    request_id = extract_request_id(event)
    user_id = extract_user_id(event)
    if not user_id:
        logger.warning("Missing JWT sub claim", extra={"requestId": request_id})
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user claim.")

    params = event.get("queryStringParameters") or {}
    status_filter = (params.get("status") or "").strip().upper() or None
    if status_filter and status_filter not in _VALID_STATUSES:
        return error_response(
            400,
            "INVALID_STATUS",
            f"Unsupported status filter '{status_filter}'.",
        )

    category_filter = (params.get("category") or "").strip() or None
    vendor_filter = (params.get("vendor") or "").strip() or None
    raw_missing_breakup = (params.get("missingTaxBreakup") or "").strip().lower()
    if raw_missing_breakup in ("", "false", "0", "no"):
        missing_tax_breakup = False
    elif raw_missing_breakup in ("true", "1", "yes"):
        missing_tax_breakup = True
    else:
        return error_response(
            400,
            "INVALID_PARAMETER",
            "missingTaxBreakup must be 'true' or 'false'.",
        )
    category_source_filter = (params.get("categorySource") or "").strip().upper() or None
    if category_source_filter and category_source_filter not in _VALID_CATEGORY_SOURCES:
        return error_response(
            400,
            "INVALID_CATEGORY_SOURCE",
            f"Unsupported categorySource filter '{category_source_filter}'.",
        )

    raw_limit = params.get("limit")
    limit = 50
    if raw_limit is not None and str(raw_limit).strip() != "":
        try:
            limit = max(1, min(100, int(raw_limit)))
        except ValueError:
            return error_response(400, "INVALID_LIMIT", "limit must be an integer between 1 and 100.")

    next_token = (params.get("nextToken") or "").strip() or None

    try:
        result = query_user_expenses_paginated(
            get_expenses_table_name(),
            user_id,
            status_filter=status_filter,
            category_filter=category_filter,
            category_source_filter=category_source_filter,
            vendor_filter=vendor_filter,
            missing_tax_breakup=missing_tax_breakup,
            limit=limit,
            next_token=next_token,
        )
    except Exception:
        logger.exception(
            "Failed to query user expenses",
            extra={"requestId": request_id, "userId": user_id},
        )
        return error_response(500, "INTERNAL_ERROR", "Unable to list expenses.")

    logger.info(
        "Listed expenses",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "statusFilter": status_filter,
            "categoryFilter": category_filter,
            "categorySourceFilter": category_source_filter,
            "count": result["count"],
        },
    )
    return json_response(200, result)
