"""Lambda handler for MarkFailed step: record clean failure details on Receipts."""

from __future__ import annotations

import json
from typing import Any

from config import get_receipts_table_name
from db import mark_receipt_failed
from utils import get_logger, utc_now_iso

logger = get_logger(__name__)

_MAX_ERROR_MESSAGE_LEN = 240


def _extract_error_details(error_obj: dict[str, Any] | None) -> tuple[str, str]:
    if not isinstance(error_obj, dict):
        return "EXTRACTION_FAILED", "Receipt extraction failed."

    raw_error = str(error_obj.get("Error") or "EXTRACTION_FAILED")
    raw_cause = error_obj.get("Cause")

    message = ""
    if isinstance(raw_cause, str) and raw_cause.strip():
        try:
            parsed_cause = json.loads(raw_cause)
            if isinstance(parsed_cause, dict):
                message = str(parsed_cause.get("errorMessage") or raw_cause)
            else:
                message = raw_cause
        except json.JSONDecodeError:
            message = raw_cause
    else:
        message = "Receipt extraction failed."

    code = raw_error
    if message.startswith("UNSUPPORTED_DOCUMENT:") or raw_error == "UnsupportedDocumentError":
        code = "UNSUPPORTED_DOCUMENT"
        message = message.removeprefix("UNSUPPORTED_DOCUMENT:").strip() or (
            "Unsupported file or multi-page PDF."
        )

    short_message = " ".join(message.split())[:_MAX_ERROR_MESSAGE_LEN]
    return code[:64], short_message


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Update the Receipts item to FAILED with a readable errorCode and errorMessage."""
    user_id = event["userId"]
    receipt_id = event["receiptId"]
    error_code, error_message = _extract_error_details(event.get("error"))

    mark_receipt_failed(
        table_name=get_receipts_table_name(),
        user_id=user_id,
        receipt_id=receipt_id,
        error_code=error_code,
        error_message=error_message,
        failed_at=utc_now_iso(),
    )

    logger.info(
        "Marked receipt as FAILED",
        extra={"userId": user_id, "receiptId": receipt_id, "errorCode": error_code},
    )
    return {"status": "FAILED", "errorCode": error_code}
