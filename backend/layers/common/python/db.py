"""DynamoDB persistence helpers for Receipts, Expenses, Categories, Corrections, and UsageCounters."""

from __future__ import annotations

import base64
import json
import random
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

from config import (
    DEFAULT_BUDGET_ALERT_PERCENT,
    DEFAULT_CATEGORIES,
    DIGEST_ALERT_TYPES,
    MAX_BUDGETS_PER_USER,
    MAX_EDIT_HISTORY_ENTRIES,
    MAX_SEARCH_SCAN_ITEMS,
    ReceiptStatus,
)
from utils import get_logger
from validation import is_missing_gst_breakup

logger = get_logger(__name__)

_MONEY_FIELD_KEYS = frozenset(
    {
        "subtotal",
        "tax",
        "total",
        "taxableValue",
        "cgst",
        "sgst",
        "igst",
        "cess",
        "unitPrice",
        "price",
        "quantity",
        "monthlyLimit",
        "refundedAmount",
        "pendingRefundAmount",
        "amount",
        "lastUnitPrice",
        "unitPricePerBase",
        "sizeValue",
    }
)


class ConflictError(Exception):
    """Raised when optimistic locking detects a concurrent modification."""


def get_dynamodb_resource() -> Any:
    """Return a boto3 DynamoDB resource."""
    return boto3.resource("dynamodb")


def sanitize_for_dynamodb(value: Any) -> Any:
    """Recursively convert any Python float into Decimal so no float is ever sent to DynamoDB."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [sanitize_for_dynamodb(item) for item in value]
    if isinstance(value, dict):
        return {k: sanitize_for_dynamodb(v) for k, v in value.items()}
    return value


def serialize_dynamodb_item(value: Any, parent_key: str | None = None) -> Any:
    """
    Recursively convert DynamoDB Decimal values for JSON API responses.

    Monetary and quantity fields are serialized as strings so float is never used
    for money anywhere. Non-monetary numbers (e.g. fileSize, confidence, version)
    become int or float.
    """
    if isinstance(value, Decimal):
        if parent_key in _MONEY_FIELD_KEYS:
            return format(value, "f")
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, list):
        return [serialize_dynamodb_item(item, parent_key=parent_key) for item in value]
    if isinstance(value, dict):
        return {k: serialize_dynamodb_item(v, parent_key=k) for k, v in value.items()}
    return value


def create_receipt_record(table_name: str, item: dict[str, Any]) -> None:
    """Persist a new receipt record in DynamoDB without overwriting an existing key."""
    table = get_dynamodb_resource().Table(table_name)
    table.put_item(
        Item=sanitize_for_dynamodb(item),
        ConditionExpression="attribute_not_exists(userId) AND attribute_not_exists(receiptId)",
    )


def mark_receipt_uploaded(
    table_name: str,
    user_id: str,
    receipt_id: str,
    uploaded_at: str,
    file_size: int | None = None,
) -> bool:
    """Idempotently transition a receipt from UPLOADING to UPLOADED."""
    table = get_dynamodb_resource().Table(table_name)
    update_parts = ["#status = :uploaded", "uploadedAt = :uploaded_at"]
    expr_values: dict[str, Any] = {
        ":uploading": ReceiptStatus.UPLOADING.value,
        ":uploaded": ReceiptStatus.UPLOADED.value,
        ":uploaded_at": uploaded_at,
    }
    if file_size is not None:
        update_parts.append("fileSize = :file_size")
        expr_values[":file_size"] = file_size

    try:
        table.update_item(
            Key={"userId": user_id, "receiptId": receipt_id},
            UpdateExpression="SET " + ", ".join(update_parts),
            ConditionExpression=(
                "attribute_exists(userId) AND attribute_exists(receiptId) AND #status = :uploading"
            ),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues=expr_values,
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def mark_receipt_failed(
    table_name: str,
    user_id: str,
    receipt_id: str,
    error_code: str,
    error_message: str,
    failed_at: str,
) -> None:
    """Update a receipt record to FAILED with an error code and short readable reason."""
    table = get_dynamodb_resource().Table(table_name)
    table.update_item(
        Key={"userId": user_id, "receiptId": receipt_id},
        UpdateExpression=(
            "SET #status = :failed, errorCode = :code, errorMessage = :msg, failedAt = :failed_at"
        ),
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={
            ":failed": ReceiptStatus.FAILED.value,
            ":code": error_code,
            ":msg": error_message,
            ":failed_at": failed_at,
        },
    )


def get_receipt_by_id(table_name: str, user_id: str, receipt_id: str) -> dict[str, Any] | None:
    table = get_dynamodb_resource().Table(table_name)
    response = table.get_item(Key={"userId": user_id, "receiptId": receipt_id})
    item = response.get("Item")
    return serialize_dynamodb_item(item) if item else None


def query_user_receipts(table_name: str, user_id: str) -> list[dict[str, Any]]:
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
    }

    while True:
        response = table.query(**query_kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    normalized = [serialize_dynamodb_item(item) for item in items]
    normalized.sort(key=lambda item: item.get("createdAt", ""), reverse=True)
    return normalized


def put_expense_if_not_exists(table_name: str, item: dict[str, Any]) -> bool:
    """Idempotently create an Expenses record keyed by (userId, expenseId)."""
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.put_item(
            Item=sanitize_for_dynamodb(item),
            ConditionExpression="attribute_not_exists(userId) AND attribute_not_exists(expenseId)",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def get_expense_by_id(
    table_name: str,
    user_id: str,
    expense_id: str,
    *,
    raw: bool = False,
) -> dict[str, Any] | None:
    table = get_dynamodb_resource().Table(table_name)
    response = table.get_item(Key={"userId": user_id, "expenseId": expense_id})
    item = response.get("Item")
    if not item:
        return None
    return item if raw else serialize_dynamodb_item(item)


def query_user_expenses(table_name: str, user_id: str) -> list[dict[str, Any]]:
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
    }

    while True:
        response = table.query(**query_kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    normalized = [serialize_dynamodb_item(item) for item in items]
    normalized.sort(key=lambda item: item.get("createdAt", ""), reverse=True)
    return normalized


def query_user_expenses_paginated(
    table_name: str,
    user_id: str,
    *,
    status_filter: str | None = None,
    category_filter: str | None = None,
    category_source_filter: str | None = None,
    vendor_filter: str | None = None,
    missing_tax_breakup: bool = False,
    limit: int = 50,
    next_token: str | None = None,
) -> dict[str, Any]:
    """
    Query caller's expenses ordered newest first with optional status, category
    (including '__UNCATEGORISED__'), categorySource, vendor, and missingTaxBreakup
    filters plus pagination.
    """
    all_items = query_user_expenses(table_name, user_id)

    counts: dict[str, int] = {}
    for item in all_items:
        st = item.get("status") or "UNKNOWN"
        counts[st] = counts.get(st, 0) + 1

    filtered = all_items
    if status_filter:
        filtered = [item for item in filtered if item.get("status") == status_filter]
    if category_filter:
        if category_filter == "__UNCATEGORISED__":
            filtered = [item for item in filtered if not item.get("category")]
        else:
            filtered = [item for item in filtered if item.get("category") == category_filter]
    if category_source_filter:
        filtered = [
            item for item in filtered if item.get("categorySource") == category_source_filter
        ]
    if vendor_filter:
        needle = vendor_filter.strip().lower()
        filtered = [
            item
            for item in filtered
            if needle in str(item.get("vendorName") or "").lower()
            or needle in str(item.get("vendorKey") or "").lower()
        ]
    if missing_tax_breakup:
        filtered = [item for item in filtered if is_missing_gst_breakup(item)]

    offset = 0
    if next_token:
        from utils import decode_user_cursor

        decoded = decode_user_cursor(next_token, user_id)
        if not isinstance(decoded.get("offset"), int) or decoded["offset"] < 0:
            raise ValueError("Invalid pagination cursor.")
        offset = decoded["offset"]

    page_items = filtered[offset : offset + limit]
    new_offset = offset + len(page_items)
    out_token: str | None = None
    if new_offset < len(filtered):
        from utils import encode_user_cursor

        out_token = encode_user_cursor({"offset": new_offset}, user_id)

    return {
        "expenses": page_items,
        "count": len(page_items),
        "total": len(filtered),
        "counts": counts,
        "nextToken": out_token,
    }


def query_dup_hash_matches(table_name: str, user_id: str, dup_hash: str) -> list[str]:
    """
    Query Expenses ByDupHash GSI for matching expenseIds belonging to user_id.
    Falls back to querying the base table by userId if the GSI is still backfilling.
    """
    table = get_dynamodb_resource().Table(table_name)
    try:
        response = table.query(
            IndexName="ByDupHash",
            KeyConditionExpression=Key("userId").eq(user_id) & Key("dupHash").eq(dup_hash),
        )
    except ClientError as exc:
        err = exc.response.get("Error", {})
        if err.get("Code") == "ValidationException" and "backfilling" in str(err.get("Message", "")).lower():
            logger.warning(
                "ByDupHash GSI is backfilling; falling back to primary table query",
                extra={"userId": user_id},
            )
            items: list[dict[str, Any]] = []
            query_kwargs: dict[str, Any] = {
                "KeyConditionExpression": Key("userId").eq(user_id),
                "FilterExpression": Attr("dupHash").eq(dup_hash),
                "ProjectionExpression": "expenseId",
            }
            while True:
                page = table.query(**query_kwargs)
                items.extend(page.get("Items", []))
                last_key = page.get("LastEvaluatedKey")
                if not last_key:
                    break
                query_kwargs["ExclusiveStartKey"] = last_key
            return [str(item["expenseId"]) for item in items if item.get("expenseId")]
        raise

    return [
        str(item["expenseId"])
        for item in response.get("Items", [])
        if item.get("expenseId")
    ]


def query_expenses_by_vendor_key(
    table_name: str,
    user_id: str,
    vendor_key: str,
) -> list[dict[str, Any]]:
    """
    Paginated query of all raw expense items for `user_id` with `vendorKey == vendor_key`
    using the `ByVendorKey` GSI (with primary-table fallback while backfilling).
    """
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "IndexName": "ByVendorKey",
        "KeyConditionExpression": Key("userId").eq(user_id) & Key("vendorKey").eq(vendor_key),
    }

    try:
        while True:
            response = table.query(**query_kwargs)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            query_kwargs["ExclusiveStartKey"] = last_key
        return items
    except ClientError as exc:
        err = exc.response.get("Error", {})
        err_code = str(err.get("Code") or "")
        err_msg = str(err.get("Message") or "").lower()
        if err_code in ("ValidationException", "ResourceNotFoundException") and (
            "backfilling" in err_msg or "index" in err_msg or "byvendorkey" in err_msg
        ):
            logger.warning(
                "ByVendorKey GSI unavailable or backfilling; falling back to primary table query",
                extra={"userId": user_id},
            )
            items = []
            fallback_kwargs: dict[str, Any] = {
                "KeyConditionExpression": Key("userId").eq(user_id),
                "FilterExpression": Attr("vendorKey").eq(vendor_key),
            }
            while True:
                page = table.query(**fallback_kwargs)
                items.extend(page.get("Items", []))
                last_key = page.get("LastEvaluatedKey")
                if not last_key:
                    break
                fallback_kwargs["ExclusiveStartKey"] = last_key
            return items
        raise


def batch_recategorize_expenses(
    table_name: str,
    raw_items: list[dict[str, Any]],
    category: str,
    updated_at: str,
) -> int:
    """
    Batch-write category updates for eligible expenses (caller filters out categorySource=USER)
    in chunks of 25 with exponential backoff retries on UnprocessedItems.
    """
    if not raw_items:
        return 0

    resource = get_dynamodb_resource()
    prepared_requests: list[dict[str, Any]] = []

    for raw in raw_items:
        updated = dict(raw)
        old_cat = updated.get("category")
        updated["category"] = category
        updated["categorySource"] = "USER"
        updated["categoryConfidence"] = Decimal("1.0")
        updated["categoryRationale"] = "Applied via bulk vendor recategorisation"
        updated["updatedAt"] = updated_at
        updated["version"] = int(updated.get("version") or 1) + 1

        history = list(updated.get("editHistory") or [])
        history.append(
            {
                "field": "category",
                "old": old_cat,
                "new": category,
                "timestamp": updated_at,
            }
        )
        updated["editHistory"] = history[-MAX_EDIT_HISTORY_ENTRIES:]
        sanitized = sanitize_for_dynamodb(updated)
        prepared_requests.append({"PutRequest": {"Item": sanitized}})

    updated_count = 0
    for start in range(0, len(prepared_requests), 25):
        chunk = prepared_requests[start : start + 25]
        pending: dict[str, list[dict[str, Any]]] = {table_name: chunk}
        for attempt in range(5):
            response = resource.batch_write_item(RequestItems=pending)
            unprocessed = response.get("UnprocessedItems") or {}
            if not unprocessed.get(table_name):
                break
            pending = unprocessed
            if attempt < 4:
                time.sleep(random.uniform(0.05, 0.2 * (2**attempt)))
        else:
            remaining = len(pending.get(table_name, []))
            updated_count += len(chunk) - remaining
            raise RuntimeError(f"Failed to batch write {remaining} unprocessed expense items.")
        updated_count += len(chunk)

    return updated_count


def _increment_counter(
    table_name: str,
    user_id: str,
    counter_key: str,
    count_attr: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.update_item(
            Key={"userId": user_id, "counterKey": counter_key},
            UpdateExpression=f"ADD {count_attr} :inc SET expiresAt = if_not_exists(expiresAt, :ttl)",
            ConditionExpression=f"attribute_not_exists({count_attr}) OR {count_attr} < :limit",
            ExpressionAttributeValues={
                ":inc": 1,
                ":limit": max_per_day,
                ":ttl": ttl_epoch,
            },
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def increment_daily_fallback_counter(
    table_name: str,
    user_id: str,
    utc_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically increment the user's daily Bedrock vision fallback counter."""
    return _increment_counter(
        table_name,
        user_id,
        f"BEDROCK_FALLBACK#{utc_date_str}",
        "fallbackCount",
        max_per_day,
        ttl_epoch,
    )


def increment_daily_agent_counter(
    table_name: str,
    user_id: str,
    utc_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically increment the user's daily Strands categorisation agent counter."""
    return _increment_counter(
        table_name,
        user_id,
        f"AGENT_CATEGORIZE#{utc_date_str}",
        "agentCategorizeCount",
        max_per_day,
        ttl_epoch,
    )


def increment_daily_voice_edit_counter(
    table_name: str,
    user_id: str,
    utc_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically increment the user's daily voice-edit counter."""
    return _increment_counter(
        table_name,
        user_id,
        f"VOICE_EDIT#{utc_date_str}",
        "voiceEditCount",
        max_per_day,
        ttl_epoch,
    )


def increment_daily_price_llm_counter(
    table_name: str,
    user_id: str,
    utc_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically increment the user's daily optional price normalisation LLM counter."""
    return _increment_counter(
        table_name,
        user_id,
        f"PRICE_LLM#{utc_date_str}",
        "priceLlmCount",
        max_per_day,
        ttl_epoch,
    )


def increment_daily_digest_counter(
    table_name: str,
    user_id: str,
    ist_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically enforce max digest emails per user per Asia/Kolkata day (default 1)."""
    return _increment_counter(
        table_name,
        user_id,
        f"ALERT_DIGEST#{ist_date_str}",
        "digestCount",
        max_per_day,
        ttl_epoch,
    )


def increment_daily_monthly_send_counter(
    table_name: str,
    user_id: str,
    ist_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically enforce max on-demand monthly report emails per user per day (default 3)."""
    return _increment_counter(
        table_name,
        user_id,
        f"MONTHLY_SEND#{ist_date_str}",
        "monthlySendCount",
        max_per_day,
        ttl_epoch,
    )


def increment_daily_test_email_counter(
    table_name: str,
    user_id: str,
    ist_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically enforce max test emails per user per day (default 3)."""
    return _increment_counter(
        table_name,
        user_id,
        f"TEST_EMAIL#{ist_date_str}",
        "testEmailCount",
        max_per_day,
        ttl_epoch,
    )


def increment_presign_minute_rate(
    table_name: str,
    user_id: str,
    utc_minute_str: str,
    max_per_minute: int,
    ttl_epoch: int,
) -> bool:
    """Atomically enforce per-user per-minute presign rate limit."""
    return _increment_counter(
        table_name,
        user_id,
        f"PRESIGN_MIN#{utc_minute_str}",
        "presignCount",
        max_per_minute,
        ttl_epoch,
    )


def increment_daily_upload_counter(
    table_name: str,
    user_id: str,
    utc_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically enforce daily upload cap per user."""
    return _increment_counter(
        table_name,
        user_id,
        f"UPLOAD_DAY#{utc_date_str}",
        "uploadCount",
        max_per_day,
        ttl_epoch,
    )


def increment_daily_health_ping_counter(
    table_name: str,
    user_id: str,
    utc_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically rate-limit /chat/health?ping=true calls (5 per day per user)."""
    return _increment_counter(
        table_name,
        user_id,
        f"CHAT_PING#{utc_date_str}",
        "chatPingCount",
        max_per_day,
        ttl_epoch,
    )


_GSI_KEY_ATTRS = frozenset({"invoiceDate", "vendorKey", "dupHash"})


def update_expense_optimistic(
    table_name: str,
    user_id: str,
    expense_id: str,
    expected_version: int,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Update an Expense item using optimistic locking on `version`."""
    table = get_dynamodb_resource().Table(table_name)

    set_clauses: list[str] = []
    remove_clauses: list[str] = []
    expr_names: dict[str, str] = {"#version": "version"}
    expr_values: dict[str, Any] = {
        ":expected_version": expected_version,
        ":new_version": expected_version + 1,
    }
    set_clauses.append("#version = :new_version")

    for idx, (attr, value) in enumerate(updates.items()):
        name_placeholder = f"#f{idx}"
        expr_names[name_placeholder] = attr
        if attr in _GSI_KEY_ATTRS and (value is None or value == ""):
            # DynamoDB GSI keys cannot be NULL or empty string; REMOVE instead of SET.
            remove_clauses.append(name_placeholder)
            continue
        val_placeholder = f":v{idx}"
        expr_values[val_placeholder] = sanitize_for_dynamodb(value)
        set_clauses.append(f"{name_placeholder} = {val_placeholder}")

    update_expr = "SET " + ", ".join(set_clauses)
    if remove_clauses:
        update_expr += " REMOVE " + ", ".join(remove_clauses)

    try:
        response = table.update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression=update_expr,
            ConditionExpression=(
                "attribute_exists(userId) AND attribute_exists(expenseId) AND #version = :expected_version"
            ),
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_values,
            ReturnValues="ALL_NEW",
        )
        return serialize_dynamodb_item(response["Attributes"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise ConflictError("Expense was modified concurrently. Please reload and retry.") from exc
        raise


def confirm_expense_optimistic(
    table_name: str,
    user_id: str,
    expense_id: str,
    expected_version: int,
    confirmed_at: str,
) -> dict[str, Any]:
    """Mark an expense CONFIRMED using optimistic locking on `version`."""
    return update_expense_optimistic(
        table_name=table_name,
        user_id=user_id,
        expense_id=expense_id,
        expected_version=expected_version,
        updates={
            "status": "CONFIRMED",
            "needsReview": False,
            "confirmedAt": confirmed_at,
            "updatedAt": confirmed_at,
        },
    )


# ---------------------------------------------------------------------------
# Categories CRUD + Lazy Seeding
# ---------------------------------------------------------------------------
def query_user_categories(table_name: str, user_id: str) -> list[dict[str, Any]]:
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
    }
    while True:
        response = table.query(**query_kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    normalized = [serialize_dynamodb_item(item) for item in items]
    normalized.sort(key=lambda c: (not bool(c.get("isDefault")), str(c.get("categoryName", "")).lower()))
    return normalized


def ensure_user_categories(table_name: str, user_id: str, created_at: str) -> list[dict[str, Any]]:
    """Lazily seed the 15 default categories the first time a user's categories are requested."""
    existing = query_user_categories(table_name, user_id)
    if existing:
        return existing

    table = get_dynamodb_resource().Table(table_name)
    for cat_name in DEFAULT_CATEGORIES:
        try:
            table.put_item(
                Item={
                    "userId": user_id,
                    "categoryName": cat_name,
                    "isDefault": True,
                    "createdAt": created_at,
                },
                ConditionExpression="attribute_not_exists(userId) AND attribute_not_exists(categoryName)",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    return query_user_categories(table_name, user_id)


def create_user_category(
    table_name: str,
    user_id: str,
    category_name: str,
    created_at: str,
) -> dict[str, Any]:
    """Create a custom category for `user_id`. Raises ConflictError if it already exists."""
    table = get_dynamodb_resource().Table(table_name)
    item = {
        "userId": user_id,
        "categoryName": category_name,
        "isDefault": False,
        "createdAt": created_at,
    }
    try:
        table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(userId) AND attribute_not_exists(categoryName)",
        )
        return item
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise ConflictError(f"Category '{category_name}' already exists.") from exc
        raise


def delete_user_category(table_name: str, user_id: str, category_name: str) -> bool:
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.delete_item(
            Key={"userId": user_id, "categoryName": category_name},
            ConditionExpression="attribute_exists(userId) AND attribute_exists(categoryName)",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def query_expenses_using_category(
    expenses_table: str,
    user_id: str,
    category_name: str,
) -> list[dict[str, Any]]:
    """Paginated query returning raw expense items assigned `category == category_name`."""
    table = get_dynamodb_resource().Table(expenses_table)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
        "FilterExpression": Attr("category").eq(category_name),
    }
    while True:
        response = table.query(**query_kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key
    return items


def reassign_category_on_expenses(
    expenses_table: str,
    user_id: str,
    expense_ids: list[str],
    new_category: str,
    updated_at: str,
) -> int:
    table = get_dynamodb_resource().Table(expenses_table)
    updated = 0
    for expense_id in expense_ids:
        table.update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression="SET category = :cat, updatedAt = :now",
            ExpressionAttributeValues={":cat": new_category, ":now": updated_at},
        )
        updated += 1
    return updated


# ---------------------------------------------------------------------------
# Learned Vendor Rules (CorrectionsTable keyed by userId, vendorKey)
# ---------------------------------------------------------------------------
def query_user_rules(table_name: str, user_id: str) -> list[dict[str, Any]]:
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
    }
    while True:
        response = table.query(**query_kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    normalized = [serialize_dynamodb_item(item) for item in items]
    normalized.sort(key=lambda r: (-(r.get("count") or 0), str(r.get("vendorKey", ""))))
    return normalized


def upsert_correction_rule(
    table_name: str,
    user_id: str,
    vendor_key: str,
    category: str,
    now: str,
    *,
    vendor_name: str | None = None,
) -> dict[str, Any]:
    """Create or update a learned vendor rule, incrementing its correction count."""
    table = get_dynamodb_resource().Table(table_name)
    update_expr = "SET category = :cat, updatedAt = :now, lastUsedAt = :now ADD #count :inc"
    expr_values: dict[str, Any] = {
        ":cat": category,
        ":now": now,
        ":inc": 1,
    }
    if vendor_name:
        update_expr = (
            "SET category = :cat, updatedAt = :now, lastUsedAt = :now, vendorName = :vname "
            "ADD #count :inc"
        )
        expr_values[":vname"] = vendor_name

    response = table.update_item(
        Key={"userId": user_id, "vendorKey": vendor_key},
        UpdateExpression=update_expr,
        ExpressionAttributeNames={"#count": "count"},
        ExpressionAttributeValues=expr_values,
        ReturnValues="ALL_NEW",
    )
    return serialize_dynamodb_item(response["Attributes"])


def increment_rule_usage(
    table_name: str,
    user_id: str,
    vendor_key: str,
    now: str,
) -> None:
    """Increment usage counter and lastUsedAt when a RULE matches during Categorize."""
    table = get_dynamodb_resource().Table(table_name)
    table.update_item(
        Key={"userId": user_id, "vendorKey": vendor_key},
        UpdateExpression="SET lastUsedAt = :now ADD #count :inc",
        ExpressionAttributeNames={"#count": "count"},
        ExpressionAttributeValues={":now": now, ":inc": 1},
    )


def delete_user_rule(table_name: str, user_id: str, vendor_key: str) -> bool:
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.delete_item(
            Key={"userId": user_id, "vendorKey": vendor_key},
            ConditionExpression="attribute_exists(userId) AND attribute_exists(vendorKey)",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


# ---------------------------------------------------------------------------
# Step 5: ByDate Analytics Queries, ChatSessions & Insights
# ---------------------------------------------------------------------------
def query_expenses_by_date_range(
    table_name: str,
    user_id: str,
    from_date: str | None = None,
    to_date: str | None = None,
    *,
    max_rows: int | None = None,
    raw: bool = True,
) -> list[dict[str, Any]]:
    """
    Paginated query over Expenses `ByDate` GSI for `user_id`, optionally bounded
    by inclusive `from_date` / `to_date` (yyyy-mm-dd). Falls back to base table
    query if `ByDate` is still backfilling.
    """
    table = get_dynamodb_resource().Table(table_name)
    key_cond = Key("userId").eq(user_id)
    if from_date and to_date:
        key_cond = key_cond & Key("invoiceDate").between(from_date, to_date)
    elif from_date:
        key_cond = key_cond & Key("invoiceDate").gte(from_date)
    elif to_date:
        key_cond = key_cond & Key("invoiceDate").lte(to_date)

    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "IndexName": "ByDate",
        "KeyConditionExpression": key_cond,
    }

    try:
        while True:
            if max_rows is not None:
                remaining = max_rows - len(items)
                if remaining <= 0:
                    break
                query_kwargs["Limit"] = remaining
            response = table.query(**query_kwargs)
            items.extend(response.get("Items", []))
            if max_rows is not None and len(items) >= max_rows:
                items = items[:max_rows]
                break
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            query_kwargs["ExclusiveStartKey"] = last_key
    except ClientError as exc:
        err = exc.response.get("Error", {})
        if err.get("Code") == "ValidationException" and "backfilling" in str(err.get("Message", "")).lower():
            logger.warning(
                "ByDate GSI is backfilling; falling back to primary table query",
                extra={"userId": user_id},
            )
            items = []
            fb_kwargs: dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(user_id)}
            while True:
                page = table.query(**fb_kwargs)
                for row in page.get("Items", []):
                    inv_date = row.get("invoiceDate")
                    if not isinstance(inv_date, str) or not inv_date:
                        continue
                    if from_date and inv_date < from_date:
                        continue
                    if to_date and inv_date > to_date:
                        continue
                    items.append(row)
                    if max_rows is not None and len(items) >= max_rows:
                        break
                if max_rows is not None and len(items) >= max_rows:
                    items = items[:max_rows]
                    break
                last_key = page.get("LastEvaluatedKey")
                if not last_key:
                    break
                fb_kwargs["ExclusiveStartKey"] = last_key
        else:
            raise

    return items if raw else [serialize_dynamodb_item(item) for item in items]


def batch_get_expenses(
    table_name: str,
    user_id: str,
    expense_ids: list[str],
    *,
    raw: bool = True,
) -> list[dict[str, Any]]:
    """
    Fetch full Expense records for `expense_ids` belonging strictly to `user_id`
    via DynamoDB BatchGetItem (100 keys/request, retrying UnprocessedKeys).
    """
    if not expense_ids:
        return []

    resource = get_dynamodb_resource()
    results_by_id: dict[str, dict[str, Any]] = {}
    unique_ids = list(dict.fromkeys(eid for eid in expense_ids if eid))

    for start in range(0, len(unique_ids), 100):
        chunk = unique_ids[start : start + 100]
        request_items: dict[str, Any] = {
            table_name: {
                "Keys": [{"userId": user_id, "expenseId": eid} for eid in chunk],
            }
        }
        for attempt in range(5):
            response = resource.batch_get_item(RequestItems=request_items)
            for item in (response.get("Responses") or {}).get(table_name, []):
                eid = item.get("expenseId")
                if eid:
                    results_by_id[eid] = item if raw else serialize_dynamodb_item(item)
            unprocessed = response.get("UnprocessedKeys") or {}
            if not unprocessed.get(table_name):
                break
            request_items = unprocessed
            if attempt < 4:
                time.sleep(random.uniform(0.05, 0.2 * (2**attempt)))
        else:
            raise RuntimeError("Failed to read all UnprocessedKeys during batch_get_expenses.")

    return [results_by_id[eid] for eid in unique_ids if eid in results_by_id]


def query_user_expenses_capped(
    table_name: str,
    user_id: str,
    *,
    max_scan: int = MAX_SEARCH_SCAN_ITEMS,
) -> tuple[list[dict[str, Any]], bool]:
    """
    Paginated query of caller's raw Expenses rows from the base table,
    reading at most `max_scan` items and reporting `truncated=True` if more exist.
    """
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    truncated = False
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
    }
    while True:
        remaining_plus_one = (max_scan - len(items)) + 1
        if remaining_plus_one <= 1:
            truncated = True
            break
        query_kwargs["Limit"] = remaining_plus_one
        response = table.query(**query_kwargs)
        page_items = response.get("Items", [])
        items.extend(page_items)
        if len(items) > max_scan:
            items = items[:max_scan]
            truncated = True
            break
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    return items, truncated


def query_expenses_by_date_capped(
    table_name: str,
    user_id: str,
    from_date: str | None,
    to_date: str | None,
    *,
    max_scan: int = MAX_SEARCH_SCAN_ITEMS,
) -> tuple[list[dict[str, Any]], bool]:
    """
    Query ByDate GSI up to `max_scan` matching IDs (plus primary-table fallback
    when backfilling) and batch-fetch full Expense records from the base table.
    """
    table = get_dynamodb_resource().Table(table_name)
    key_cond = Key("userId").eq(user_id)
    if from_date and to_date:
        key_cond = key_cond & Key("invoiceDate").between(from_date, to_date)
    elif from_date:
        key_cond = key_cond & Key("invoiceDate").gte(from_date)
    elif to_date:
        key_cond = key_cond & Key("invoiceDate").lte(to_date)

    matched_rows: list[dict[str, Any]] = []
    truncated = False
    query_kwargs: dict[str, Any] = {
        "IndexName": "ByDate",
        "KeyConditionExpression": key_cond,
    }
    try:
        while True:
            rem = (max_scan - len(matched_rows)) + 1
            if rem <= 1:
                truncated = True
                break
            query_kwargs["Limit"] = rem
            response = table.query(**query_kwargs)
            matched_rows.extend(response.get("Items", []))
            if len(matched_rows) > max_scan:
                matched_rows = matched_rows[:max_scan]
                truncated = True
                break
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            query_kwargs["ExclusiveStartKey"] = last_key
    except ClientError as exc:
        err = exc.response.get("Error", {})
        if err.get("Code") == "ValidationException" and "backfilling" in str(err.get("Message", "")).lower():
            all_items, base_trunc = query_user_expenses_capped(table_name, user_id, max_scan=max_scan)
            filtered_full: list[dict[str, Any]] = []
            for row in all_items:
                inv_date = row.get("invoiceDate")
                if not isinstance(inv_date, str) or not inv_date:
                    continue
                if from_date and inv_date < from_date:
                    continue
                if to_date and inv_date > to_date:
                    continue
                filtered_full.append(row)
            return filtered_full, base_trunc
        raise

    ids = [str(r["expenseId"]) for r in matched_rows if r.get("expenseId")]
    full_items = batch_get_expenses(table_name, user_id, ids, raw=True)
    return full_items, truncated


# ---------------------------------------------------------------------------
# Feature 2: Budgets CRUD (BudgetsTable keyed by userId, budgetKey)
# ---------------------------------------------------------------------------
def query_user_budgets(table_name: str, user_id: str) -> list[dict[str, Any]]:
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
    }
    while True:
        response = table.query(**query_kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    serialized = [serialize_dynamodb_item(item) for item in items]
    serialized.sort(
        key=lambda b: (
            0 if b.get("budgetKey") == "__TOTAL__" else 1,
            str(b.get("budgetKey") or "").lower(),
        )
    )
    return serialized


def upsert_user_budget(
    table_name: str,
    user_id: str,
    budget_key: str,
    *,
    monthly_limit: Decimal,
    currency: str,
    alert_at_percent: int = DEFAULT_BUDGET_ALERT_PERCENT,
    now: str,
    max_budgets: int = MAX_BUDGETS_PER_USER,
) -> dict[str, Any]:
    """Create or update a user budget, enforcing `max_budgets` on new keys."""
    existing = query_user_budgets(table_name, user_id)
    exists_already = any(b.get("budgetKey") == budget_key for b in existing)
    if not exists_already and len(existing) >= max_budgets:
        raise ValueError(f"Maximum of {max_budgets} budgets per user reached.")

    table = get_dynamodb_resource().Table(table_name)
    response = table.update_item(
        Key={"userId": user_id, "budgetKey": budget_key},
        UpdateExpression=(
            "SET monthlyLimit = :limit, currency = :cur, alertAtPercent = :alert, "
            "updatedAt = :now, createdAt = if_not_exists(createdAt, :now)"
        ),
        ExpressionAttributeValues={
            ":limit": sanitize_for_dynamodb(monthly_limit),
            ":cur": currency,
            ":alert": int(alert_at_percent),
            ":now": now,
        },
        ReturnValues="ALL_NEW",
    )
    return serialize_dynamodb_item(response["Attributes"])


def delete_user_budget(table_name: str, user_id: str, budget_key: str) -> bool:
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.delete_item(
            Key={"userId": user_id, "budgetKey": budget_key},
            ConditionExpression="attribute_exists(userId) AND attribute_exists(budgetKey)",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def count_user_expense_backlog(table_name: str, user_id: str) -> dict[str, int]:
    """
    Count total NEEDS_REVIEW expenses (including items without invoiceDate) across
    all pages of `user_id`'s Expenses table.
    """
    table = get_dynamodb_resource().Table(table_name)
    needs_review_count = 0
    uncategorised_count = 0
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
        "ProjectionExpression": "expenseId, #st, category",
        "ExpressionAttributeNames": {"#st": "status"},
    }
    while True:
        response = table.query(**query_kwargs)
        for item in response.get("Items", []):
            if item.get("status") == "NEEDS_REVIEW":
                needs_review_count += 1
            if not item.get("category"):
                uncategorised_count += 1
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key
    return {
        "needsReviewCount": needs_review_count,
        "uncategorisedCount": uncategorised_count,
    }


def scan_distinct_expense_users(table_name: str) -> list[str]:
    """Scan Expenses projecting `userId` only to discover active users for nightly insights."""
    table = get_dynamodb_resource().Table(table_name)
    users: set[str] = set()
    scan_kwargs: dict[str, Any] = {"ProjectionExpression": "userId"}
    while True:
        response = table.scan(**scan_kwargs)
        for item in response.get("Items", []):
            uid = item.get("userId")
            if isinstance(uid, str) and uid:
                users.add(uid)
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        scan_kwargs["ExclusiveStartKey"] = last_key
    return sorted(users)


def increment_daily_chat_counter(
    table_name: str,
    user_id: str,
    utc_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically increment the user's daily chat message counter."""
    return _increment_counter(
        table_name,
        user_id,
        f"CHAT_MSG#{utc_date_str}",
        "chatMessageCount",
        max_per_day,
        ttl_epoch,
    )


def increment_insights_refresh_counter(
    table_name: str,
    user_id: str,
    hour_bucket: str,
    max_per_hour: int,
    ttl_epoch: int,
) -> bool:
    """Atomically rate-limit manual POST /insights/refresh calls per user per hour."""
    return _increment_counter(
        table_name,
        user_id,
        f"INSIGHTS_REFRESH#{hour_bucket}",
        "refreshCount",
        max_per_hour,
        ttl_epoch,
    )


def get_chat_session(table_name: str, user_id: str, session_id: str) -> dict[str, Any] | None:
    table = get_dynamodb_resource().Table(table_name)
    response = table.get_item(Key={"userId": user_id, "sessionId": session_id})
    item = response.get("Item")
    return serialize_dynamodb_item(item) if item else None


def save_chat_session(
    table_name: str,
    user_id: str,
    session_id: str,
    messages: list[dict[str, Any]],
    *,
    ttl_epoch: int,
    updated_at: str,
    max_messages: int = 10,
) -> dict[str, Any]:
    """Persist chat session trimmed safely to the last `max_messages` messages with 24h TTL."""
    trimmed = messages[-max_messages:]
    if len(trimmed) % 2 == 1 and trimmed[0].get("role") == "assistant" and len(trimmed) > 1:
        trimmed = trimmed[1:]

    item = {
        "userId": user_id,
        "sessionId": session_id,
        "messages": sanitize_for_dynamodb(trimmed),
        "updatedAt": updated_at,
        "ttl": int(ttl_epoch),
    }
    table = get_dynamodb_resource().Table(table_name)
    table.put_item(Item=item)
    return serialize_dynamodb_item(item)


def delete_chat_session(table_name: str, user_id: str, session_id: str) -> bool:
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.delete_item(
            Key={"userId": user_id, "sessionId": session_id},
            ConditionExpression="attribute_exists(userId) AND attribute_exists(sessionId)",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def query_user_insights(
    table_name: str,
    user_id: str,
    *,
    include_dismissed: bool = False,
) -> list[dict[str, Any]]:
    """Query caller's insights sorted newest/highest-severity first."""
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
    }
    while True:
        response = table.query(**query_kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    serialized = [serialize_dynamodb_item(item) for item in items]
    if not include_dismissed:
        serialized = [item for item in serialized if not bool(item.get("dismissed", False))]

    severity_rank = {"HIGH": 0, "WARNING": 1, "MEDIUM": 2, "INFO": 3}
    serialized.sort(
        key=lambda i: (
            severity_rank.get(str(i.get("severity") or "INFO").upper(), 4),
            str(i.get("createdAt") or ""),
        ),
        reverse=False,
    )
    return serialized


def upsert_insight_preserving_dismissed(
    table_name: str,
    user_id: str,
    insight_id: str,
    *,
    insight_type: str,
    severity: str,
    data: dict[str, Any],
    created_at: str,
) -> dict[str, Any]:
    """
    Idempotently write/refresh an insight while keeping `dismissed=True` untouched
    if the user has already dismissed this insightId.
    """
    table = get_dynamodb_resource().Table(table_name)
    response = table.update_item(
        Key={"userId": user_id, "insightId": insight_id},
        UpdateExpression=(
            "SET #type = :type, severity = :sev, #data = :data, updatedAt = :now, "
            "createdAt = if_not_exists(createdAt, :now), "
            "dismissed = if_not_exists(dismissed, :false)"
        ),
        ExpressionAttributeNames={
            "#type": "type",
            "#data": "data",
        },
        ExpressionAttributeValues={
            ":type": insight_type,
            ":sev": severity,
            ":data": sanitize_for_dynamodb(data),
            ":now": created_at,
            ":false": False,
        },
        ReturnValues="ALL_NEW",
    )
    return serialize_dynamodb_item(response["Attributes"])


def dismiss_user_insight(
    table_name: str,
    user_id: str,
    insight_id: str,
    dismissed_at: str,
) -> dict[str, Any] | None:
    """Mark an existing insight belonging to `user_id` as dismissed. Returns None if not found."""
    table = get_dynamodb_resource().Table(table_name)
    try:
        response = table.update_item(
            Key={"userId": user_id, "insightId": insight_id},
            UpdateExpression="SET dismissed = :true, dismissedAt = :now",
            ConditionExpression="attribute_exists(userId) AND attribute_exists(insightId)",
            ExpressionAttributeValues={":true": True, ":now": dismissed_at},
            ReturnValues="ALL_NEW",
        )
        return serialize_dynamodb_item(response["Attributes"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return None
        raise


def increment_daily_warranty_llm_counter(
    table_name: str,
    user_id: str,
    utc_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically increment the user's daily optional warranty-classification LLM counter."""
    return _increment_counter(
        table_name,
        user_id,
        f"WARRANTY_LLM#{utc_date_str}",
        "warrantyLlmCount",
        max_per_day,
        ttl_epoch,
    )


def default_alert_types() -> dict[str, bool]:
    return {alert_type: True for alert_type in DIGEST_ALERT_TYPES}


def _normalize_user_prefs(item: dict[str, Any]) -> dict[str, Any]:
    serialized = serialize_dynamodb_item(item)
    reminder_default = bool(serialized.get("reminderOptIn", True))
    serialized.setdefault("reminderOptIn", reminder_default)
    serialized.setdefault("monthlySummaryOptIn", True)
    serialized.setdefault("alertDigestOptIn", reminder_default)
    raw_types = serialized.get("alertTypes")
    merged_types = default_alert_types()
    if isinstance(raw_types, dict):
        for k in DIGEST_ALERT_TYPES:
            if k in raw_types:
                merged_types[k] = bool(raw_types[k])
    serialized["alertTypes"] = merged_types
    serialized.setdefault("lastEmailStatus", None)
    serialized.setdefault("lastEmailAt", None)
    return serialized


def get_user_prefs(table_name: str, user_id: str) -> dict[str, Any] | None:
    """Fetch a user's preference record normalized with Feature 7 defaults, or None."""
    table = get_dynamodb_resource().Table(table_name)
    resp = table.get_item(Key={"userId": user_id})
    item = resp.get("Item")
    return _normalize_user_prefs(item) if item else None


def scan_all_user_prefs(table_name: str) -> list[dict[str, Any]]:
    """Paginated scan of all UserPrefs rows for scheduled monthly summary / digest sweeps."""
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    scan_kwargs: dict[str, Any] = {}
    while True:
        resp = table.scan(**scan_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        scan_kwargs["ExclusiveStartKey"] = last_key
    return [_normalize_user_prefs(it) for it in items]


def ensure_user_prefs(
    table_name: str,
    user_id: str,
    *,
    email: str | None = None,
    now_iso: str,
) -> dict[str, Any]:
    """
    Idempotently create a UserPrefs record with opt-in defaults and populate
    `email` from JWT claims if missing or updated.
    """
    table = get_dynamodb_resource().Table(table_name)
    item: dict[str, Any] = {
        "userId": user_id,
        "email": email,
        "reminderOptIn": True,
        "monthlySummaryOptIn": True,
        "alertDigestOptIn": True,
        "alertTypes": default_alert_types(),
        "createdAt": now_iso,
        "updatedAt": now_iso,
    }
    try:
        table.put_item(
            Item=sanitize_for_dynamodb(item),
            ConditionExpression="attribute_not_exists(userId)",
        )
        return _normalize_user_prefs(item)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise

    existing = get_user_prefs(table_name, user_id)
    if existing is None:
        return _normalize_user_prefs(item)
    if email and existing.get("email") != email and not existing.get("email"):
        resp = table.update_item(
            Key={"userId": user_id},
            UpdateExpression="SET email = :email, updatedAt = :now",
            ExpressionAttributeValues={":email": email, ":now": now_iso},
            ReturnValues="ALL_NEW",
        )
        return _normalize_user_prefs(resp["Attributes"])
    return existing


def update_user_prefs(
    table_name: str,
    user_id: str,
    *,
    reminder_opt_in: bool | None = None,
    monthly_summary_opt_in: bool | None = None,
    alert_digest_opt_in: bool | None = None,
    alert_types: dict[str, bool] | None = None,
    email: str | None = None,
    now_iso: str,
) -> dict[str, Any]:
    """Update notification preferences cleanly (email only comes from JWT claims)."""
    table = get_dynamodb_resource().Table(table_name)
    set_parts = ["updatedAt = :now", "createdAt = if_not_exists(createdAt, :now)"]
    values: dict[str, Any] = {":now": now_iso}
    if reminder_opt_in is not None:
        set_parts.append("reminderOptIn = :ropt")
        values[":ropt"] = bool(reminder_opt_in)
    if monthly_summary_opt_in is not None:
        set_parts.append("monthlySummaryOptIn = :mopt")
        values[":mopt"] = bool(monthly_summary_opt_in)
    if alert_digest_opt_in is not None:
        set_parts.append("alertDigestOptIn = :aopt")
        values[":aopt"] = bool(alert_digest_opt_in)
        if reminder_opt_in is None:
            set_parts.append("reminderOptIn = :ropt_sync")
            values[":ropt_sync"] = bool(alert_digest_opt_in)
    if alert_types is not None:
        set_parts.append("alertTypes = :atypes")
        values[":atypes"] = {k: bool(alert_types[k]) for k in DIGEST_ALERT_TYPES if k in alert_types}
    if email:
        set_parts.append("email = :email")
        values[":email"] = email

    resp = table.update_item(
        Key={"userId": user_id},
        UpdateExpression="SET " + ", ".join(set_parts),
        ExpressionAttributeValues=values,
        ReturnValues="ALL_NEW",
    )
    return _normalize_user_prefs(resp["Attributes"])


def record_user_email_status(
    table_name: str,
    user_id: str,
    *,
    status: str,
    sent_at: str,
    last_digest_date: str | None = None,
) -> None:
    """Audit last SES outcome (`SENT`, `SES_REJECTED`, etc.) on UserPrefs."""
    table = get_dynamodb_resource().Table(table_name)
    expr = "SET lastEmailStatus = :st, lastEmailAt = :at, updatedAt = :at"
    vals: dict[str, Any] = {":st": status, ":at": sent_at}
    if last_digest_date:
        expr += ", lastDigestDate = :ldd"
        vals[":ldd"] = last_digest_date
    table.update_item(
        Key={"userId": user_id},
        UpdateExpression=expr,
        ExpressionAttributeValues=vals,
    )


def put_warranty_item_if_not_exists(table_name: str, item: dict[str, Any]) -> bool:
    """Idempotently persist a WarrantyItems record (returns False if already created)."""
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.put_item(
            Item=sanitize_for_dynamodb(item),
            ConditionExpression="attribute_not_exists(warrantyId)",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def get_warranty_item(
    table_name: str,
    user_id: str,
    warranty_id: str,
    *,
    raw: bool = False,
) -> dict[str, Any] | None:
    """Fetch a single WarrantyItem owned by `user_id`."""
    table = get_dynamodb_resource().Table(table_name)
    resp = table.get_item(Key={"userId": user_id, "warrantyId": warranty_id})
    item = resp.get("Item")
    if not item:
        return None
    return item if raw else serialize_dynamodb_item(item)


def query_warranty_items_by_user(
    table_name: str,
    user_id: str,
    *,
    status: str | None = None,
    expense_id: str | None = None,
) -> list[dict[str, Any]]:
    """Query all WarrantyItems for `user_id`, sorted by expiresOn ascending (nulls last)."""
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
    }
    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    serialized = [serialize_dynamodb_item(it) for it in items]
    if status:
        target_st = status.strip().upper()
        serialized = [it for it in serialized if str(it.get("status") or "").upper() == target_st]
    if expense_id:
        serialized = [it for it in serialized if it.get("expenseId") == expense_id]

    serialized.sort(
        key=lambda it: (
            0 if it.get("expiresOn") else 1,
            str(it.get("expiresOn") or "9999-12-31"),
            str(it.get("createdAt") or ""),
        )
    )
    return serialized


def query_warranty_items_by_expiry(
    table_name: str,
    *,
    max_expires_on: str,
    status: str = "ACTIVE",
) -> list[dict[str, Any]]:
    """
    Query the ByExpiry GSI for items in `status` expiring on or before `max_expires_on`.
    Note: `status` as hash key concentrates ACTIVE items on one partition; acceptable at small/medium scale.
    """
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "IndexName": "ByExpiry",
        "KeyConditionExpression": Key("status").eq(status) & Key("expiresOn").lte(max_expires_on),
    }
    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key
    return [serialize_dynamodb_item(it) for it in items]


def update_warranty_item_optimistic(
    table_name: str,
    user_id: str,
    warranty_id: str,
    expected_version: int,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Update WarrantyItem fields using optimistic locking on `version`."""
    table = get_dynamodb_resource().Table(table_name)
    sanitized = sanitize_for_dynamodb(updates)

    set_parts: list[str] = ["version = :next_version"]
    remove_parts: list[str] = []
    expr_names: dict[str, str] = {}
    expr_values: dict[str, Any] = {
        ":expected_version": expected_version,
        ":next_version": expected_version + 1,
    }

    idx = 0
    for attr_name, attr_val in sanitized.items():
        if attr_name in ("userId", "warrantyId", "version"):
            continue
        idx += 1
        name_ph = f"#wk{idx}"
        val_ph = f":wv{idx}"
        if attr_name == "expiresOn" and (attr_val is None or attr_val == ""):
            # Omit/remove expiresOn when None so ByExpiry GSI never sees NULL keys.
            expr_names[name_ph] = attr_name
            remove_parts.append(name_ph)
            continue
        expr_names[name_ph] = attr_name
        expr_values[val_ph] = attr_val
        set_parts.append(f"{name_ph} = {val_ph}")

    update_expr = "SET " + ", ".join(set_parts)
    if remove_parts:
        update_expr += " REMOVE " + ", ".join(remove_parts)

    try:
        resp = table.update_item(
            Key={"userId": user_id, "warrantyId": warranty_id},
            UpdateExpression=update_expr,
            ConditionExpression="attribute_exists(warrantyId) AND (#cur_ver = :expected_version OR attribute_not_exists(#cur_ver))",
            ExpressionAttributeNames={**expr_names, "#cur_ver": "version"},
            ExpressionAttributeValues=expr_values,
            ReturnValues="ALL_NEW",
        )
        return serialize_dynamodb_item(resp["Attributes"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise ConflictError("Warranty item was modified concurrently.") from exc
        raise


def delete_warranty_item(table_name: str, user_id: str, warranty_id: str) -> bool:
    """Delete a WarrantyItem owned by `user_id`."""
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.delete_item(
            Key={"userId": user_id, "warrantyId": warranty_id},
            ConditionExpression="attribute_exists(userId) AND attribute_exists(warrantyId)",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def transition_warranty_expired(
    table_name: str,
    user_id: str,
    warranty_id: str,
    now_iso: str,
) -> bool:
    """Idempotently transition an ACTIVE WarrantyItem to EXPIRED."""
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.update_item(
            Key={"userId": user_id, "warrantyId": warranty_id},
            UpdateExpression="SET #st = :expired, updatedAt = :now",
            ConditionExpression="attribute_exists(warrantyId) AND #st = :active",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={":expired": "EXPIRED", ":active": "ACTIVE", ":now": now_iso},
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def record_warranty_reminder_sent(
    table_name: str,
    user_id: str,
    warranty_id: str,
    stage: str,
    now_iso: str,
    *,
    email_status: str | None = None,
) -> None:
    """Record idempotent reminder stage timestamp and optional email delivery status."""
    table = get_dynamodb_resource().Table(table_name)
    # Initialize map cleanly if needed, then set nested stage key in two safe steps or if_not_exists.
    table.update_item(
        Key={"userId": user_id, "warrantyId": warranty_id},
        UpdateExpression="SET remindersSent = if_not_exists(remindersSent, :empty), updatedAt = :now",
        ExpressionAttributeValues={":empty": {}, ":now": now_iso},
    )
    set_expr = "SET remindersSent.#stage = :now, updatedAt = :now"
    vals: dict[str, Any] = {":now": now_iso}
    if email_status is not None:
        set_expr += ", emailStatus = :emailStatus"
        vals[":emailStatus"] = email_status
    table.update_item(
        Key={"userId": user_id, "warrantyId": warranty_id},
        UpdateExpression=set_expr,
        ExpressionAttributeNames={"#stage": stage},
        ExpressionAttributeValues=vals,
    )


def transact_update_expenses(
    table_name: str,
    user_id: str,
    *,
    first_expense_id: str,
    first_expected_version: int | None,
    first_updates: dict[str, Any],
    second_expense_id: str,
    second_expected_version: int | None,
    second_updates: dict[str, Any],
) -> None:
    """
    Atomically update two Expenses items for `user_id` with optimistic version checks.
    Raises ConflictError if either item fails its version condition.
    """
    serializer = TypeSerializer()
    client = boto3.client("dynamodb")

    def _build_update(
        exp_id: str,
        expected_ver: int | None,
        updates: dict[str, Any],
        prefix: str,
    ) -> dict[str, Any]:
        sanitized = sanitize_for_dynamodb(updates)
        set_parts: list[str] = ["#ver = :next_ver"]
        remove_parts: list[str] = []
        names: dict[str, str] = {"#ver": "version"}
        if expected_ver is None:
            condition = "attribute_exists(expenseId) AND attribute_not_exists(#ver)"
            values: dict[str, Any] = {
                ":next_ver": serializer.serialize(2),
            }
        else:
            condition = "attribute_exists(expenseId) AND #ver = :exp_ver"
            values = {
                ":exp_ver": serializer.serialize(expected_ver),
                ":next_ver": serializer.serialize(expected_ver + 1),
            }
        idx = 0
        for attr, val in sanitized.items():
            if attr in ("userId", "expenseId", "version"):
                continue
            idx += 1
            n_ph = f"#{prefix}k{idx}"
            v_ph = f":{prefix}v{idx}"
            if val is None and attr in ("linkedExpenseId", "invoiceDate", "vendorKey", "dupHash"):
                names[n_ph] = attr
                remove_parts.append(n_ph)
                continue
            names[n_ph] = attr
            values[v_ph] = serializer.serialize(val)
            set_parts.append(f"{n_ph} = {v_ph}")

        expr = "SET " + ", ".join(set_parts)
        if remove_parts:
            expr += " REMOVE " + ", ".join(remove_parts)
        return {
            "Update": {
                "TableName": table_name,
                "Key": {
                    "userId": serializer.serialize(user_id),
                    "expenseId": serializer.serialize(exp_id),
                },
                "UpdateExpression": expr,
                "ConditionExpression": condition,
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": values,
            }
        }

    transact_items = [
        _build_update(first_expense_id, first_expected_version, first_updates, "a"),
        _build_update(second_expense_id, second_expected_version, second_updates, "b"),
    ]
    try:
        client.transact_write_items(TransactItems=transact_items)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "TransactionCanceledException":
            raise ConflictError("One or both expenses were modified concurrently.") from exc
        raise


# ---------------------------------------------------------------------------
# Feature 6: PriceItems and PriceObservations persistence helpers
# ---------------------------------------------------------------------------


def get_price_item(
    table_name: str,
    user_id: str,
    item_key: str,
    *,
    raw: bool = False,
) -> dict[str, Any] | None:
    """Fetch a single PriceItems record for `user_id`."""
    table = get_dynamodb_resource().Table(table_name)
    resp = table.get_item(Key={"userId": user_id, "itemKey": item_key})
    item = resp.get("Item")
    if not item:
        return None
    return item if raw else serialize_dynamodb_item(item)


def query_price_items_by_user(
    table_name: str,
    user_id: str,
    *,
    raw: bool = False,
) -> list[dict[str, Any]]:
    """Paginated query of all PriceItems owned by `user_id`."""
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(user_id)}
    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key
    return items if raw else [serialize_dynamodb_item(it) for it in items]


def upsert_price_item(
    table_name: str,
    item: dict[str, Any],
) -> None:
    """Persist or update a PriceItems summary record."""
    table = get_dynamodb_resource().Table(table_name)
    table.put_item(Item=sanitize_for_dynamodb(item))


def delete_price_item(table_name: str, user_id: str, item_key: str) -> None:
    """Delete a PriceItems summary record owned by `user_id`."""
    table = get_dynamodb_resource().Table(table_name)
    table.delete_item(Key={"userId": user_id, "itemKey": item_key})


def update_price_item_fields(
    table_name: str,
    user_id: str,
    item_key: str,
    updates: dict[str, Any],
) -> dict[str, Any] | None:
    """Update PriceItems editable metadata (`ignored`, `displayName`) if owned by caller."""
    table = get_dynamodb_resource().Table(table_name)
    set_parts: list[str] = ["updatedAt = :now", "version = if_not_exists(version, :zero) + :one"]
    names: dict[str, str] = {}
    values: dict[str, Any] = {
        ":now": updates.get("updatedAt"),
        ":zero": 0,
        ":one": 1,
    }
    if "ignored" in updates:
        set_parts.append("ignored = :ign")
        values[":ign"] = bool(updates["ignored"])
    if "displayName" in updates:
        set_parts.append("displayName = :dn")
        values[":dn"] = str(updates["displayName"])
        set_parts.append("customDisplayName = :cdn")
        values[":cdn"] = True

    try:
        kwargs: dict[str, Any] = {
            "Key": {"userId": user_id, "itemKey": item_key},
            "UpdateExpression": "SET " + ", ".join(set_parts),
            "ConditionExpression": "attribute_exists(itemKey)",
            "ExpressionAttributeValues": values,
            "ReturnValues": "ALL_NEW",
        }
        if names:
            kwargs["ExpressionAttributeNames"] = names
        resp = table.update_item(**kwargs)
        return serialize_dynamodb_item(resp["Attributes"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return None
        raise


def query_price_observations_for_item(
    table_name: str,
    user_id: str,
    item_key: str,
    *,
    raw: bool = False,
) -> list[dict[str, Any]]:
    """Query all PriceObservations for one `itemKey` using obsKey prefix (`itemKey#`)."""
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id)
        & Key("obsKey").begins_with(f"{item_key}#"),
    }
    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key
    return items if raw else [serialize_dynamodb_item(it) for it in items]


def query_price_observations_by_user(
    table_name: str,
    user_id: str,
    *,
    raw: bool = False,
) -> list[dict[str, Any]]:
    """Paginated query of all PriceObservations owned by `user_id`."""
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(user_id)}
    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key
    return items if raw else [serialize_dynamodb_item(it) for it in items]


def query_price_observations_for_expense(
    table_name: str,
    user_id: str,
    expense_id: str,
    *,
    raw: bool = False,
) -> list[dict[str, Any]]:
    """Query existing PriceObservations for `(userId, expenseId)` via ByExpenseId GSI."""
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "IndexName": "ByExpenseId",
        "KeyConditionExpression": Key("userId").eq(user_id) & Key("expenseId").eq(expense_id),
    }
    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key
    return items if raw else [serialize_dynamodb_item(it) for it in items]


def batch_write_price_observations(
    table_name: str,
    *,
    put_items: list[dict[str, Any]] | None = None,
    delete_keys: list[dict[str, str]] | None = None,
) -> int:
    """
    Execute BatchWriteItem in groups of 25 with exponential backoff retry for UnprocessedItems.
    Returns total write requests successfully submitted.
    """
    requests: list[dict[str, Any]] = []
    seen_deletes: set[tuple[str, str]] = set()
    for key in delete_keys or []:
        uid = str(key.get("userId") or "")
        okey = str(key.get("obsKey") or "")
        if not uid or not okey or (uid, okey) in seen_deletes:
            continue
        seen_deletes.add((uid, okey))
        requests.append({"DeleteRequest": {"Key": {"userId": uid, "obsKey": okey}}})

    for item in put_items or []:
        sanitized = sanitize_for_dynamodb(item)
        requests.append({"PutRequest": {"Item": sanitized}})

    if not requests:
        return 0

    resource = get_dynamodb_resource()
    processed = 0
    for start in range(0, len(requests), 25):
        chunk = requests[start : start + 25]
        pending: dict[str, list[dict[str, Any]]] = {table_name: chunk}
        for attempt in range(6):
            resp = resource.batch_write_item(RequestItems=pending)
            unprocessed = resp.get("UnprocessedItems") or {}
            if not unprocessed.get(table_name):
                break
            pending = {table_name: list(unprocessed[table_name])}
            if attempt < 5:
                time.sleep(random.uniform(0.05, 0.2 * (2**attempt)))
        else:
            remaining = len(pending.get(table_name, []))
            raise RuntimeError(f"Failed to batch write {remaining} unprocessed price observation(s).")
        processed += len(chunk)
    return processed


# ---------------------------------------------------------------------------
# Feature 7: Insights notifiedAt tracking & MonthlySummaries persistence
# ---------------------------------------------------------------------------


def mark_insights_notified(
    table_name: str,
    user_id: str,
    insight_ids: list[str],
    notified_at: str,
) -> int:
    """Record `notifiedAt` on each included insight so digests never repeat the same alert."""
    if not insight_ids:
        return 0
    table = get_dynamodb_resource().Table(table_name)
    count = 0
    for iid in dict.fromkeys(str(x) for x in insight_ids if x):
        try:
            table.update_item(
                Key={"userId": user_id, "insightId": iid},
                UpdateExpression="SET notifiedAt = if_not_exists(notifiedAt, :at), updatedAt = :at",
                ConditionExpression="attribute_exists(insightId)",
                ExpressionAttributeValues={":at": notified_at},
            )
            count += 1
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
    return count


def get_monthly_summary(
    table_name: str,
    user_id: str,
    month: str,
) -> dict[str, Any] | None:
    """Fetch a stored MonthlySummaries record for `(userId, month)`."""
    table = get_dynamodb_resource().Table(table_name)
    resp = table.get_item(Key={"userId": user_id, "month": month})
    item = resp.get("Item")
    return serialize_dynamodb_item(item) if item else None


def query_monthly_summaries_by_user(
    table_name: str,
    user_id: str,
) -> list[dict[str, Any]]:
    """Query all MonthlySummaries stored for `user_id`, sorted newest month first."""
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
        "ScanIndexForward": False,
    }
    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key
    return [serialize_dynamodb_item(it) for it in items]


def put_monthly_summary_if_not_exists(
    table_name: str,
    summary_item: dict[str, Any],
) -> bool:
    """Idempotently store a MonthlySummaries record without overwriting an existing one."""
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.put_item(
            Item=sanitize_for_dynamodb(summary_item),
            ConditionExpression="attribute_not_exists(#m)",
            ExpressionAttributeNames={"#m": "month"},
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def upsert_monthly_summary(
    table_name: str,
    summary_item: dict[str, Any],
) -> None:
    """Store or refresh a MonthlySummaries record while preserving existing `emailSentAt`."""
    table = get_dynamodb_resource().Table(table_name)
    existing = get_monthly_summary(
        table_name,
        str(summary_item["userId"]),
        str(summary_item["month"]),
    )
    payload = dict(summary_item)
    if existing and existing.get("emailSentAt") and "emailSentAt" not in payload:
        payload["emailSentAt"] = existing["emailSentAt"]
    if existing and existing.get("emailStatus") and "emailStatus" not in payload:
        payload["emailStatus"] = existing["emailStatus"]
    table.put_item(Item=sanitize_for_dynamodb(payload))


def claim_monthly_summary_email_send(
    table_name: str,
    user_id: str,
    month: str,
    sent_at: str,
) -> bool:
    """
    Atomically claim the scheduled monthly email send for `(userId, month)` using
    `attribute_not_exists(emailSentAt)` so concurrent/duplicate scheduler runs send once.
    """
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.update_item(
            Key={"userId": user_id, "month": month},
            UpdateExpression="SET emailSentAt = :at, emailStatus = :claiming, updatedAt = :at",
            ConditionExpression="attribute_exists(#m) AND attribute_not_exists(emailSentAt)",
            ExpressionAttributeNames={"#m": "month"},
            ExpressionAttributeValues={":at": sent_at, ":claiming": "SENDING"},
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def record_monthly_summary_email_outcome(
    table_name: str,
    user_id: str,
    month: str,
    *,
    email_status: str,
    sent_at: str,
) -> None:
    """Record SES delivery status on the MonthlySummaries item."""
    table = get_dynamodb_resource().Table(table_name)
    table.update_item(
        Key={"userId": user_id, "month": month},
        UpdateExpression="SET emailStatus = :st, lastEmailAt = :at, updatedAt = :at",
        ExpressionAttributeValues={":st": email_status, ":at": sent_at},
    )


# ---------------------------------------------------------------------------
# Feature 8: ReceiptHashes deduplication, batch status & preprocess metadata
# ---------------------------------------------------------------------------


def claim_receipt_hash(
    table_name: str,
    user_id: str,
    sha256_hex: str,
    receipt_id: str,
    created_at: str,
    *,
    force: bool = False,
) -> tuple[bool, str | None]:
    """
    Atomically claim `sha256_hex` for `(userId, receiptId)` using `attribute_not_exists(sha256)`.
    Returns `(True, None)` if claimed cleanly, or `(False, existingReceiptId)` on duplicate.
    When `force=True`, writes under `{sha256}#force#{receiptId}` so forced re-uploads persist cleanly.
    """
    table = get_dynamodb_resource().Table(table_name)
    sk_value = f"{sha256_hex}#force#{receipt_id}" if force else sha256_hex
    item = {
        "userId": user_id,
        "sha256": sk_value,
        "rawSha256": sha256_hex,
        "receiptId": receipt_id,
        "forced": bool(force),
        "createdAt": created_at,
    }
    try:
        table.put_item(
            Item=sanitize_for_dynamodb(item),
            ConditionExpression="attribute_not_exists(sha256)",
        )
        return True, None
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise

    existing = table.get_item(Key={"userId": user_id, "sha256": sha256_hex}).get("Item")
    return False, (str(existing.get("receiptId")) if existing else None)


def batch_get_receipts(
    table_name: str,
    user_id: str,
    receipt_ids: list[str],
) -> dict[str, dict[str, Any]]:
    """
    Fetch Receipts items owned by `user_id` for `receipt_ids` via BatchGetItem
    (retries UnprocessedKeys). Unknown or foreign IDs are omitted.
    """
    if not receipt_ids:
        return {}
    resource = get_dynamodb_resource()
    results_by_id: dict[str, dict[str, Any]] = {}
    unique_ids = list(dict.fromkeys(rid for rid in receipt_ids if rid))
    for start in range(0, len(unique_ids), 100):
        chunk = unique_ids[start : start + 100]
        request_items: dict[str, Any] = {
            table_name: {"Keys": [{"userId": user_id, "receiptId": rid} for rid in chunk]}
        }
        for attempt in range(5):
            response = resource.batch_get_item(RequestItems=request_items)
            for item in (response.get("Responses") or {}).get(table_name, []):
                rid = item.get("receiptId")
                if rid:
                    results_by_id[str(rid)] = serialize_dynamodb_item(item)
            unprocessed = response.get("UnprocessedKeys") or {}
            if not unprocessed.get(table_name):
                break
            request_items = unprocessed
            if attempt < 4:
                time.sleep(random.uniform(0.05, 0.2 * (2**attempt)))
        else:
            raise RuntimeError("Failed to read all UnprocessedKeys during batch_get_receipts.")
    return results_by_id


def update_receipt_preprocess_metadata(
    table_name: str,
    user_id: str,
    receipt_id: str,
    *,
    preprocess_applied: bool,
    original_size: int | None = None,
    preprocessed_size: int | None = None,
    preprocess_reason: str | None = None,
) -> None:
    """Record preprocessing status and byte sizes on the Receipts item."""
    table = get_dynamodb_resource().Table(table_name)
    set_parts = ["preprocessApplied = :pa"]
    values: dict[str, Any] = {":pa": bool(preprocess_applied)}
    if original_size is not None:
        set_parts.append("originalBytes = :ob")
        values[":ob"] = int(original_size)
    if preprocessed_size is not None:
        set_parts.append("preprocessedBytes = :pb")
        values[":pb"] = int(preprocessed_size)
    if preprocess_reason:
        set_parts.append("preprocessReason = :pr")
        values[":pr"] = str(preprocess_reason)[:120]
    table.update_item(
        Key={"userId": user_id, "receiptId": receipt_id},
        UpdateExpression="SET " + ", ".join(set_parts),
        ExpressionAttributeValues=values,
    )


# ---------------------------------------------------------------------------
# Feature 9: ExpenseDrafts persistence & transactional confirm helpers
# ---------------------------------------------------------------------------


def _is_draft_alive(item: dict[str, Any] | None, now_epoch: int | None = None) -> bool:
    if not item:
        return False
    now_ts = int(now_epoch if now_epoch is not None else time.time())
    ttl_val = item.get("ttl")
    if ttl_val is not None:
        try:
            if int(ttl_val) <= now_ts:
                return False
        except (TypeError, ValueError):
            pass
    return True


def query_user_drafts(
    table_name: str,
    user_id: str,
    *,
    now_epoch: int | None = None,
) -> list[dict[str, Any]]:
    """Query caller's open drafts, filtering out expired items whose DynamoDB TTL deletion is delayed."""
    table = get_dynamodb_resource().Table(table_name)
    now_ts = int(now_epoch if now_epoch is not None else time.time())
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(user_id)}
    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    live = [serialize_dynamodb_item(it) for it in items if _is_draft_alive(it, now_ts)]
    live.sort(key=lambda d: str(d.get("createdAt") or ""), reverse=True)
    return live


def get_expense_draft(
    table_name: str,
    user_id: str,
    draft_id: str,
    *,
    now_epoch: int | None = None,
) -> dict[str, Any] | None:
    """Fetch an unexpired draft owned by `user_id`."""
    table = get_dynamodb_resource().Table(table_name)
    resp = table.get_item(Key={"userId": user_id, "draftId": draft_id})
    item = resp.get("Item")
    if not _is_draft_alive(item, now_epoch):
        return None
    return serialize_dynamodb_item(item)


def put_expense_draft(
    table_name: str,
    draft_item: dict[str, Any],
    *,
    max_open_drafts: int = 10,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """Persist a new ExpenseDraft if caller has fewer than `max_open_drafts` live drafts."""
    user_id = str(draft_item["userId"])
    existing = query_user_drafts(table_name, user_id, now_epoch=now_epoch)
    if len(existing) >= max_open_drafts:
        raise ValueError(
            f"Maximum of {max_open_drafts} open drafts reached. Please confirm or discard older drafts first."
        )
    table = get_dynamodb_resource().Table(table_name)
    sanitized = sanitize_for_dynamodb(draft_item)
    table.put_item(
        Item=sanitized,
        ConditionExpression="attribute_not_exists(draftId)",
    )
    return serialize_dynamodb_item(sanitized)


def update_expense_draft(
    table_name: str,
    user_id: str,
    draft_id: str,
    fields: dict[str, Any],
    *,
    now_iso: str,
    now_epoch: int | None = None,
) -> dict[str, Any] | None:
    """Update fields on an existing unexpired draft owned by `user_id`."""
    current = get_expense_draft(table_name, user_id, draft_id, now_epoch=now_epoch)
    if not current:
        return None
    merged_fields = {**dict(current.get("fields") or {}), **fields}
    sanitized_fields = sanitize_for_dynamodb(merged_fields)
    now_ts = int(now_epoch if now_epoch is not None else time.time())
    table = get_dynamodb_resource().Table(table_name)
    try:
        resp = table.update_item(
            Key={"userId": user_id, "draftId": draft_id},
            UpdateExpression="SET #f = :f, updatedAt = :now",
            ConditionExpression="attribute_exists(draftId) AND #ttl > :now_ts",
            ExpressionAttributeNames={"#ttl": "ttl", "#f": "fields"},
            ExpressionAttributeValues={
                ":f": sanitized_fields,
                ":now": now_iso,
                ":now_ts": now_ts,
            },
            ReturnValues="ALL_NEW",
        )
        return serialize_dynamodb_item(resp["Attributes"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return None
        raise


def delete_expense_draft(table_name: str, user_id: str, draft_id: str) -> bool:
    """Delete a draft owned by `user_id` (returns False if missing)."""
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.delete_item(
            Key={"userId": user_id, "draftId": draft_id},
            ConditionExpression="attribute_exists(draftId)",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def transact_confirm_draft_to_expense(
    *,
    drafts_table: str,
    expenses_table: str,
    user_id: str,
    draft_id: str,
    expense_item: dict[str, Any],
    now_epoch: int | None = None,
) -> tuple[bool, dict[str, Any] | None]:
    """
    Atomically write confirmed Expense (`expenseId = draftId`) and delete the draft via TransactWriteItems.
    Returns `(created, expense_dict)` cleanly; on TransactionCanceledException checks if already confirmed.
    """
    serializer = TypeSerializer()
    client = boto3.client("dynamodb")
    now_ts = int(now_epoch if now_epoch is not None else time.time())
    sanitized_exp = sanitize_for_dynamodb(expense_item)
    ddb_item = {k: serializer.serialize(v) for k, v in sanitized_exp.items()}

    try:
        client.transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": expenses_table,
                        "Item": ddb_item,
                        "ConditionExpression": "attribute_not_exists(expenseId)",
                    }
                },
                {
                    "Delete": {
                        "TableName": drafts_table,
                        "Key": {
                            "userId": serializer.serialize(user_id),
                            "draftId": serializer.serialize(draft_id),
                        },
                        "ConditionExpression": "attribute_exists(draftId) AND #ttl > :now_ts",
                        "ExpressionAttributeNames": {"#ttl": "ttl"},
                        "ExpressionAttributeValues": {":now_ts": serializer.serialize(now_ts)},
                    }
                },
            ]
        )
        return True, serialize_dynamodb_item(sanitized_exp)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
            raise
        existing = get_expense_by_id(expenses_table, user_id, draft_id)
        if existing:
            return False, existing
        raise ConflictError("Draft could not be confirmed concurrently (expired or modified).") from exc


# ---------------------------------------------------------------------------
# Feature 10 Part A: ExportJobs async tracking & daily pack/export counters
# ---------------------------------------------------------------------------


def increment_daily_pack_counter(
    table_name: str,
    user_id: str,
    utc_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically increment the user's daily Accountant Pack generation counter."""
    return _increment_counter(
        table_name,
        user_id,
        f"PACK#{utc_date_str}",
        "packCount",
        max_per_day,
        ttl_epoch,
    )


def increment_daily_data_export_counter(
    table_name: str,
    user_id: str,
    utc_date_str: str,
    max_per_day: int,
    ttl_epoch: int,
) -> bool:
    """Atomically increment the user's daily privacy DATA_EXPORT counter."""
    return _increment_counter(
        table_name,
        user_id,
        f"DATA_EXPORT#{utc_date_str}",
        "dataExportCount",
        max_per_day,
        ttl_epoch,
    )


def _is_job_timed_out(
    job: dict[str, Any],
    *,
    timeout_seconds: int = 900,
    now: datetime | None = None,
) -> bool:
    if str(job.get("status") or "").upper() != "RUNNING":
        return False
    ref_iso = str(job.get("startedAt") or job.get("updatedAt") or job.get("createdAt") or "").strip()
    if not ref_iso:
        return False
    try:
        started_dt = datetime.fromisoformat(ref_iso.replace("Z", "+00:00"))
        if started_dt.tzinfo is None:
            started_dt = started_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    ref_now = now or datetime.now(timezone.utc)
    return (ref_now - started_dt).total_seconds() > timeout_seconds


def create_export_job(table_name: str, job_item: dict[str, Any]) -> dict[str, Any]:
    """Persist a new QUEUED ExportJobs item cleanly."""
    table = get_dynamodb_resource().Table(table_name)
    sanitized = sanitize_for_dynamodb(job_item)
    table.put_item(
        Item=sanitized,
        ConditionExpression="attribute_not_exists(jobId)",
    )
    return serialize_dynamodb_item(sanitized)


def list_user_export_jobs(
    table_name: str,
    user_id: str,
    *,
    job_type: str | None = None,
) -> list[dict[str, Any]]:
    """Paginated query of ExportJobs belonging strictly to `user_id`."""
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(user_id)}
    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key
    serialized = [serialize_dynamodb_item(it) for it in items]
    if job_type:
        target = job_type.strip().upper()
        serialized = [it for it in serialized if str(it.get("type") or "").upper() == target]
    serialized.sort(key=lambda j: str(j.get("createdAt") or ""), reverse=True)
    return serialized


def fail_export_job(
    table_name: str,
    user_id: str,
    job_id: str,
    *,
    error_code: str,
    step: str,
    now_iso: str,
) -> dict[str, Any] | None:
    """Mark an ExportJobs record FAILED with a redacted error code (never sensitive text)."""
    table = get_dynamodb_resource().Table(table_name)
    try:
        resp = table.update_item(
            Key={"userId": user_id, "jobId": job_id},
            UpdateExpression=(
                "SET #st = :failed, errorCode = :code, step = :step, "
                "updatedAt = :now, completedAt = :now"
            ),
            ConditionExpression="attribute_exists(jobId)",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":failed": "FAILED",
                ":code": str(error_code)[:64],
                ":step": str(step)[:160],
                ":now": now_iso,
            },
            ReturnValues="ALL_NEW",
        )
        return serialize_dynamodb_item(resp["Attributes"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return None
        raise


def get_export_job(
    table_name: str,
    user_id: str,
    job_id: str,
    *,
    timeout_seconds: int = 900,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """
    Fetch one ExportJobs record owned by `user_id`.
    Stale RUNNING jobs older than `timeout_seconds` are marked FAILED (code TIMEOUT).
    """
    table = get_dynamodb_resource().Table(table_name)
    resp = table.get_item(Key={"userId": user_id, "jobId": job_id})
    raw = resp.get("Item")
    if not raw:
        return None
    job = serialize_dynamodb_item(raw)
    if _is_job_timed_out(job, timeout_seconds=timeout_seconds, now=now):
        now_iso = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        updated = fail_export_job(
            table_name,
            user_id,
            job_id,
            error_code="TIMEOUT",
            step="Job exceeded worker timeout",
            now_iso=now_iso,
        )
        if updated:
            return updated
    return job


def find_active_job_for_user(
    table_name: str,
    user_id: str,
    job_type: str,
    *,
    timeout_seconds: int = 900,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """
    Return an active QUEUED or non-stale RUNNING job of `job_type` for `user_id`, if any.
    Stale RUNNING jobs are marked FAILED (TIMEOUT) rather than blocking new jobs.
    """
    ref_now = now or datetime.now(timezone.utc)
    now_iso = ref_now.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    for job in list_user_export_jobs(table_name, user_id, job_type=job_type):
        st = str(job.get("status") or "").upper()
        if st == "QUEUED":
            return job
        if st == "RUNNING":
            if _is_job_timed_out(job, timeout_seconds=timeout_seconds, now=ref_now):
                fail_export_job(
                    table_name,
                    user_id,
                    str(job["jobId"]),
                    error_code="TIMEOUT",
                    step="Previous job exceeded worker timeout",
                    now_iso=now_iso,
                )
                continue
            return job
    return None


def claim_export_job_execution(
    table_name: str,
    user_id: str,
    job_id: str,
    *,
    now_iso: str,
    step: str = "Starting job",
) -> dict[str, Any] | None:
    """
    Atomically claim a QUEUED job into RUNNING so duplicate async Lambda events
    do not execute the same job twice. Returns updated job or None if not QUEUED.
    """
    table = get_dynamodb_resource().Table(table_name)
    try:
        resp = table.update_item(
            Key={"userId": user_id, "jobId": job_id},
            UpdateExpression=(
                "SET #st = :running, startedAt = if_not_exists(startedAt, :now), "
                "updatedAt = :now, progress = :prog, step = :step"
            ),
            ConditionExpression="attribute_exists(jobId) AND #st = :queued",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":running": "RUNNING",
                ":queued": "QUEUED",
                ":now": now_iso,
                ":prog": 5,
                ":step": str(step)[:160],
            },
            ReturnValues="ALL_NEW",
        )
        return serialize_dynamodb_item(resp["Attributes"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return None
        raise


def update_export_job_progress(
    table_name: str,
    user_id: str,
    job_id: str,
    *,
    progress: int,
    step: str,
    now_iso: str,
    extra_attrs: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Update job progress (0-100), step label, and optional non-sensitive checkpoint metadata."""
    table = get_dynamodb_resource().Table(table_name)
    clamped = max(0, min(100, int(progress)))
    set_parts = ["progress = :prog", "step = :step", "updatedAt = :now"]
    values: dict[str, Any] = {
        ":prog": clamped,
        ":step": str(step)[:160],
        ":now": now_iso,
    }
    if extra_attrs:
        for idx, (k, v) in enumerate(extra_attrs.items()):
            ph = f":extra_{idx}"
            set_parts.append(f"{k} = {ph}")
            values[ph] = sanitize_for_dynamodb(v)
    resp = table.update_item(
        Key={"userId": user_id, "jobId": job_id},
        UpdateExpression="SET " + ", ".join(set_parts),
        ConditionExpression="attribute_exists(jobId)",
        ExpressionAttributeValues=values,
        ReturnValues="ALL_NEW",
    )
    return serialize_dynamodb_item(resp["Attributes"])


def complete_export_job(
    table_name: str,
    user_id: str,
    job_id: str,
    *,
    now_iso: str,
    step: str = "Completed",
    result_key: str | None = None,
    result_file_name: str | None = None,
    counts: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Mark an ExportJobs item DONE with result S3 key and counts only (zero sensitive text)."""
    table = get_dynamodb_resource().Table(table_name)
    set_parts = [
        "#st = :done",
        "progress = :prog",
        "step = :step",
        "updatedAt = :now",
        "completedAt = :now",
    ]
    values: dict[str, Any] = {
        ":done": "DONE",
        ":prog": 100,
        ":step": str(step)[:160],
        ":now": now_iso,
    }
    if result_key is not None:
        set_parts.append("resultKey = :rk")
        values[":rk"] = result_key
    if result_file_name is not None:
        set_parts.append("resultFileName = :rfn")
        values[":rfn"] = result_file_name
    if counts is not None:
        set_parts.append("counts = :cnt")
        values[":cnt"] = sanitize_for_dynamodb(counts)

    resp = table.update_item(
        Key={"userId": user_id, "jobId": job_id},
        UpdateExpression="SET " + ", ".join(set_parts),
        ConditionExpression="attribute_exists(jobId)",
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues=values,
        ReturnValues="ALL_NEW",
    )
    return serialize_dynamodb_item(resp["Attributes"])


# ---------------------------------------------------------------------------
# Feature 10 Part B: Subscriptions CRUD & refresh rate limit
# ---------------------------------------------------------------------------


def increment_subscriptions_refresh_counter(
    table_name: str,
    user_id: str,
    utc_hour_str: str,
    *,
    max_per_hour: int = 10,
    ttl_epoch: int,
) -> bool:
    """Atomically increment per-hour /subscriptions/refresh counter."""
    return _increment_counter(
        table_name,
        user_id,
        f"SUBS_REFRESH#{utc_hour_str}",
        "subsRefreshCount",
        max_per_hour,
        ttl_epoch,
    )


def query_user_subscriptions(
    table_name: str,
    user_id: str,
    *,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Paginated query of all Subscriptions belonging strictly to `user_id`."""
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(user_id)}
    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    serialized = [serialize_dynamodb_item(it) for it in items]
    if status:
        target = status.strip().upper()
        serialized = [s for s in serialized if str(s.get("status") or "").upper() == target]
    serialized.sort(
        key=lambda s: (
            0 if str(s.get("status") or "").upper() == "ACTIVE" else 1,
            str(s.get("nextExpectedDate") or "9999-12-31"),
            str(s.get("displayName") or "").lower(),
        )
    )
    return serialized


def get_subscription(
    table_name: str,
    user_id: str,
    subscription_id: str,
) -> dict[str, Any] | None:
    table = get_dynamodb_resource().Table(table_name)
    resp = table.get_item(Key={"userId": user_id, "subscriptionId": subscription_id})
    item = resp.get("Item")
    return serialize_dynamodb_item(item) if item else None


def upsert_subscription(table_name: str, sub_item: dict[str, Any]) -> dict[str, Any]:
    """Create or update a Subscription record safely preserving userId & incremented version."""
    table = get_dynamodb_resource().Table(table_name)
    sanitized = sanitize_for_dynamodb(sub_item)
    sanitized.setdefault("version", 1)
    table.put_item(Item=sanitized)
    return serialize_dynamodb_item(sanitized)


def update_subscription_optimistic(
    table_name: str,
    user_id: str,
    subscription_id: str,
    updates: dict[str, Any],
    *,
    expected_version: int,
) -> dict[str, Any] | None:
    """Update user-editable Subscription fields using optimistic locking (`version`)."""
    table = get_dynamodb_resource().Table(table_name)
    set_clauses = ["version = :next_v", "userEdited = :true"]
    names: dict[str, str] = {}
    values: dict[str, Any] = {
        ":expected_v": int(expected_version),
        ":next_v": int(expected_version) + 1,
        ":true": True,
    }
    for idx, (k, v) in enumerate(updates.items()):
        if k == "status":
            names["#st"] = "status"
            attr_expr = "#st"
        else:
            attr_expr = k
        ph = f":u_{idx}"
        set_clauses.append(f"{attr_expr} = {ph}")
        values[ph] = sanitize_for_dynamodb(v)

    update_kwargs: dict[str, Any] = {
        "Key": {"userId": user_id, "subscriptionId": subscription_id},
        "UpdateExpression": "SET " + ", ".join(set_clauses),
        "ConditionExpression": "attribute_exists(subscriptionId) AND version = :expected_v",
        "ExpressionAttributeValues": values,
        "ReturnValues": "ALL_NEW",
    }
    if names:
        update_kwargs["ExpressionAttributeNames"] = names

    try:
        resp = table.update_item(**update_kwargs)
        return serialize_dynamodb_item(resp["Attributes"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            existing = get_subscription(table_name, user_id, subscription_id)
            if existing is None:
                return None
            raise ConflictError("Subscription was updated concurrently. Please reload and retry.") from exc
        raise


def delete_subscription(table_name: str, user_id: str, subscription_id: str) -> bool:
    table = get_dynamodb_resource().Table(table_name)
    try:
        table.delete_item(
            Key={"userId": user_id, "subscriptionId": subscription_id},
            ConditionExpression="attribute_exists(subscriptionId)",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


# ---------------------------------------------------------------------------
# Feature 10 Part C: Privacy Data Export & Account Deletion helpers
# ---------------------------------------------------------------------------


def set_user_deletion_in_progress(
    table_name: str,
    user_id: str,
    *,
    in_progress: bool,
    now_iso: str,
    job_id: str | None = None,
) -> None:
    """Set deletionInProgress flag on UserPrefs so all writes refuse with 423 ACCOUNT_DELETING."""
    table = get_dynamodb_resource().Table(table_name)
    set_parts = [
        "deletionInProgress = :flag",
        "updatedAt = :now",
        "createdAt = if_not_exists(createdAt, :now)",
    ]
    values: dict[str, Any] = {
        ":flag": bool(in_progress),
        ":now": now_iso,
    }
    if job_id is not None:
        set_parts.append("deletionJobId = :jid")
        values[":jid"] = job_id
    table.update_item(
        Key={"userId": user_id},
        UpdateExpression="SET " + ", ".join(set_parts),
        ExpressionAttributeValues=values,
    )


def is_user_deletion_in_progress(table_name: str, user_id: str) -> bool:
    """Return True if UserPrefs.deletionInProgress is set for `user_id`."""
    if not table_name or not user_id:
        return False
    table = get_dynamodb_resource().Table(table_name)
    try:
        resp = table.get_item(
            Key={"userId": user_id},
            ProjectionExpression="userId, deletionInProgress",
        )
        item = resp.get("Item")
        return bool(item and item.get("deletionInProgress") is True)
    except ClientError:
        return False


def export_user_table_items(
    table_name: str,
    user_id: str,
    *,
    sort_key_name: str = "",
) -> list[dict[str, Any]]:
    """
    Paginated query of all items strictly matching `userId == user_id`, serialized with Decimals as strings
    and sorted deterministically by sort key.
    """
    table = get_dynamodb_resource().Table(table_name)
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(user_id)}
    while True:
        resp = table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    serialized = [serialize_dynamodb_item(it) for it in items]
    if sort_key_name:
        serialized.sort(key=lambda r: str(r.get(sort_key_name) or ""))
    return serialized


def delete_user_table_items_batched(
    table_name: str,
    user_id: str,
    *,
    sort_key_name: str = "",
    exclude_sk_value: str | None = None,
) -> int:
    """
    Paginated query + BatchWriteItem delete (chunks of 25 with exponential backoff on UnprocessedItems)
    strictly scoped to `Key('userId').eq(user_id)`. Returns number of deleted records.
    """
    table = get_dynamodb_resource().Table(table_name)
    keys_to_delete: list[dict[str, Any]] = []

    if sort_key_name:
        query_kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("userId").eq(user_id),
            "ProjectionExpression": "userId, #sk",
            "ExpressionAttributeNames": {"#sk": sort_key_name},
        }
        while True:
            resp = table.query(**query_kwargs)
            for it in resp.get("Items", []):
                sk_val = it.get(sort_key_name)
                if sk_val is None:
                    continue
                if exclude_sk_value is not None and str(sk_val) == exclude_sk_value:
                    continue
                keys_to_delete.append({"userId": user_id, sort_key_name: sk_val})
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                break
            query_kwargs["ExclusiveStartKey"] = last_key
    else:
        resp = table.get_item(Key={"userId": user_id}, ProjectionExpression="userId")
        if resp.get("Item"):
            keys_to_delete.append({"userId": user_id})

    if not keys_to_delete:
        return 0

    resource = get_dynamodb_resource()
    deleted_count = 0

    for i in range(0, len(keys_to_delete), 25):
        chunk = keys_to_delete[i : i + 25]
        unprocessed = [{"DeleteRequest": {"Key": key_map}} for key_map in chunk]
        attempt = 0
        while unprocessed and attempt < 5:
            resp = resource.batch_write_item(RequestItems={table_name: unprocessed})
            remaining = (resp.get("UnprocessedItems") or {}).get(table_name, [])
            deleted_count += len(unprocessed) - len(remaining)
            unprocessed = list(remaining)
            if unprocessed:
                time.sleep(min(2.0, (0.1 * (2**attempt)) + random.uniform(0.0, 0.08)))
            attempt += 1
        if unprocessed:
            raise RuntimeError(f"Unprocessed DynamoDB delete items remained for {table_name}.")

    return deleted_count


def delete_user_s3_prefix_all_versions(
    s3_client: Any,
    bucket: str,
    prefix: str,
) -> int:
    """
    Delete all objects AND object versions/delete-markers under `prefix` in batches of 1000.
    Returns count of deleted keys/versions.
    """
    deleted = 0
    # 1. List and delete all object versions / delete markers (handles suspended versioning too)
    try:
        paginator = s3_client.get_paginator("list_object_versions")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            batch: list[dict[str, Any]] = []
            for v in page.get("Versions", []):
                entry: dict[str, Any] = {"Key": v["Key"]}
                if v.get("VersionId") is not None:
                    entry["VersionId"] = v["VersionId"]
                batch.append(entry)
            for dm in page.get("DeleteMarkers", []):
                entry = {"Key": dm["Key"]}
                if dm.get("VersionId") is not None:
                    entry["VersionId"] = dm["VersionId"]
                batch.append(entry)
            for i in range(0, len(batch), 1000):
                chunk = batch[i : i + 1000]
                if chunk:
                    s3_client.delete_objects(Bucket=bucket, Delete={"Objects": chunk, "Quiet": True})
                    deleted += len(chunk)
    except ClientError:
        pass

    # 2. Fallback/verify via list_objects_v2 in case any unversioned/current keys remain
    paginator2 = s3_client.get_paginator("list_objects_v2")
    for page in paginator2.paginate(Bucket=bucket, Prefix=prefix):
        objs = [{"Key": o["Key"]} for o in page.get("Contents", []) if o.get("Key")]
        for i in range(0, len(objs), 1000):
            chunk = objs[i : i + 1000]
            if chunk:
                s3_client.delete_objects(Bucket=bucket, Delete={"Objects": chunk, "Quiet": True})
                deleted += len(chunk)

    return deleted
