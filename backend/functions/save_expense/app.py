"""Lambda handler for SaveExpense step: persist normalised, validated, categorised, and enriched expense."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from decimal import Decimal, InvalidOperation
from statistics import median
from typing import Any

import boto3
from botocore.exceptions import ClientError

from autopilot_policy import (
    build_audit_record,
    compute_vendor_stats_from_history,
    detect_auto_tags,
    evaluate_auto_approve,
    normalize_autopilot_settings,
)
from config import ExpenseStatus, get_expenses_table_name
from db import (
    put_expense_if_not_exists,
    query_dup_hash_matches,
    query_expenses_by_vendor_key,
    query_user_expenses_capped,
    sanitize_for_dynamodb,
)
from parsing import extraction_to_dynamodb_fields
from refunds import (
    find_refund_match_candidates,
    is_credit_document,
    normalize_credit_note_amounts,
    validate_document_type,
    validate_payment_method,
)
from utils import get_logger, is_account_deleting, safe_log, utc_now_iso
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

    # Deterministic Autopilot evaluation (fail-closed, idempotent audit write, EMF metrics)
    autopilot_audits: list[dict[str, Any]] = []
    prefs_tbl_name = os.environ.get("USER_PREFS_TABLE", "").strip()
    audit_tbl_name = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
    ap_metric_name = "AutopilotHeldBack"
    ap_failing_codes: list[str] = []

    if is_credit:
        ap_failing_codes = ["CREDIT_NOTE"]
        item["autopilotReason"] = "Credit note requires manual review or refund matching."
        item["autopilotDecision"] = {
            "approved": False,
            "rule": "CREDIT_NOTE",
            "failingCodes": ap_failing_codes,
            "reason": item["autopilotReason"],
        }
    elif prefs_tbl_name:
        try:
            ddb = boto3.resource("dynamodb")
            pref = ddb.Table(prefs_tbl_name).get_item(Key={"userId": user_id}).get("Item") or {}
            ap_settings = normalize_autopilot_settings(pref.get("autopilotSettings"))
            if ap_settings["optedIn"] and ap_settings["level"] != "OFF":
                dup_ids: list[str] = []
                if dup_hash:
                    dup_ids = [eid for eid in query_dup_hash_matches(table_name, user_id, dup_hash) if eid != receipt_id]
                if dup_ids and ap_settings["rules"].get("duplicateMerge", True):
                    before_snap = {"hidden": False, "status": status, "needsReview": needs_review}
                    item["hidden"] = True
                    item["mergedInto"] = dup_ids[0]
                    item["notes"] = "merged duplicate"
                    item["autopilotReason"] = f"Merged exact duplicate into {dup_ids[0][:8]}"
                    item["autopilotDecision"] = {
                        "approved": False,
                        "rule": "MERGE_DUPLICATE",
                        "failingCodes": ["DUPLICATE_DETECTED"],
                        "reason": item["autopilotReason"],
                    }
                    ap_failing_codes = ["DUPLICATE_DETECTED"]
                    ap_metric_name = "AutopilotApproved"
                    autopilot_audits.append(
                        build_audit_record(
                            user_id,
                            what="MERGE_DUPLICATE",
                            why=f"Exact duplicate hash matched existing expense {dup_ids[0]}",
                            before=before_snap,
                            after={"hidden": True, "mergedInto": dup_ids[0], "notes": "merged duplicate"},
                            target_table=table_name,
                            target_key={"userId": user_id, "expenseId": receipt_id},
                            expense_id=receipt_id,
                            audit_id=f"MERGE_DUPLICATE#{receipt_id}",
                        )
                    )
                else:
                    v_stats: dict[str, Any] = {"confirmedCount": 0, "usualAmount": None}
                    if vendor_key:
                        hist = query_expenses_by_vendor_key(table_name, user_id, vendor_key)
                        confirmed = [h for h in hist if h.get("expenseId") != receipt_id and h.get("status") == "CONFIRMED"]
                        v_stats = compute_vendor_stats_from_history(confirmed)
                    decision = evaluate_auto_approve(
                        item,
                        settings=ap_settings,
                        vendor_stats=v_stats,
                        is_duplicate=bool(dup_ids),
                    )
                    ap_failing_codes = list(decision.get("failingCodes") or ([] if decision["approved"] else [decision["rule"]]))
                    ap_reasons = list(
                        decision.get("reasons")
                        or ([] if decision["approved"] else [{"code": decision["rule"], "humanSentence": decision["reason"]}])
                    )
                    if not decision["approved"] and not ap_reasons:
                        safe_log(
                            logger,
                            "WARNING",
                            "autopilot_held_back_empty_reasons",
                            extra={"expenseIdHash": hashlib.sha256(str(receipt_id).encode("utf-8")).hexdigest()[:12]},
                        )
                    item["autopilotReason"] = decision["reason"]
                    item["autopilotReasons"] = ap_reasons
                    item["autopilotDecision"] = {
                        "approved": bool(decision["approved"]),
                        "rule": decision["rule"],
                        "failingCodes": ap_failing_codes,
                        "reason": decision["reason"],
                        "reasons": ap_reasons,
                    }
                    if decision["approved"]:
                        ap_metric_name = "AutopilotApproved"
                        if decision.get("gstinWarning"):
                            item["gstinWarning"] = decision["gstinWarning"]
                            item["gstinIssueCode"] = decision.get("gstinIssueCode") or "GSTIN_CHECKSUM_MISMATCH"
                        if decision.get("taxBreakupWarning"):
                            item["taxBreakupWarning"] = decision["taxBreakupWarning"]
                            item["taxBreakupIssueCode"] = decision.get("taxBreakupIssueCode") or "TAX_BREAKUP_INCOMPLETE"
                        before_snap = {"status": status, "needsReview": needs_review, "autopilotApproved": False}
                        item["status"] = ExpenseStatus.CONFIRMED.value
                        item["needsReview"] = False
                        item["autopilotApproved"] = True
                        status = ExpenseStatus.CONFIRMED.value
                        needs_review = False
                        autopilot_audits.append(
                            build_audit_record(
                                user_id,
                                what="AUTO_APPROVE",
                                why=decision["reason"],
                                before=before_snap,
                                after={"status": status, "needsReview": False, "autopilotApproved": True},
                                target_table=table_name,
                                target_key={"userId": user_id, "expenseId": receipt_id},
                                expense_id=receipt_id,
                                audit_id=f"AUTO_APPROVE#{receipt_id}",
                            )
                        )
                    else:
                        # Fail closed to NEEDS_REVIEW when held back
                        item["status"] = ExpenseStatus.NEEDS_REVIEW.value
                        item["needsReview"] = True
                        status = ExpenseStatus.NEEDS_REVIEW.value
                        needs_review = True
                if ap_settings["rules"].get("autoTag", True) and not item.get("hidden"):
                    tag_info = detect_auto_tags(item)
                    if tag_info["tags"]:
                        item["tags"] = sorted(set(list(item.get("tags") or []) + tag_info["tags"]))
                    if tag_info["suggestedExpenseType"] and not item.get("expenseType"):
                        item["suggestedExpenseType"] = tag_info["suggestedExpenseType"]
            else:
                ap_failing_codes = ["AUTOPILOT_OFF"]
                item["autopilotReason"] = "Autopilot is paused."
                item["autopilotDecision"] = {
                    "approved": False,
                    "rule": "AUTOPILOT_OFF",
                    "failingCodes": ap_failing_codes,
                    "reason": item["autopilotReason"],
                }
        except Exception:
            # Fail closed on any settings/DB read error: force NEEDS_REVIEW, never auto-approve
            ap_metric_name = "AutopilotError"
            ap_failing_codes = ["SETTINGS_READ_FAILED"]
            item["status"] = ExpenseStatus.NEEDS_REVIEW.value
            item["needsReview"] = True
            status = ExpenseStatus.NEEDS_REVIEW.value
            needs_review = True
            item["autopilotReason"] = "Could not verify Autopilot settings; held for review."
            item["autopilotDecision"] = {
                "approved": False,
                "rule": "SETTINGS_READ_FAILED",
                "failingCodes": ap_failing_codes,
                "reason": item["autopilotReason"],
            }

    exp_hash = hashlib.sha256(str(receipt_id).encode("utf-8")).hexdigest()[:12]
    safe_log(
        logger,
        "INFO",
        "autopilot_decision",
        extra={
            "expenseIdHash": exp_hash,
            "decision": ap_metric_name,
            "failingCodes": ap_failing_codes,
        },
    )
    # Emit CloudWatch Embedded Metric Format (EMF) line for AutopilotApproved / AutopilotHeldBack / AutopilotError
    sys.stdout.write(
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": "ReceiptAgent/Autopilot",
                            "Dimensions": [["Decision"]],
                            "Metrics": [{"Name": ap_metric_name, "Unit": "Count"}],
                        }
                    ],
                },
                "Decision": ap_metric_name,
                ap_metric_name: 1,
            }
        ) + "\n"
    )

    created = put_expense_if_not_exists(table_name, item)
    if created and audit_tbl_name and autopilot_audits:
        try:
            audit_tbl = boto3.resource("dynamodb").Table(audit_tbl_name)
            for rec in autopilot_audits:
                try:
                    audit_tbl.put_item(
                        Item=sanitize_for_dynamodb(rec),
                        ConditionExpression="attribute_not_exists(auditId)",
                    )
                except ClientError:
                    pass
        except Exception:
            pass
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
