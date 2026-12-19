"""Lambda handler for /warranty Vault API endpoints (list, summary, detail, create, patch, delete)."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import unquote

import boto3
from botocore.config import Config

from analytics import ist_today, parse_iso_date, to_decimal
from config import (
    PRESIGN_EXPIRY_SECONDS,
    WARRANTY_STATUSES,
    get_expenses_table_name,
    get_receipts_bucket,
    get_warranty_items_table_name,
)
from db import (
    ConflictError,
    delete_warranty_item,
    get_expense_by_id,
    get_warranty_item,
    put_warranty_item_if_not_exists,
    query_warranty_items_by_user,
    serialize_dynamodb_item,
    update_warranty_item_optimistic,
)
from editable_fields import clean_optional_str
from models import ValidationError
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
from warranty import add_months_to_date, validate_warranty_months, validate_warranty_status

logger = get_logger(__name__)


def _get_s3_client() -> Any:
    return boto3.client("s3", config=Config(signature_version="s3v4"))


def _days_left(expires_on: str | None, today_ist: date) -> int | None:
    if not isinstance(expires_on, str) or not expires_on.strip():
        return None
    try:
        return (date.fromisoformat(expires_on.strip()[:10]) - today_ist).days
    except ValueError:
        return None


def _enrich_item_view(item: dict[str, Any], today_ist: date) -> dict[str, Any]:
    out = dict(item)
    out["daysLeft"] = _days_left(out.get("expiresOn"), today_ist)
    return out


def _handle_list(user_id: str, params: dict[str, Any], request_id: str | None) -> dict[str, Any]:
    raw_status = (params.get("status") or "").strip().upper() or None
    if raw_status and raw_status not in ("ALL", *WARRANTY_STATUSES):
        return error_response(400, "INVALID_STATUS", f"status must be one of ALL, {list(WARRANTY_STATUSES)}.")
    if raw_status == "ALL":
        raw_status = None

    raw_days = (params.get("expiringWithinDays") or "").strip()
    max_days: int | None = None
    if raw_days:
        try:
            max_days = int(raw_days)
            if max_days < 0 or max_days > 3650:
                raise ValueError
        except ValueError:
            return error_response(400, "INVALID_PARAMETERS", "expiringWithinDays must be between 0 and 3650.")

    expense_id = (params.get("expenseId") or "").strip() or None
    items = query_warranty_items_by_user(
        get_warranty_items_table_name(),
        user_id,
        status=raw_status,
        expense_id=expense_id,
    )

    today_ist = ist_today()
    enriched = [_enrich_item_view(it, today_ist) for it in items]
    if max_days is not None:
        enriched = [
            it for it in enriched
            if it.get("status") == "ACTIVE" and it["daysLeft"] is not None and 0 <= it["daysLeft"] <= max_days
        ]

    logger.info(
        "Listed warranty items",
        extra={"requestId": request_id, "userId": user_id, "count": len(enriched)},
    )
    return json_response(200, {"items": enriched, "count": len(enriched)})


def _handle_summary(user_id: str, request_id: str | None) -> dict[str, Any]:
    items = query_warranty_items_by_user(get_warranty_items_table_name(), user_id)
    today_ist = ist_today()
    enriched = [_enrich_item_view(it, today_ist) for it in items]

    active = [it for it in enriched if it.get("status") == "ACTIVE"]
    expiring_30 = [
        it for it in active
        if it["daysLeft"] is not None and 0 <= it["daysLeft"] <= 30
    ]
    expired = [it for it in enriched if it.get("status") == "EXPIRED"]
    claimed = [it for it in enriched if it.get("status") == "CLAIMED"]

    logger.info(
        "Computed warranty summary",
        extra={"requestId": request_id, "userId": user_id, "active": len(active), "expiring30": len(expiring_30)},
    )
    return json_response(
        200,
        {
            "active": len(active),
            "expiringWithin30Days": len(expiring_30),
            "expired": len(expired),
            "claimed": len(claimed),
            "total": len(enriched),
            "expiringSoon": expiring_30[:5],
        },
    )


def _handle_detail(user_id: str, warranty_id: str, request_id: str | None) -> dict[str, Any]:
    item = get_warranty_item(get_warranty_items_table_name(), user_id, warranty_id)
    if not item:
        return error_response(404, "NOT_FOUND", "Warranty item not found.")

    s3 = _get_s3_client()
    bucket = get_receipts_bucket()
    original_url: str | None = None
    enhanced_url: str | None = None

    orig_key = item.get("proofOriginalKey")
    if isinstance(orig_key, str) and orig_key:
        original_url = s3.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": bucket, "Key": orig_key},
            ExpiresIn=PRESIGN_EXPIRY_SECONDS,
        )
    enh_key = item.get("proofEnhancedKey")
    if isinstance(enh_key, str) and enh_key:
        enhanced_url = s3.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": bucket, "Key": enh_key},
            ExpiresIn=PRESIGN_EXPIRY_SECONDS,
        )

    logger.info(
        "Fetched warranty item detail",
        extra={"requestId": request_id, "userId": user_id, "warrantyId": warranty_id},
    )
    return json_response(
        200,
        {
            "item": _enrich_item_view(item, ist_today()),
            "originalUrl": original_url,
            "enhancedUrl": enhanced_url,
        },
    )


def _handle_create(user_id: str, event: dict[str, Any], request_id: str | None) -> dict[str, Any]:
    try:
        body = parse_json_body(event)
        expense_id = clean_optional_str(body.get("expenseId"), "expenseId", 100)
        item_desc = clean_optional_str(body.get("itemDescription"), "itemDescription", 200)
        months = validate_warranty_months(body.get("warrantyMonths"))
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))
    except ValidationError as exc:
        return error_response(400, exc.code, exc.message)

    if not expense_id:
        return error_response(400, "MISSING_EXPENSE_ID", "expenseId is required.")
    if not item_desc:
        return error_response(400, "INVALID_FIELD", "itemDescription is required.")

    expense = get_expense_by_id(get_expenses_table_name(), user_id, expense_id, raw=True)
    if not expense:
        return error_response(404, "NOT_FOUND", "Expense not found.")

    purchase_date = str(expense.get("invoiceDate") or "").strip() or ist_today().isoformat()
    expires_on = add_months_to_date(purchase_date, months) if months is not None else None
    amt = to_decimal(expense.get("total"))
    now = utc_now_iso()
    warranty_id = str(uuid.uuid4())

    record: dict[str, Any] = {
        "userId": user_id,
        "warrantyId": warranty_id,
        "expenseId": expense_id,
        "receiptId": str(expense.get("receiptId") or expense_id),
        "itemDescription": item_desc,
        "purchaseDate": purchase_date,
        "vendorName": expense.get("vendorName"),
        "amount": amt.quantize(Decimal("0.01")) if amt is not None else None,
        "warrantyMonths": months,
        "warrantySource": "USER",
        "printedSnippet": None,
        "status": "ACTIVE",
        "proofOriginalKey": expense.get("s3Key"),
        "proofEnhancedKey": None,
        "remindersSent": {},
        "version": 1,
        "createdAt": now,
        "updatedAt": now,
    }
    if expires_on:
        record["expiresOn"] = expires_on

    put_warranty_item_if_not_exists(get_warranty_items_table_name(), record)
    serialized = serialize_dynamodb_item(record)
    logger.info(
        "Created manual warranty item",
        extra={"requestId": request_id, "userId": user_id, "warrantyId": warranty_id, "expenseId": expense_id},
    )
    return json_response(201, {"item": _enrich_item_view(serialized, ist_today())})


def _handle_patch(
    user_id: str,
    warranty_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        body = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    expected_version = body.get("version")
    if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
        return error_response(400, "INVALID_VERSION", "version must be a positive integer.")

    table_name = get_warranty_items_table_name()
    current = get_warranty_item(table_name, user_id, warranty_id)
    if not current:
        return error_response(404, "NOT_FOUND", "Warranty item not found.")

    updates: dict[str, Any] = {"updatedAt": utc_now_iso()}
    try:
        if "itemDescription" in body:
            desc = clean_optional_str(body["itemDescription"], "itemDescription", 200)
            if not desc:
                raise ValidationError("INVALID_FIELD", "itemDescription cannot be empty.")
            updates["itemDescription"] = desc

        if "status" in body:
            updates["status"] = validate_warranty_status(body["status"])

        purchase_date = str(current.get("purchaseDate") or "").strip() or ist_today().isoformat()
        months_changed = False
        if "warrantyMonths" in body:
            months = validate_warranty_months(body["warrantyMonths"])
            updates["warrantyMonths"] = months
            updates["warrantySource"] = "USER"
            months_changed = True
            updates["expiresOn"] = add_months_to_date(purchase_date, months) if months is not None else None

        if "expiresOn" in body and not (months_changed and body.get("expiresOn") is None):
            raw_exp = body["expiresOn"]
            if raw_exp is None or raw_exp == "":
                updates["expiresOn"] = None
            else:
                try:
                    updates["expiresOn"] = parse_iso_date(str(raw_exp)).isoformat()
                except ValueError as exc:
                    raise ValidationError("INVALID_DATE", "expiresOn must be yyyy-mm-dd.") from exc
                updates["warrantySource"] = "USER"
    except ValidationError as exc:
        return error_response(400, exc.code, exc.message)

    try:
        updated = update_warranty_item_optimistic(
            table_name,
            user_id,
            warranty_id,
            expected_version,
            updates,
        )
    except ConflictError:
        return error_response(
            409,
            "CONFLICT",
            "Warranty item was modified concurrently. Please reload and try again.",
        )

    logger.info(
        "Updated warranty item",
        extra={"requestId": request_id, "userId": user_id, "warrantyId": warranty_id, "status": updated.get("status")},
    )
    return json_response(200, {"item": _enrich_item_view(updated, ist_today())})


def _handle_delete(user_id: str, warranty_id: str, request_id: str | None) -> dict[str, Any]:
    deleted = delete_warranty_item(get_warranty_items_table_name(), user_id, warranty_id)
    if not deleted:
        return error_response(404, "NOT_FOUND", "Warranty item not found.")
    logger.info(
        "Deleted warranty item",
        extra={"requestId": request_id, "userId": user_id, "warrantyId": warranty_id},
    )
    return json_response(200, {"deleted": True, "warrantyId": warranty_id})


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Route /warranty requests."""
    request_id = extract_request_id(event)
    try:
        user_id = extract_user_id(event)
    except ValueError as exc:
        return error_response(401, "UNAUTHORIZED", str(exc))
    if not user_id:
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user subject.")

    http_method = (
        (event.get("requestContext") or {}).get("http", {}).get("method")
        or event.get("httpMethod")
        or ""
    ).upper()
    blocked = guard_not_deleting(user_id, method=http_method)
    if blocked:
        return blocked
    raw_path = event.get("rawPath") or event.get("path") or ""
    path_params = event.get("pathParameters") or {}
    warranty_id = unquote(str(path_params.get("id") or "").strip())

    if http_method == "GET" and raw_path.rstrip("/") == "/warranty/summary":
        return _handle_summary(user_id, request_id)
    if http_method == "GET" and warranty_id:
        return _handle_detail(user_id, warranty_id, request_id)
    if http_method == "GET":
        return _handle_list(user_id, event.get("queryStringParameters") or {}, request_id)
    if http_method == "POST":
        return _handle_create(user_id, event, request_id)
    if http_method == "PATCH" and warranty_id:
        return _handle_patch(user_id, warranty_id, event, request_id)
    if http_method == "DELETE" and warranty_id:
        return _handle_delete(user_id, warranty_id, request_id)

    return error_response(404, "NOT_FOUND", "Route not found.")
