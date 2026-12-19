"""Lambda handler for /drafts endpoints (GET /drafts, PATCH /drafts/{id}, DELETE /drafts/{id}, POST /drafts/{id}/confirm)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from urllib.parse import unquote

from analytics import fmt_money, ist_today, to_decimal
from config import (
    CategorySource,
    DEFAULT_CATEGORIES,
    ExpenseStatus,
    get_categories_table_name,
    get_corrections_table_name,
    get_expense_drafts_table_name,
    get_expenses_table_name,
    get_vendor_fuzzy_cutoff,
)
from db import (
    ConflictError,
    delete_expense_draft,
    ensure_user_categories,
    get_expense_by_id,
    get_expense_draft,
    increment_rule_usage,
    query_dup_hash_matches,
    query_user_drafts,
    query_user_rules,
    transact_confirm_draft_to_expense,
    update_expense_draft,
)
from editable_fields import ValidationError, match_allowed_category, validate_draft_fields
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
from vendor_key import fuzzy_match_vendor_rule, normalize_vendor_key

logger = get_logger(__name__)

_EDITABLE_DRAFT_KEYS: frozenset[str] = frozenset(
    {
        "vendorName",
        "total",
        "currency",
        "invoiceDate",
        "category",
        "paymentMethod",
        "tags",
        "expenseType",
        "notes",
    }
)


def _allowed_categories_for_user(user_id: str, now_iso: str) -> list[str]:
    try:
        cat_rows = ensure_user_categories(get_categories_table_name(), user_id, now_iso)
        cats = [str(c["categoryName"]) for c in cat_rows if c.get("categoryName")]
        return cats or list(DEFAULT_CATEGORIES)
    except RuntimeError:
        return list(DEFAULT_CATEGORIES)


def _handle_list_drafts(user_id: str, request_id: str | None) -> dict[str, Any]:
    drafts = query_user_drafts(get_expense_drafts_table_name(), user_id)
    logger.info(
        "Listed expense drafts",
        extra={"requestId": request_id, "userId": user_id, "count": len(drafts)},
    )
    return json_response(200, {"drafts": drafts, "count": len(drafts)})


def _handle_patch_draft(
    user_id: str,
    draft_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        payload = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    patch_raw = {k: v for k, v in payload.items() if k in _EDITABLE_DRAFT_KEYS}
    if not patch_raw:
        return error_response(400, "INVALID_INPUT", "At least one editable draft field is required.")

    now_iso = utc_now_iso()
    allowed_cats = _allowed_categories_for_user(user_id, now_iso)

    try:
        validated = validate_draft_fields(
            patch_raw,
            allowed_categories=allowed_cats,
            today=ist_today(),
            partial=True,
        )
    except ValidationError as exc:
        return error_response(400, exc.code, exc.message)

    if (
        "category" in patch_raw
        and patch_raw["category"] not in (None, "")
        and validated.get("category") is None
    ):
        _, suggestion = match_allowed_category(patch_raw["category"], allowed_cats)
        hint = f" Did you mean '{suggestion}'?" if suggestion else ""
        return error_response(
            400,
            "INVALID_CATEGORY",
            f"Unknown category '{patch_raw['category']}'.{hint}",
        )

    updated = update_expense_draft(
        get_expense_drafts_table_name(),
        user_id,
        draft_id,
        validated,
        now_iso=now_iso,
    )
    if not updated:
        return error_response(404, "NOT_FOUND", "Draft not found or expired.")

    fields = updated.get("fields") or {}
    dup_hash = compute_dup_hash(
        fields.get("vendorName"),
        fields.get("invoiceDate"),
        to_decimal(fields.get("total")),
        document_type="INVOICE",
    )
    dup_ids = query_dup_hash_matches(get_expenses_table_name(), user_id, dup_hash)

    logger.info(
        "Updated expense draft",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "draftId": draft_id,
            "updatedFields": sorted(validated.keys()),
        },
    )
    return json_response(
        200,
        {
            "draft": updated,
            "possibleDuplicate": bool(dup_ids),
            "duplicateExpenseIds": dup_ids[:5],
        },
    )


def _handle_delete_draft(
    user_id: str,
    draft_id: str,
    request_id: str | None,
) -> dict[str, Any]:
    deleted = delete_expense_draft(get_expense_drafts_table_name(), user_id, draft_id)
    if not deleted:
        return error_response(404, "NOT_FOUND", "Draft not found.")
    logger.info(
        "Discarded expense draft",
        extra={"requestId": request_id, "userId": user_id, "draftId": draft_id},
    )
    return json_response(200, {"deleted": True, "draftId": draft_id})


def _handle_confirm_draft(
    user_id: str,
    draft_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    raw_body = (event.get("body") or "").strip()
    payload: dict[str, Any] = {}
    if raw_body:
        try:
            payload = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))

    ack_dup = bool(payload.get("acknowledgeDuplicate") or payload.get("allowDuplicate"))

    drafts_table = get_expense_drafts_table_name()
    expenses_table = get_expenses_table_name()
    draft = get_expense_draft(drafts_table, user_id, draft_id)

    if not draft:
        # Idempotent retry: if this draftId was already confirmed as a CHAT expense, return it.
        existing = get_expense_by_id(expenses_table, user_id, draft_id)
        if existing and existing.get("source") == "CHAT":
            return json_response(200, {"expense": existing, "alreadyConfirmed": True})
        return error_response(404, "NOT_FOUND", "Draft not found or expired.")

    now_iso = utc_now_iso()
    allowed_cats = _allowed_categories_for_user(user_id, now_iso)
    raw_fields = dict(draft.get("fields") or {})

    try:
        validated = validate_draft_fields(
            raw_fields,
            allowed_categories=allowed_cats,
            today=ist_today(),
            partial=False,
        )
    except ValidationError as exc:
        return error_response(400, exc.code, exc.message)

    vendor_name = validated["vendorName"]
    total_dec: Decimal = validated["total"]
    invoice_date = validated["invoiceDate"]
    currency = validated["currency"]
    vendor_key = normalize_vendor_key(vendor_name)

    category = validated.get("category")
    category_source: str | None = CategorySource.USER.value if category else None
    category_confidence = Decimal("1.0") if category else Decimal("0")
    category_rationale: str | None = "Set by user on expense draft." if category else None

    if not category and vendor_key:
        try:
            corrections_table = get_corrections_table_name()
            rules = query_user_rules(corrections_table, user_id)
            matched_rule = fuzzy_match_vendor_rule(
                vendor_key,
                rules,
                cutoff=get_vendor_fuzzy_cutoff(),
            )
            if matched_rule and matched_rule.get("category"):
                rule_cat, _ = match_allowed_category(matched_rule["category"], allowed_cats)
                if rule_cat:
                    category = rule_cat
                    category_source = CategorySource.RULE.value
                    category_confidence = Decimal("1.0")
                    category_rationale = f"Matched learned rule for '{matched_rule['vendorKey']}'."
                    increment_rule_usage(corrections_table, user_id, matched_rule["vendorKey"], now_iso)
        except RuntimeError:
            pass

    dup_hash = compute_dup_hash(
        vendor_name,
        invoice_date,
        total_dec,
        document_type="INVOICE",
    )
    dup_ids = query_dup_hash_matches(expenses_table, user_id, dup_hash)
    if dup_ids and not ack_dup:
        return json_response(
            409,
            {
                "error": {
                    "code": "DUPLICATE_SUSPECTED",
                    "message": (
                        f"A matching expense from {vendor_name} on {invoice_date} for "
                        f"{currency} {fmt_money(total_dec)} already exists. Confirm again to save anyway."
                    ),
                    "duplicateExpenseIds": dup_ids[:5],
                }
            },
        )

    candidate: dict[str, Any] = {
        "userId": user_id,
        "expenseId": draft_id,
        "receiptId": None,
        "vendorName": vendor_name,
        "vendorKey": vendor_key or None,
        "invoiceDate": invoice_date,
        "currency": currency,
        "subtotal": None,
        "tax": None,
        "total": total_dec,
        "gstin": None,
        "lineItems": [],
        "fieldConfidence": {"vendorName": 100, "invoiceDate": 100, "total": 100},
        "overallConfidence": Decimal("100"),
        "category": category,
        "categorySource": category_source,
        "categoryConfidence": category_confidence,
        "categoryRationale": category_rationale,
        "paymentMethod": validated.get("paymentMethod") or "UNKNOWN",
        "documentType": "INVOICE",
        "tags": validated.get("tags") or [],
        "expenseType": validated.get("expenseType"),
        "notes": validated.get("notes"),
        "reimbursable": False,
        "refundStatus": "NONE",
        "source": "CHAT",
    }

    val_result = validate_expense(
        candidate,
        threshold=0.0,
        existing_dup_ids=dup_ids,
    )

    expense_item = {
        **candidate,
        "status": ExpenseStatus.CONFIRMED.value,
        "needsReview": False,
        "issues": val_result["issues"],
        "dupHash": dup_hash,
        "version": 1,
        "editHistory": [],
        "confirmedAt": now_iso,
        "createdAt": now_iso,
        "updatedAt": now_iso,
    }

    try:
        created, saved_exp = transact_confirm_draft_to_expense(
            drafts_table=drafts_table,
            expenses_table=expenses_table,
            user_id=user_id,
            draft_id=draft_id,
            expense_item=expense_item,
        )
    except ConflictError as exc:
        return error_response(409, "CONFLICT", str(exc))

    logger.info(
        "Confirmed expense draft into ledger",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "draftId": draft_id,
            "expenseCreated": created,
            "categorySource": category_source,
        },
    )
    return json_response(200, {"expense": saved_exp, "alreadyConfirmed": not created})


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Route GET /drafts, PATCH /drafts/{id}, DELETE /drafts/{id}, POST /drafts/{id}/confirm."""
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
    path_params = event.get("pathParameters") or {}
    draft_id = unquote(str(path_params.get("id") or "")).strip()

    if method == "GET" and raw_path.rstrip("/").endswith("/drafts"):
        return _handle_list_drafts(user_id, request_id)
    if method == "POST" and raw_path.rstrip("/").endswith("/confirm") and draft_id:
        return _handle_confirm_draft(user_id, draft_id, event, request_id)
    if method == "PATCH" and "/drafts/" in raw_path and draft_id:
        return _handle_patch_draft(user_id, draft_id, event, request_id)
    if method == "DELETE" and "/drafts/" in raw_path and draft_id:
        return _handle_delete_draft(user_id, draft_id, request_id)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported method or route.")
