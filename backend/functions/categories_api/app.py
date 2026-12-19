"""Lambda handler for /categories and /rules endpoints."""

from __future__ import annotations

from typing import Any
from urllib.parse import unquote

from config import (
    get_categories_table_name,
    get_corrections_table_name,
    get_expenses_table_name,
)
from db import (
    ConflictError,
    create_user_category,
    delete_user_category,
    delete_user_rule,
    ensure_user_categories,
    query_expenses_using_category,
    query_user_rules,
    reassign_category_on_expenses,
)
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

logger = get_logger(__name__)


def _handle_get_categories(user_id: str, request_id: str | None) -> dict[str, Any]:
    categories = ensure_user_categories(
        get_categories_table_name(),
        user_id,
        utc_now_iso(),
    )
    logger.info(
        "Listed categories",
        extra={"requestId": request_id, "userId": user_id, "count": len(categories)},
    )
    return json_response(200, {"categories": categories})


def _handle_create_category(
    user_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        payload = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    raw_name = payload.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        return error_response(400, "INVALID_CATEGORY_NAME", "name must be a non-empty string.")
    name = " ".join(raw_name.split())
    if len(name) > 60 or name == "__UNCATEGORISED__":
        return error_response(400, "INVALID_CATEGORY_NAME", "Category name is invalid or exceeds 60 characters.")

    categories_table = get_categories_table_name()
    now = utc_now_iso()
    ensure_user_categories(categories_table, user_id, now)

    try:
        created = create_user_category(categories_table, user_id, name, now)
    except ConflictError as exc:
        return error_response(409, "CATEGORY_EXISTS", str(exc))

    logger.info(
        "Created custom category",
        extra={"requestId": request_id, "userId": user_id, "category": name},
    )
    return json_response(201, {"category": created})


def _handle_delete_category(
    user_id: str,
    raw_name: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    name = unquote(raw_name).strip()
    if not name:
        return error_response(400, "INVALID_REQUEST", "Category name is required.")

    categories_table = get_categories_table_name()
    now = utc_now_iso()
    categories = ensure_user_categories(categories_table, user_id, now)
    by_name = {c["categoryName"]: c for c in categories}

    target = by_name.get(name)
    if not target:
        return error_response(404, "NOT_FOUND", "Category not found.")
    if target.get("isDefault"):
        return error_response(400, "CANNOT_DELETE_DEFAULT", "Default categories cannot be deleted.")

    reassign_to = (event.get("queryStringParameters") or {}).get("reassignTo")
    if not reassign_to and event.get("body"):
        try:
            body = parse_json_body(event)
            reassign_to = body.get("reassignTo")
        except ValueError:
            return error_response(400, "INVALID_JSON", "Invalid JSON body.")

    expenses_table = get_expenses_table_name()
    using_items = query_expenses_using_category(expenses_table, user_id, name)

    if using_items:
        if not isinstance(reassign_to, str) or not reassign_to.strip():
            return error_response(
                400,
                "CATEGORY_IN_USE",
                f"Category '{name}' is used by {len(using_items)} expense(s). Provide 'reassignTo' to delete it.",
            )
        reassign_to = reassign_to.strip()
        if reassign_to == name or reassign_to not in by_name:
            return error_response(
                400,
                "INVALID_REASSIGN_CATEGORY",
                f"reassignTo '{reassign_to}' must be another existing category.",
            )
        reassign_category_on_expenses(
            expenses_table,
            user_id,
            [str(item["expenseId"]) for item in using_items],
            reassign_to,
            now,
        )

    delete_user_category(categories_table, user_id, name)
    logger.info(
        "Deleted custom category",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "category": name,
            "reassignedCount": len(using_items),
        },
    )
    return json_response(200, {"deleted": name, "reassignedCount": len(using_items)})


def _handle_list_rules(user_id: str, request_id: str | None) -> dict[str, Any]:
    rules = query_user_rules(get_corrections_table_name(), user_id)
    logger.info(
        "Listed vendor rules",
        extra={"requestId": request_id, "userId": user_id, "count": len(rules)},
    )
    return json_response(200, {"rules": rules})


def _handle_delete_rule(
    user_id: str,
    raw_vendor_key: str,
    request_id: str | None,
) -> dict[str, Any]:
    vendor_key = unquote(raw_vendor_key).strip()
    if not vendor_key:
        return error_response(400, "INVALID_REQUEST", "vendorKey is required.")

    deleted = delete_user_rule(get_corrections_table_name(), user_id, vendor_key)
    if not deleted:
        return error_response(404, "NOT_FOUND", "Rule not found.")

    logger.info(
        "Deleted vendor rule",
        extra={"requestId": request_id, "userId": user_id, "vendorKey": vendor_key},
    )
    return json_response(200, {"deleted": vendor_key})


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Route /categories and /rules endpoints."""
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

    if raw_path.startswith("/categories"):
        if method == "GET":
            return _handle_get_categories(user_id, request_id)
        if method == "POST":
            return _handle_create_category(user_id, event, request_id)
        if method == "DELETE" and path_params.get("name"):
            return _handle_delete_category(user_id, path_params["name"], event, request_id)

    if raw_path.startswith("/rules"):
        if method == "GET":
            return _handle_list_rules(user_id, request_id)
        if method == "DELETE" and path_params.get("vendorKey"):
            return _handle_delete_rule(user_id, path_params["vendorKey"], request_id)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported method or route.")
