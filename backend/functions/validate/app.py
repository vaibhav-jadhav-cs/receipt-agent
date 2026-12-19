"""Lambda handler for Validate step: run deterministic validation rules & duplicate check."""

from __future__ import annotations

from typing import Any

from config import (
    get_confidence_threshold,
    get_expenses_table_name,
    get_max_receipt_age_days,
)
from db import query_dup_hash_matches
from merge import merge_extractions
from parsing import decimals_to_str
from utils import get_logger
from validation import compute_dup_hash, validate_expense

logger = get_logger(__name__)


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Validate merged or Textract-only extraction and check duplicate hash via GSI."""
    user_id = event["userId"]
    receipt_id = event["receiptId"]
    threshold = get_confidence_threshold()

    merge_result = event.get("mergeResult")
    if isinstance(merge_result, dict) and isinstance(merge_result.get("extraction"), dict):
        extraction = merge_result["extraction"]
        prior_issues = merge_result.get("issues") or []
    else:
        textract_ext = (event.get("extractResult") or {}).get("extraction") or {}
        normalized_merge = merge_extractions(textract_ext, None, threshold=threshold)
        extraction = normalized_merge["extraction"]
        prior_issues = normalized_merge["issues"]

    dup_hash = compute_dup_hash(
        extraction.get("vendorName"),
        extraction.get("invoiceDate"),
        extraction.get("total"),
    )
    existing_dup_ids: list[str] = []
    if dup_hash:
        existing_dup_ids = query_dup_hash_matches(
            get_expenses_table_name(),
            user_id,
            dup_hash,
        )

    validation = validate_expense(
        extraction,
        existing_dup_ids=existing_dup_ids,
        current_expense_id=receipt_id,
        threshold=threshold,
        max_age_days=get_max_receipt_age_days(),
        prior_issues=prior_issues,
    )

    logger.info(
        "Validated expense extraction",
        extra={
            "userId": user_id,
            "receiptId": receipt_id,
            "needsReview": validation["needsReview"],
            "issueCodes": [i["code"] for i in validation["issues"]],
            "overallConfidence": extraction.get("overallConfidence"),
        },
    )

    return decimals_to_str(
        {
            "extraction": extraction,
            "issues": validation["issues"],
            "needsReview": validation["needsReview"],
            "dupHash": validation["dupHash"],
        }
    )
