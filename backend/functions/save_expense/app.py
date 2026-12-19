"""Lambda handler for SaveExpense step: persist normalised, validated, and categorised expense."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from config import ExpenseStatus, get_expenses_table_name
from db import put_expense_if_not_exists
from parsing import extraction_to_dynamodb_fields
from utils import get_logger, utc_now_iso
from vendor_key import normalize_vendor_key

logger = get_logger(__name__)


def _to_decimal_or_none(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        dec = Decimal(str(raw))
        return dec if dec.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """
    Create an Expenses item keyed by (userId, expenseId=receiptId) using a
    conditional put so retries never create duplicates or overwrite later edits.
    """
    user_id = event["userId"]
    receipt_id = event["receiptId"]
    extraction = event.get("extraction") or {}
    categorization = event.get("categorization") or {}

    issues = list(event.get("issues") or categorization.get("issues") or [])
    fallback_issue = categorization.get("fallbackIssue")
    if isinstance(fallback_issue, dict) and fallback_issue.get("code"):
        issues.append(fallback_issue)

    needs_review = bool(
        event.get("needsReview", False)
        or categorization.get("needsReview", False)
        or any(i.get("severity") in ("ERROR", "WARNING") for i in issues)
        or any(i.get("code") == "LOW_CATEGORY_CONFIDENCE" for i in issues)
    )
    dup_hash = event.get("dupHash")
    table_name = get_expenses_table_name()

    status = (
        ExpenseStatus.NEEDS_REVIEW.value
        if needs_review
        else ExpenseStatus.VALIDATED.value
    )

    fields = extraction_to_dynamodb_fields(extraction)
    vendor_key = categorization.get("vendorKey") or normalize_vendor_key(fields.get("vendorName")) or None

    item: dict[str, Any] = {
        "userId": user_id,
        "expenseId": receipt_id,
        "receiptId": receipt_id,
        "s3Key": event.get("key"),
        "contentType": event.get("contentType"),
        "status": status,
        "createdAt": utc_now_iso(),
        "issues": issues,
        "needsReview": needs_review,
        "version": 1,
        "editHistory": [],
        "category": categorization.get("category"),
        "categorySource": categorization.get("categorySource"),
        "categoryConfidence": _to_decimal_or_none(categorization.get("categoryConfidence")),
        "categoryRationale": categorization.get("categoryRationale"),
        **fields,
    }
    if dup_hash:
        # Omit dupHash when None because DynamoDB GSI key attributes cannot be NULL.
        item["dupHash"] = dup_hash
    if vendor_key:
        # Omit vendorKey when empty because DynamoDB GSI key attributes cannot be empty strings.
        item["vendorKey"] = vendor_key

    created = put_expense_if_not_exists(table_name, item)
    logger.info(
        "Saved expense record" if created else "Expense record already exists; skipped overwrite",
        extra={
            "userId": user_id,
            "receiptId": receipt_id,
            "expenseId": receipt_id,
            "expenseCreated": created,
            "status": status,
            "category": item.get("category"),
            "categorySource": item.get("categorySource"),
            "issueCount": len(issues),
            "overallConfidence": str(fields["overallConfidence"]),
        },
    )

    return {
        "expenseId": receipt_id,
        "created": created,
        "status": status,
    }
