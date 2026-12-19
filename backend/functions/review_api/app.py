"""Lambda handler for Review & Edit API: GET/PATCH /expenses/{expenseId}, POST /confirm, POST /recategorize."""

from __future__ import annotations

import os
from datetime import timedelta
from decimal import Decimal
from typing import Any

import boto3
from botocore.config import Config

from analytics import is_credit_document, ist_today, parse_iso_date, to_decimal
from config import (
    MAX_BULK_EXPENSE_IDS,
    MAX_EDIT_HISTORY_ENTRIES,
    MAX_TAGS_PER_EXPENSE,
    PRESIGN_EXPIRY_SECONDS,
    CategorySource,
    ExpenseStatus,
    get_categories_table_name,
    get_confidence_threshold,
    get_corrections_table_name,
    get_expenses_table_name,
    get_max_receipt_age_days,
    get_receipts_bucket,
    get_receipts_table_name,
    get_refund_expected_days,
)
from db import (
    ConflictError,
    batch_recategorize_expenses,
    confirm_expense_optimistic,
    ensure_user_categories,
    get_expense_by_id,
    get_receipt_by_id,
    query_dup_hash_matches,
    query_expenses_by_vendor_key,
    serialize_dynamodb_item,
    transact_update_expenses,
    update_expense_optimistic,
    upsert_correction_rule,
)
from models import ValidationError
from editable_fields import (
    clean_optional_str,
    parse_invoice_date,
    parse_optional_money,
    parse_optional_tax_money,
)
from refunds import (
    refund_tolerance_for,
    validate_document_type,
    validate_payment_method,
    validate_refund_status,
)
from organise import (
    normalize_tag,
    validate_client_project,
    validate_expense_type,
    validate_notes,
    validate_reimbursable,
    validate_tags,
)
from parsing import decimals_to_str, parse_amount, parse_date
from price_sync import sync_prices_for_expense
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
from validation import compute_dup_hash, validate_expense
from vendor_key import normalize_vendor_key

logger = get_logger(__name__)

_EDITABLE_SCALAR_FIELDS = (
    "vendorName",
    "invoiceDate",
    "invoiceNumber",
    "currency",
    "subtotal",
    "tax",
    "total",
    "taxableValue",
    "cgst",
    "sgst",
    "igst",
    "cess",
    "gstin",
    "tags",
    "notes",
    "expenseType",
    "clientProject",
    "reimbursable",
    "documentType",
    "paymentMethod",
    "refundStatus",
    "refundExpectedBy",
    "refundedAmount",
)
_ORGANISE_FIELDS = frozenset(
    {
        "tags",
        "notes",
        "expenseType",
        "clientProject",
        "reimbursable",
        "paymentMethod",
        "refundStatus",
        "refundExpectedBy",
        "refundedAmount",
    }
)
_TAX_BREAKUP_FIELDS = frozenset({"taxableValue", "cgst", "sgst", "igst", "cess"})
_MONEY_FIELDS = frozenset({"subtotal", "tax", "total"}) | _TAX_BREAKUP_FIELDS
_CATEGORY_ISSUE_CODES = frozenset(
    {
        "CATEGORISATION_FAILED",
        "CATEGORY_UNCERTAIN",
        "CATEGORY_LIMIT_REACHED",
        "LOW_CATEGORY_CONFIDENCE",
    }
)


def _get_s3_client() -> Any:
    return boto3.client("s3", config=Config(signature_version="s3v4"))


_clean_optional_str = clean_optional_str
_parse_optional_money = parse_optional_money
_parse_optional_tax_money = parse_optional_tax_money


def _parse_line_items(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        raise ValidationError("INVALID_LINE_ITEMS", "lineItems must be a list.")
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValidationError("INVALID_LINE_ITEMS", f"lineItems[{idx}] must be an object.")
        desc = _clean_optional_str(item.get("description"), f"lineItems[{idx}].description", 500)
        qty = _parse_optional_money(item.get("quantity"), f"lineItems[{idx}].quantity")
        unit_price = _parse_optional_money(item.get("unitPrice"), f"lineItems[{idx}].unitPrice")
        price = _parse_optional_money(item.get("price"), f"lineItems[{idx}].price")
        if any(v is not None for v in (desc, qty, unit_price, price)):
            normalized.append(
                {
                    "description": desc,
                    "quantity": qty,
                    "unitPrice": unit_price,
                    "price": price,
                }
            )
    return normalized


def _format_history_val(val: Any) -> Any:
    return decimals_to_str(val)


def _handle_get_expense(user_id: str, expense_id: str, request_id: str | None) -> dict[str, Any]:
    expense = get_expense_by_id(get_expenses_table_name(), user_id, expense_id)
    if not expense:
        return error_response(404, "NOT_FOUND", "Expense not found.")

    receipt = None
    receipt_id = expense.get("receiptId") or expense_id
    try:
        receipt = get_receipt_by_id(get_receipts_table_name(), user_id, receipt_id)
    except Exception:
        receipt = None

    original_url: str | None = None
    s3_key = expense.get("s3Key") or (receipt.get("s3Key") if receipt else None)
    if isinstance(s3_key, str) and s3_key:
        original_url = _get_s3_client().generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": get_receipts_bucket(), "Key": s3_key},
            ExpiresIn=PRESIGN_EXPIRY_SECONDS,
        )

    logger.info(
        "Retrieved expense detail",
        extra={"requestId": request_id, "userId": user_id, "expenseId": expense_id},
    )
    return json_response(
        200,
        {
            "expense": expense,
            "receipt": receipt,
            "originalUrl": original_url,
        },
    )


def _handle_patch_expense(
    user_id: str,
    expense_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        payload = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    expected_version = payload.get("version")
    if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
        return error_response(400, "INVALID_VERSION", "version must be a positive integer.")

    expenses_table = get_expenses_table_name()
    current_raw = get_expense_by_id(expenses_table, user_id, expense_id, raw=True)
    if not current_raw:
        return error_response(404, "NOT_FOUND", "Expense not found.")

    current_serialized = serialize_dynamodb_item(current_raw)
    now = utc_now_iso()

    try:
        edited_fields: dict[str, Any] = {}
        changed_fields: set[str] = set()

        for field in _EDITABLE_SCALAR_FIELDS:
            if field not in payload:
                continue
            raw_val = payload[field]
            if field in _TAX_BREAKUP_FIELDS:
                new_val = _parse_optional_tax_money(raw_val, field)
            elif field in _MONEY_FIELDS:
                new_val = _parse_optional_money(raw_val, field)
            elif field == "tags":
                new_val = validate_tags(raw_val)
            elif field == "notes":
                new_val = validate_notes(raw_val)
            elif field == "expenseType":
                new_val = validate_expense_type(raw_val)
            elif field == "clientProject":
                new_val = validate_client_project(raw_val)
            elif field == "reimbursable":
                new_val = validate_reimbursable(raw_val)
            elif field == "invoiceDate":
                new_val = parse_invoice_date(raw_val, "invoiceDate", allow_relative=False)
            elif field == "currency":
                cleaned_cur = _clean_optional_str(raw_val, "currency", 10)
                new_val = cleaned_cur.upper() if cleaned_cur else None
            elif field == "gstin":
                cleaned_gstin = _clean_optional_str(raw_val, "gstin", 20)
                new_val = cleaned_gstin.upper() if cleaned_gstin else None
            elif field == "documentType":
                new_val = validate_document_type(raw_val)
            elif field == "paymentMethod":
                new_val = validate_payment_method(raw_val)
            elif field == "refundStatus":
                new_val = validate_refund_status(raw_val)
            elif field == "refundExpectedBy":
                new_val = parse_invoice_date(raw_val, "refundExpectedBy", allow_relative=False)
            elif field == "refundedAmount":
                amt = _parse_optional_tax_money(raw_val, "refundedAmount")
                new_val = amt if amt is not None else Decimal("0")
            else:
                new_val = _clean_optional_str(raw_val, field)

            edited_fields[field] = new_val

        if "lineItems" in payload:
            edited_fields["lineItems"] = _parse_line_items(payload["lineItems"])

        category_changed = False
        if "category" in payload:
            raw_cat = _clean_optional_str(payload["category"], "category", 60)
            if raw_cat is None:
                raise ValidationError("INVALID_CATEGORY", "category cannot be null when provided.")
            allowed_cats = {
                c["categoryName"]
                for c in ensure_user_categories(get_categories_table_name(), user_id, now)
            }
            if raw_cat not in allowed_cats:
                raise ValidationError(
                    "INVALID_CATEGORY",
                    f"Category '{raw_cat}' is not in your allowed categories.",
                )
            edited_fields["category"] = raw_cat
            if raw_cat != current_serialized.get("category"):
                category_changed = True
    except ValidationError as exc:
        return error_response(400, exc.code, exc.message)

    merged_state = {**current_raw, **edited_fields}
    field_source = dict(current_raw.get("fieldSource") or {})
    field_confidence = dict(current_raw.get("fieldConfidence") or {})
    edit_history = list(current_raw.get("editHistory") or [])

    for field, new_val in edited_fields.items():
        if field == "tags":
            old_val = list(current_serialized.get("tags") or [])
        elif field == "reimbursable":
            old_val = bool(current_serialized.get("reimbursable", False))
        else:
            old_val = current_serialized.get(field)
        new_cmp = _format_history_val(new_val)
        if old_val != new_cmp:
            changed_fields.add(field)
            if field != "category" and field not in _ORGANISE_FIELDS:
                field_source[field] = "human"
            if field in (
                "vendorName",
                "invoiceDate",
                "total",
                "subtotal",
                "tax",
                "invoiceNumber",
                "taxableValue",
                "cgst",
                "sgst",
                "igst",
                "cess",
            ):
                field_confidence[field] = Decimal("100")
            if field == "notes":
                # Never duplicate raw notes text inside editHistory.
                edit_history.append(
                    {
                        "field": "notes",
                        "old": "notes changed",
                        "new": "notes changed",
                        "timestamp": now,
                    }
                )
            else:
                edit_history.append(
                    {
                        "field": field,
                        "old": old_val,
                        "new": new_cmp,
                        "timestamp": now,
                    }
                )

    edit_history = edit_history[-MAX_EDIT_HISTORY_ENTRIES:]

    prior_issues = [
        issue
        for issue in (current_raw.get("issues") or [])
        if (
            issue.get("code") == "SOURCES_DISAGREE"
            and issue.get("field") not in changed_fields
        )
        or (
            issue.get("code") in _CATEGORY_ISSUE_CODES
            and "category" not in edited_fields
        )
    ]

    dup_hash = compute_dup_hash(
        merged_state.get("vendorName"),
        merged_state.get("invoiceDate"),
        merged_state.get("total"),
        document_type=merged_state.get("documentType") or "INVOICE",
    )
    existing_dup_ids: list[str] = []
    if dup_hash:
        existing_dup_ids = query_dup_hash_matches(expenses_table, user_id, dup_hash)

    merged_state["fieldConfidence"] = field_confidence
    validation = validate_expense(
        merged_state,
        existing_dup_ids=existing_dup_ids,
        current_expense_id=expense_id,
        threshold=get_confidence_threshold(),
        max_age_days=get_max_receipt_age_days(),
        prior_issues=prior_issues,
    )

    only_organise_changed = bool(changed_fields) and changed_fields.issubset(_ORGANISE_FIELDS)
    was_confirmed = current_raw.get("status") == ExpenseStatus.CONFIRMED.value
    if only_organise_changed and was_confirmed:
        # Preserve CONFIRMED status and existing validation issues when only organise fields changed.
        final_issues = list(current_raw.get("issues") or [])
        final_needs_review = bool(current_raw.get("needsReview", False))
        new_status = ExpenseStatus.CONFIRMED.value
        final_dup_hash = validation["dupHash"]
    else:
        final_issues = validation["issues"]
        final_needs_review = validation["needsReview"]
        new_status = (
            ExpenseStatus.NEEDS_REVIEW.value
            if final_needs_review
            else ExpenseStatus.VALIDATED.value
        )
        final_dup_hash = validation["dupHash"]

    overall_conf = min(
        float(field_confidence.get("vendorName", 0)) if merged_state.get("vendorName") else 0.0,
        float(field_confidence.get("invoiceDate", 0)) if merged_state.get("invoiceDate") else 0.0,
        float(field_confidence.get("total", 0)) if merged_state.get("total") is not None else 0.0,
    )

    vendor_key = normalize_vendor_key(merged_state.get("vendorName")) or current_raw.get("vendorKey")

    updates: dict[str, Any] = {
        **edited_fields,
        "fieldSource": field_source,
        "fieldConfidence": field_confidence,
        "overallConfidence": Decimal(str(round(overall_conf, 2))),
        "issues": final_issues,
        "needsReview": final_needs_review,
        "status": new_status,
        "editHistory": edit_history,
        "updatedAt": now,
    }
    if "taxableValue" in changed_fields:
        updates["taxableValueDerived"] = False
    if "paymentMethod" in changed_fields:
        updates["paymentMethodSource"] = "USER"
    if vendor_key:
        updates["vendorKey"] = vendor_key
    if final_dup_hash:
        updates["dupHash"] = final_dup_hash

    if "category" in edited_fields and (category_changed or current_raw.get("categorySource") != CategorySource.USER.value):
        updates["categorySource"] = CategorySource.USER.value
        updates["categoryConfidence"] = Decimal("1.0")
        updates["categoryRationale"] = "Set by user"

    try:
        updated_expense = update_expense_optimistic(
            expenses_table,
            user_id,
            expense_id,
            expected_version=expected_version,
            updates=updates,
        )
    except ConflictError as exc:
        logger.info(
            "Optimistic lock conflict updating expense",
            extra={"requestId": request_id, "userId": user_id, "expenseId": expense_id},
        )
        return error_response(409, "CONFLICT", str(exc))

    # Upsert learned vendor rule when user changes the category
    if category_changed and vendor_key and "category" in edited_fields:
        upsert_correction_rule(
            table_name=get_corrections_table_name(),
            user_id=user_id,
            vendor_key=vendor_key,
            category=edited_fields["category"],
            now=now,
            vendor_name=merged_state.get("vendorName"),
        )

    # Sync unit price memory when line items, vendor, date, status, or documentType change.
    price_trigger_fields = {"lineItems", "vendorName", "invoiceDate", "documentType", "total", "subtotal", "tax"}
    if (
        os.environ.get("PRICE_ITEMS_TABLE", "").strip()
        and os.environ.get("PRICE_OBSERVATIONS_TABLE", "").strip()
        and (
            updated_expense.get("status") != current_raw.get("status")
            or bool(changed_fields & price_trigger_fields)
        )
    ):
        try:
            sync_prices_for_expense(user_id, expense_id, expense=updated_expense, llm_enabled=False)
        except Exception as exc:
            logger.warning(
                "Non-fatal price sync error after PATCH",
                extra={"requestId": request_id, "userId": user_id, "expenseId": expense_id, "errorType": type(exc).__name__},
            )

    logger.info(
        "Updated expense",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "expenseId": expense_id,
            "status": new_status,
            "category": updated_expense.get("category"),
            "categorySource": updated_expense.get("categorySource"),
            "issueCodes": [i["code"] for i in final_issues],
        },
    )
    return json_response(200, {"expense": updated_expense})


def _handle_confirm_expense(
    user_id: str,
    expense_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if event.get("body"):
        try:
            payload = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))

    force = bool(payload.get("force", False))
    expenses_table = get_expenses_table_name()
    current = get_expense_by_id(expenses_table, user_id, expense_id)
    if not current:
        return error_response(404, "NOT_FOUND", "Expense not found.")

    error_issues = [
        issue for issue in (current.get("issues") or [])
        if issue.get("severity") == "ERROR"
    ]
    if error_issues and not force:
        return error_response(
            400,
            "ERROR_ISSUES_REMAIN",
            "Cannot confirm expense while ERROR issues remain unless force=true.",
        )

    expected_version = payload.get("version")
    if expected_version is None:
        expected_version = int(current.get("version") or 1)
    elif isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
        return error_response(400, "INVALID_VERSION", "version must be a positive integer.")

    confirmed_at = utc_now_iso()
    try:
        confirmed = confirm_expense_optimistic(
            expenses_table,
            user_id,
            expense_id,
            expected_version=expected_version,
            confirmed_at=confirmed_at,
        )
    except ConflictError as exc:
        return error_response(409, "CONFLICT", str(exc))

    if os.environ.get("PRICE_ITEMS_TABLE", "").strip() and os.environ.get("PRICE_OBSERVATIONS_TABLE", "").strip():
        try:
            sync_prices_for_expense(user_id, expense_id, expense=confirmed, llm_enabled=False)
        except Exception as exc:
            logger.warning(
                "Non-fatal price sync error after confirm",
                extra={"requestId": request_id, "userId": user_id, "expenseId": expense_id, "errorType": type(exc).__name__},
            )

    logger.info(
        "Confirmed expense",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "expenseId": expense_id,
            "force": force,
        },
    )
    return json_response(200, {"expense": confirmed})


def _handle_recategorize(
    user_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        payload = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    raw_vendor_key = payload.get("vendorKey")
    raw_category = payload.get("category")
    dry_run = bool(payload.get("dryRun", True))

    if not isinstance(raw_vendor_key, str) or not raw_vendor_key.strip():
        return error_response(400, "INVALID_VENDOR_KEY", "vendorKey is required.")
    vendor_key = normalize_vendor_key(raw_vendor_key) or raw_vendor_key.strip().lower()

    if not isinstance(raw_category, str) or not raw_category.strip():
        return error_response(400, "INVALID_CATEGORY", "category is required.")
    category = raw_category.strip()

    now = utc_now_iso()
    allowed_cats = {
        c["categoryName"]
        for c in ensure_user_categories(get_categories_table_name(), user_id, now)
    }
    if category not in allowed_cats:
        return error_response(400, "INVALID_CATEGORY", f"Category '{category}' is not allowed.")

    expenses_table = get_expenses_table_name()
    matching_items = query_expenses_by_vendor_key(expenses_table, user_id, vendor_key)

    # Never overwrite USER-set categories.
    eligible = [
        item
        for item in matching_items
        if item.get("categorySource") != CategorySource.USER.value
        and item.get("category") != category
    ]

    if dry_run:
        examples = [
            {
                "expenseId": item.get("expenseId"),
                "vendorName": item.get("vendorName"),
                "invoiceDate": item.get("invoiceDate"),
                "total": serialize_dynamodb_item(item.get("total"), parent_key="total"),
                "currentCategory": item.get("category"),
                "categorySource": item.get("categorySource"),
            }
            for item in eligible[:5]
        ]
        return json_response(
            200,
            {
                "dryRun": True,
                "vendorKey": vendor_key,
                "category": category,
                "count": len(eligible),
                "examples": examples,
            },
        )

    updated_count = batch_recategorize_expenses(expenses_table, eligible, category, now)
    logger.info(
        "Bulk recategorised vendor expenses",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "vendorKey": vendor_key,
            "category": category,
            "updatedCount": updated_count,
        },
    )
    return json_response(
        200,
        {
            "dryRun": False,
            "vendorKey": vendor_key,
            "category": category,
            "updatedCount": updated_count,
        },
    )


def _handle_bulk_organise(
    user_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    """
    POST /expenses/bulk
    Idempotently apply addTags, removeTags, expenseType, and/or reimbursable across
    up to 50 expense IDs using per-item optimistic locking with one retry.
    """
    try:
        payload = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    raw_ids = payload.get("ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        return error_response(400, "INVALID_IDS", "ids must be a non-empty list.")
    if len(raw_ids) > MAX_BULK_EXPENSE_IDS:
        return error_response(
            400,
            "INVALID_IDS",
            f"At most {MAX_BULK_EXPENSE_IDS} expense ids can be updated per bulk request.",
        )

    ids: list[str] = []
    seen_ids: set[str] = set()
    for raw_id in raw_ids:
        if not isinstance(raw_id, str) or not raw_id.strip():
            return error_response(400, "INVALID_IDS", "Each id must be a non-empty string.")
        eid = raw_id.strip()
        if eid not in seen_ids:
            seen_ids.add(eid)
            ids.append(eid)

    has_op = any(
        k in payload for k in ("addTags", "removeTags", "expenseType", "reimbursable")
    )
    if not has_op:
        return error_response(
            400,
            "INVALID_BULK_REQUEST",
            "Provide at least one of addTags, removeTags, expenseType, or reimbursable.",
        )

    try:
        add_tags: list[str] = []
        if "addTags" in payload and payload["addTags"] is not None:
            if not isinstance(payload["addTags"], list):
                raise ValidationError("INVALID_TAGS", "addTags must be a list.")
            seen_add: set[str] = set()
            for t in payload["addTags"]:
                nt = normalize_tag(t)
                if nt not in seen_add:
                    seen_add.add(nt)
                    add_tags.append(nt)
                if len(add_tags) > MAX_TAGS_PER_EXPENSE:
                    raise ValidationError(
                        "INVALID_TAGS",
                        f"At most {MAX_TAGS_PER_EXPENSE} tags can be added at once.",
                    )

        remove_tags_set: set[str] = set()
        if "removeTags" in payload and payload["removeTags"] is not None:
            if not isinstance(payload["removeTags"], list):
                raise ValidationError("INVALID_TAGS", "removeTags must be a list.")
            for t in payload["removeTags"]:
                remove_tags_set.add(normalize_tag(t))

        set_type_flag = "expenseType" in payload
        new_expense_type = (
            validate_expense_type(payload["expenseType"]) if set_type_flag else None
        )

        set_reimb_flag = "reimbursable" in payload
        new_reimbursable = (
            validate_reimbursable(payload["reimbursable"]) if set_reimb_flag else False
        )
    except ValidationError as exc:
        return error_response(400, exc.code, exc.message)

    expenses_table = get_expenses_table_name()
    now = utc_now_iso()
    results: list[dict[str, Any]] = []
    summary = {"ok": 0, "not_found": 0, "conflict": 0, "invalid": 0}

    for eid in ids:
        outcome: dict[str, Any] | None = None
        for attempt in range(2):
            current = get_expense_by_id(expenses_table, user_id, eid, raw=True)
            if not current:
                outcome = {"id": eid, "status": "not_found"}
                break

            cur_tags = list(current.get("tags") or [])
            next_tags = [t for t in cur_tags if t not in remove_tags_set]
            for tag in add_tags:
                if tag not in next_tags:
                    next_tags.append(tag)

            if len(next_tags) > MAX_TAGS_PER_EXPENSE:
                outcome = {
                    "id": eid,
                    "status": "invalid",
                    "message": f"Exceeds maximum of {MAX_TAGS_PER_EXPENSE} tags per expense.",
                }
                break

            updates: dict[str, Any] = {}
            history = list(current.get("editHistory") or [])

            if (add_tags or remove_tags_set) and next_tags != cur_tags:
                updates["tags"] = next_tags
                history.append(
                    {"field": "tags", "old": cur_tags, "new": next_tags, "timestamp": now}
                )

            if set_type_flag and current.get("expenseType") != new_expense_type:
                updates["expenseType"] = new_expense_type
                history.append(
                    {
                        "field": "expenseType",
                        "old": current.get("expenseType"),
                        "new": new_expense_type,
                        "timestamp": now,
                    }
                )

            cur_reimb = bool(current.get("reimbursable", False))
            if set_reimb_flag and cur_reimb != new_reimbursable:
                updates["reimbursable"] = new_reimbursable
                history.append(
                    {
                        "field": "reimbursable",
                        "old": cur_reimb,
                        "new": new_reimbursable,
                        "timestamp": now,
                    }
                )

            if not updates:
                outcome = {"id": eid, "status": "ok"}
                break

            updates["editHistory"] = history[-MAX_EDIT_HISTORY_ENTRIES:]
            updates["updatedAt"] = now

            try:
                update_expense_optimistic(
                    expenses_table,
                    user_id,
                    eid,
                    expected_version=int(current.get("version") or 1),
                    updates=updates,
                )
                outcome = {"id": eid, "status": "ok"}
                break
            except ConflictError:
                if attempt == 0:
                    continue
                outcome = {
                    "id": eid,
                    "status": "conflict",
                    "message": "Expense was modified concurrently; please retry.",
                }

        assert outcome is not None
        results.append(outcome)
        summary[outcome["status"]] += 1

    logger.info(
        "Completed bulk expense organise update",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "idCount": len(ids),
            "summary": summary,
        },
    )
    return json_response(200, {"results": results, "summary": summary})


def _handle_post_refund(
    user_id: str,
    expense_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if event.get("body"):
        try:
            payload = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))

    expenses_table = get_expenses_table_name()
    current_raw = get_expense_by_id(expenses_table, user_id, expense_id, raw=True)
    if not current_raw:
        return error_response(404, "NOT_FOUND", "Expense not found.")

    current = serialize_dynamodb_item(current_raw)
    try:
        next_status = validate_refund_status(payload.get("status") or "PENDING")
        raw_exp_by = payload.get("expectedBy")
        if raw_exp_by is None or str(raw_exp_by).strip() == "":
            expected_by = (ist_today() + timedelta(days=get_refund_expected_days())).isoformat()
        else:
            expected_by = parse_iso_date(str(raw_exp_by)).isoformat()

        total_dec = to_decimal(current_raw.get("total"))
        raw_ref_amt = payload.get("refundAmount")
        if raw_ref_amt is not None and raw_ref_amt != "":
            pending_amt = _parse_optional_tax_money(raw_ref_amt, "refundAmount")
            if pending_amt is None or pending_amt <= Decimal("0"):
                raise ValidationError("INVALID_AMOUNT", "refundAmount must be greater than zero.")
            if total_dec is not None and pending_amt > total_dec:
                raise ValidationError("INVALID_AMOUNT", "refundAmount cannot exceed expense total.")
        else:
            pending_amt = total_dec if total_dec is not None and total_dec > Decimal("0") else None
    except ValueError as exc:
        return error_response(400, "INVALID_DATE", str(exc))
    except ValidationError as exc:
        return error_response(400, exc.code, exc.message)

    now = utc_now_iso()
    expected_version = int(current_raw.get("version") or 1)
    if isinstance(payload.get("version"), int) and not isinstance(payload.get("version"), bool):
        expected_version = payload["version"]

    edit_history = list(current_raw.get("editHistory") or [])
    old_status = str(current.get("refundStatus") or "NONE")
    edit_history.append(
        {"field": "refundStatus", "old": old_status, "new": next_status, "timestamp": now}
    )
    if expected_by != current.get("refundExpectedBy"):
        edit_history.append(
            {
                "field": "refundExpectedBy",
                "old": current.get("refundExpectedBy"),
                "new": expected_by,
                "timestamp": now,
            }
        )
    edit_history = edit_history[-MAX_EDIT_HISTORY_ENTRIES:]

    updates: dict[str, Any] = {
        "refundStatus": next_status,
        "refundExpectedBy": expected_by,
        "refundedAmount": to_decimal(current_raw.get("refundedAmount")) or Decimal("0"),
        "editHistory": edit_history,
        "updatedAt": now,
    }
    if pending_amt is not None:
        updates["pendingRefundAmount"] = pending_amt

    try:
        updated = update_expense_optimistic(
            expenses_table,
            user_id,
            expense_id,
            expected_version=expected_version,
            updates=updates,
        )
    except ConflictError as exc:
        return error_response(409, "CONFLICT", str(exc))

    logger.info(
        "Updated refund tracking state",
        extra={"requestId": request_id, "userId": user_id, "expenseId": expense_id, "refundStatus": next_status},
    )
    return json_response(200, {"expense": updated})


def _handle_link_credit_note(
    user_id: str,
    credit_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        payload = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    original_id = str(payload.get("originalId") or "").strip()
    if not original_id:
        return error_response(400, "INVALID_REQUEST", "originalId is required.")
    if original_id == credit_id:
        return error_response(400, "INVALID_LINK", "Cannot link a document to itself.")

    expenses_table = get_expenses_table_name()
    credit_raw = get_expense_by_id(expenses_table, user_id, credit_id, raw=True)
    orig_raw = get_expense_by_id(expenses_table, user_id, original_id, raw=True)
    if not credit_raw or not orig_raw:
        return error_response(404, "NOT_FOUND", "Expense not found.")

    if not is_credit_document(credit_raw):
        return error_response(400, "INVALID_DOCUMENT_TYPE", "Only a CREDIT_NOTE or RETURN can be linked.")
    if is_credit_document(orig_raw):
        return error_response(400, "INVALID_DOCUMENT_TYPE", "Target originalId must be an INVOICE.")
    if credit_raw.get("linkedExpenseId"):
        return error_response(
            409,
            "ALREADY_LINKED",
            "Credit note is already linked to an original invoice. Unlink it first.",
        )

    credit_amt = abs(to_decimal(credit_raw.get("total")) or Decimal("0"))
    orig_total = to_decimal(orig_raw.get("total")) or Decimal("0")
    if credit_amt <= Decimal("0") or orig_total <= Decimal("0"):
        return error_response(400, "INVALID_AMOUNT", "Both documents must have valid positive amounts.")

    orig_refunded = to_decimal(orig_raw.get("refundedAmount")) or Decimal("0")
    new_orig_refunded = orig_refunded + credit_amt
    if new_orig_refunded > orig_total:
        return error_response(
            409,
            "OVER_REFUND",
            f"Linking {credit_amt} would raise refunded total ({new_orig_refunded}) above original invoice total ({orig_total}).",
        )

    tol = refund_tolerance_for(orig_total)
    orig_new_status = "REFUNDED" if abs(orig_total - new_orig_refunded) <= tol or new_orig_refunded >= orig_total else "PARTIAL"
    now = utc_now_iso()

    credit_history = list(credit_raw.get("editHistory") or [])
    credit_history.append(
        {"field": "linkedExpenseId", "old": None, "new": original_id, "timestamp": now}
    )
    orig_history = list(orig_raw.get("editHistory") or [])
    orig_history.append(
        {
            "field": "refundStatus",
            "old": str(orig_raw.get("refundStatus") or "NONE"),
            "new": orig_new_status,
            "timestamp": now,
        }
    )
    orig_history.append(
        {
            "field": "refundedAmount",
            "old": str(orig_refunded),
            "new": str(new_orig_refunded),
            "timestamp": now,
        }
    )

    credit_updates: dict[str, Any] = {
        "linkedExpenseId": original_id,
        "refundStatus": "REFUNDED",
        "editHistory": credit_history[-MAX_EDIT_HISTORY_ENTRIES:],
        "updatedAt": now,
    }
    if not credit_raw.get("category") and orig_raw.get("category"):
        credit_updates["category"] = orig_raw["category"]
        credit_updates["categorySource"] = orig_raw.get("categorySource") or CategorySource.RULE.value

    orig_updates: dict[str, Any] = {
        "refundedAmount": new_orig_refunded,
        "refundStatus": orig_new_status,
        "editHistory": orig_history[-MAX_EDIT_HISTORY_ENTRIES:],
        "updatedAt": now,
    }

    try:
        transact_update_expenses(
            expenses_table,
            user_id,
            first_expense_id=credit_id,
            first_expected_version=int(credit_raw["version"]) if credit_raw.get("version") is not None else None,
            first_updates=credit_updates,
            second_expense_id=original_id,
            second_expected_version=int(orig_raw["version"]) if orig_raw.get("version") is not None else None,
            second_updates=orig_updates,
        )
    except ConflictError as exc:
        return error_response(409, "CONFLICT", str(exc))

    updated_credit = get_expense_by_id(expenses_table, user_id, credit_id)
    updated_orig = get_expense_by_id(expenses_table, user_id, original_id)
    logger.info(
        "Linked credit note to original invoice",
        extra={"requestId": request_id, "userId": user_id, "creditId": credit_id, "originalId": original_id, "origRefundStatus": orig_new_status},
    )
    return json_response(200, {"expense": updated_credit, "original": updated_orig})


def _handle_unlink_credit_note(
    user_id: str,
    credit_id: str,
    request_id: str | None,
) -> dict[str, Any]:
    expenses_table = get_expenses_table_name()
    credit_raw = get_expense_by_id(expenses_table, user_id, credit_id, raw=True)
    if not credit_raw:
        return error_response(404, "NOT_FOUND", "Credit note not found.")

    original_id = str(credit_raw.get("linkedExpenseId") or "").strip()
    if not original_id:
        return error_response(400, "NOT_LINKED", "Credit note is not linked to any invoice.")

    orig_raw = get_expense_by_id(expenses_table, user_id, original_id, raw=True)
    if not orig_raw:
        return error_response(404, "NOT_FOUND", "Linked original invoice not found.")

    credit_amt = abs(to_decimal(credit_raw.get("total")) or Decimal("0"))
    orig_refunded = to_decimal(orig_raw.get("refundedAmount")) or Decimal("0")
    new_orig_refunded = max(Decimal("0"), orig_refunded - credit_amt)

    if new_orig_refunded > Decimal("0"):
        orig_new_status = "PARTIAL"
    elif orig_raw.get("refundExpectedBy"):
        orig_new_status = "PENDING"
    else:
        orig_new_status = "NONE"

    now = utc_now_iso()
    credit_history = list(credit_raw.get("editHistory") or [])
    credit_history.append(
        {"field": "linkedExpenseId", "old": original_id, "new": None, "timestamp": now}
    )
    orig_history = list(orig_raw.get("editHistory") or [])
    orig_history.append(
        {
            "field": "refundStatus",
            "old": str(orig_raw.get("refundStatus") or "NONE"),
            "new": orig_new_status,
            "timestamp": now,
        }
    )

    try:
        transact_update_expenses(
            expenses_table,
            user_id,
            first_expense_id=credit_id,
            first_expected_version=int(credit_raw["version"]) if credit_raw.get("version") is not None else None,
            first_updates={
                "linkedExpenseId": None,
                "refundStatus": "NONE",
                "editHistory": credit_history[-MAX_EDIT_HISTORY_ENTRIES:],
                "updatedAt": now,
            },
            second_expense_id=original_id,
            second_expected_version=int(orig_raw["version"]) if orig_raw.get("version") is not None else None,
            second_updates={
                "refundedAmount": new_orig_refunded,
                "refundStatus": orig_new_status,
                "editHistory": orig_history[-MAX_EDIT_HISTORY_ENTRIES:],
                "updatedAt": now,
            },
        )
    except ConflictError as exc:
        return error_response(409, "CONFLICT", str(exc))

    updated_credit = get_expense_by_id(expenses_table, user_id, credit_id)
    updated_orig = get_expense_by_id(expenses_table, user_id, original_id)
    logger.info(
        "Unlinked credit note from original invoice",
        extra={"requestId": request_id, "userId": user_id, "creditId": credit_id, "originalId": original_id},
    )
    return json_response(200, {"expense": updated_credit, "original": updated_orig})


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Route expense review, edit, confirm, refund, link/unlink, and bulk recategorize endpoints."""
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

    if method == "POST" and raw_path.endswith("/expenses/recategorize"):
        return _handle_recategorize(user_id, event, request_id)
    if method == "POST" and raw_path.endswith("/expenses/bulk"):
        return _handle_bulk_organise(user_id, event, request_id)

    expense_id = (event.get("pathParameters") or {}).get("expenseId", "").strip()
    if not expense_id:
        return error_response(400, "INVALID_REQUEST", "expenseId path parameter is required.")

    if method == "GET":
        return _handle_get_expense(user_id, expense_id, request_id)
    if method == "PATCH":
        return _handle_patch_expense(user_id, expense_id, event, request_id)
    if method == "POST" and raw_path.endswith("/confirm"):
        return _handle_confirm_expense(user_id, expense_id, event, request_id)
    if method == "POST" and raw_path.endswith("/refund"):
        return _handle_post_refund(user_id, expense_id, event, request_id)
    if method == "POST" and raw_path.endswith("/link"):
        return _handle_link_credit_note(user_id, expense_id, event, request_id)
    if method == "POST" and raw_path.endswith("/unlink"):
        return _handle_unlink_credit_note(user_id, expense_id, request_id)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported method or route.")
