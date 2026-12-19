"""Lambda handler for SaveExpense step: persist normalised, validated, categorised, and enriched expense."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from config import ExpenseStatus, get_expenses_table_name
from db import put_expense_if_not_exists, query_dup_hash_matches, query_user_expenses_capped
from parsing import extraction_to_dynamodb_fields
from refunds import (
    find_refund_match_candidates,
    is_credit_document,
    normalize_credit_note_amounts,
    validate_document_type,
    validate_payment_method,
)
from utils import get_logger, is_account_deleting, utc_now_iso
from validation import compute_dup_hash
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
    if is_account_deleting(user_id):
        logger.info("Skipping SaveExpense while account deletion is in progress", extra={"userId": user_id})
        return {"skipped": True, "reason": "ACCOUNT_DELETING"}
    receipt_id = event["receiptId"]
    raw_extraction = event.get("extraction") or {}
    categorization = event.get("categorization") or {}
    enrich_result = event.get("enrichResult") or {}

    doc_type = validate_document_type(enrich_result.get("documentType"))
    payment_method = validate_payment_method(enrich_result.get("paymentMethod"))
    payment_source = str(enrich_result.get("paymentMethodSource") or "PRINTED").strip().upper()
    if payment_source not in ("PRINTED", "USER"):
        payment_source = "PRINTED"

    is_credit = is_credit_document({"documentType": doc_type})
    extraction = normalize_credit_note_amounts(raw_extraction) if is_credit else raw_extraction

    issues = list(event.get("issues") or categorization.get("issues") or [])
    fallback_issue = categorization.get("fallbackIssue")
    if isinstance(fallback_issue, dict) and fallback_issue.get("code"):
        issues.append(fallback_issue)

    fields = extraction_to_dynamodb_fields(extraction)
    table_name = get_expenses_table_name()

    # Non-INVOICE documents include documentType in dupHash so credit notes never collide with invoices.
    if doc_type != "INVOICE":
        issues = [
            iss for iss in issues
            if iss.get("code") not in ("TOTAL_NOT_POSITIVE", "DUPLICATE_SUSPECTED")
        ]
        dup_hash = compute_dup_hash(
            fields.get("vendorName"),
            fields.get("invoiceDate"),
            fields.get("total"),
            document_type=doc_type,
        )
        if dup_hash:
            try:
                existing_dup_ids = [
                    eid for eid in query_dup_hash_matches(table_name, user_id, dup_hash)
                    if eid != receipt_id
                ]
                if existing_dup_ids:
                    issues.append(
                        {
                            "code": "DUPLICATE_SUSPECTED",
                            "severity": "WARNING",
                            "field": "total",
                            "message": f"Possible duplicate {doc_type.lower().replace('_', ' ')} detected.",
                        }
                    )
            except Exception:
                pass
    else:
        dup_hash = event.get("dupHash")

    needs_review = bool(
        categorization.get("needsReview", False)
        or any(i.get("severity") in ("ERROR", "WARNING") for i in issues)
        or any(i.get("code") == "LOW_CATEGORY_CONFIDENCE" for i in issues)
    )
    status = (
        ExpenseStatus.NEEDS_REVIEW.value
        if needs_review
        else ExpenseStatus.VALIDATED.value
    )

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
        "documentType": doc_type,
        "paymentMethod": payment_method,
        "paymentMethodSource": payment_source,
        "refundStatus": "NONE",
        "refundedAmount": Decimal("0"),
        **fields,
    }
    if dup_hash:
        # Omit dupHash when None because DynamoDB GSI key attributes cannot be NULL.
        item["dupHash"] = dup_hash
    if vendor_key:
        # Omit vendorKey when empty because DynamoDB GSI key attributes cannot be empty strings.
        item["vendorKey"] = vendor_key

    if is_credit:
        try:
            existing_expenses, _ = query_user_expenses_capped(table_name, user_id, max_scan=500)
            suggested = find_refund_match_candidates(item, existing_expenses)
            if suggested:
                item["suggestedMatches"] = suggested
        except Exception:
            item["suggestedMatches"] = []

    created = put_expense_if_not_exists(table_name, item)
    logger.info(
        "Saved expense record" if created else "Expense record already exists; skipped overwrite",
        extra={
            "userId": user_id,
            "receiptId": receipt_id,
            "expenseId": receipt_id,
            "expenseCreated": created,
            "status": status,
            "documentType": doc_type,
            "paymentMethod": payment_method,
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
