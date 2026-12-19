"""Lambda handler for GET /receipts."""

from __future__ import annotations

from typing import Any

from config import get_receipts_table_name
from db import query_user_receipts
from utils import (
    error_response,
    extract_request_id,
    extract_user_id,
    get_logger,
    json_response,
)

logger = get_logger(__name__)


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Return the authenticated caller's receipts ordered newest first."""
    request_id = extract_request_id(event)
    user_id = extract_user_id(event)
    if not user_id:
        logger.warning("Missing JWT sub claim", extra={"requestId": request_id})
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user claim.")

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
