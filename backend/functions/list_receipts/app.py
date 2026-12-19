"""Lambda handler for GET /receipts and GET /receipts/status?ids=a,b,c."""

from __future__ import annotations

import os
from typing import Any

from config import MAX_STATUS_BATCH_IDS, get_receipts_table_name
from db import (
    batch_get_expenses,
    batch_get_receipts,
    query_user_receipts,
)
from utils import (
    error_response,
    extract_request_id,
    extract_user_id,
    get_logger,
    json_response,
)

logger = get_logger(__name__)


def _handle_batch_status(
    user_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    params = event.get("queryStringParameters") or {}
    raw_ids = str(params.get("ids") or "").strip()
    if not raw_ids:
        return error_response(400, "INVALID_IDS", "ids query parameter is required (e.g. ids=id1,id2).")

    ids = [part.strip() for part in raw_ids.split(",") if part.strip()]
    unique_ids = list(dict.fromkeys(ids))
    if not unique_ids:
        return error_response(400, "INVALID_IDS", "ids query parameter must contain at least one receipt ID.")
    if len(unique_ids) > MAX_STATUS_BATCH_IDS:
        return error_response(
            400,
            "TOO_MANY_IDS",
            f"At most {MAX_STATUS_BATCH_IDS} receipt IDs can be queried per request.",
        )

    receipts_table = get_receipts_table_name()
    receipts_map = batch_get_receipts(receipts_table, user_id, unique_ids)

    expenses_table = os.environ.get("EXPENSES_TABLE", "").strip()
    expense_ids = [
        str(r["expenseId"])
        for r in receipts_map.values()
        if r.get("expenseId")
    ]
    expenses_map: dict[str, dict[str, Any]] = {}
    if expenses_table and expense_ids:
        for exp in batch_get_expenses(expenses_table, user_id, expense_ids, raw=False):
            if exp.get("expenseId"):
                expenses_map[str(exp["expenseId"])] = exp

    statuses: dict[str, dict[str, Any]] = {}
    for rid in unique_ids:
        rec = receipts_map.get(rid)
        if not rec:
            # Unknown or foreign IDs return uniform not_found without leaking existence.
            statuses[rid] = {"status": "not_found"}
            continue
        exp_id = rec.get("expenseId")
        exp = expenses_map.get(str(exp_id)) if exp_id else None
        statuses[rid] = {
            "status": rec.get("status"),
            "errorCode": rec.get("errorCode"),
            "errorMessage": rec.get("errorMessage"),
            "expenseId": exp_id,
            "overallConfidence": rec.get("overallConfidence"),
            "expenseStatus": exp.get("status") if exp else None,
            "preprocessApplied": rec.get("preprocessApplied"),
        }

    logger.info(
        "Polled batch receipt statuses",
        extra={"requestId": request_id, "userId": user_id, "requestedCount": len(unique_ids)},
    )
    return json_response(200, {"statuses": statuses})


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Dispatch GET /receipts and GET /receipts/status."""
    request_id = extract_request_id(event)
    user_id = extract_user_id(event)
    if not user_id:
        logger.warning("Missing JWT sub claim", extra={"requestId": request_id})
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user claim.")

    http_ctx = (event.get("requestContext") or {}).get("http") or {}
    raw_path = (event.get("rawPath") or http_ctx.get("path") or event.get("path") or "").rstrip("/")

    if raw_path == "/receipts/status":
        return _handle_batch_status(user_id, event, request_id)

    try:
        table_name = get_receipts_table_name()
        receipts = query_user_receipts(table_name, user_id)
    except Exception:
        logger.exception(
            "Failed to query user receipts",
            extra={"requestId": request_id, "userId": user_id},
        )
        return error_response(500, "INTERNAL_ERROR", "Unable to list receipts.")

    logger.info(
        "Listed receipts",
        extra={"requestId": request_id, "userId": user_id, "count": len(receipts)},
    )
    return json_response(200, {"receipts": receipts, "count": len(receipts)})
