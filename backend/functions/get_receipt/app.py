"""Lambda handler for GET /receipts/{receiptId}."""

from __future__ import annotations

from typing import Any

import boto3
from botocore.config import Config

from config import (
    PRESIGN_EXPIRY_SECONDS,
    get_expenses_table_name,
    get_receipts_bucket,
    get_receipts_table_name,
)
from db import get_expense_by_id, get_receipt_by_id
from utils import (
    error_response,
    extract_request_id,
    extract_user_id,
    get_logger,
    json_response,
)

logger = get_logger(__name__)


def _get_s3_client() -> Any:
    return boto3.client("s3", config=Config(signature_version="s3v4"))


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """
    Return the caller's receipt, its extracted expense (if any), and a short-lived
    presigned GET URL for the original uploaded file. Returns 404 for missing items
    or items belonging to another user.
    """
    request_id = extract_request_id(event)
    user_id = extract_user_id(event)
    if not user_id:
        logger.warning("Missing JWT sub claim", extra={"requestId": request_id})
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user claim.")

    receipt_id = (event.get("pathParameters") or {}).get("receiptId", "").strip()
    if not receipt_id:
        return error_response(400, "INVALID_REQUEST", "receiptId path parameter is required.")

    try:
        receipts_table = get_receipts_table_name()
        expenses_table = get_expenses_table_name()
        bucket = get_receipts_bucket()

        receipt = get_receipt_by_id(receipts_table, user_id, receipt_id)
        if not receipt:
            # Return 404 uniformly without leaking whether another user owns this ID.
            return error_response(404, "NOT_FOUND", "Receipt not found.")

        expense = get_expense_by_id(expenses_table, user_id, receipt_id)

        original_url: str | None = None
        s3_key = receipt.get("s3Key")
        if isinstance(s3_key, str) and s3_key:
            original_url = _get_s3_client().generate_presigned_url(
                ClientMethod="get_object",
                Params={"Bucket": bucket, "Key": s3_key},
                ExpiresIn=PRESIGN_EXPIRY_SECONDS,
            )
    except Exception:
        logger.exception(
            "Failed to retrieve receipt detail",
            extra={"requestId": request_id, "userId": user_id, "receiptId": receipt_id},
        )
        return error_response(500, "INTERNAL_ERROR", "Unable to retrieve receipt detail.")

    logger.info(
        "Retrieved receipt detail",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "receiptId": receipt_id,
            "status": receipt.get("status"),
            "hasExpense": expense is not None,
        },
    )

    return json_response(
        200,
        {
            "receipt": receipt,
            "expense": expense,
            "originalUrl": original_url,
        },
    )
