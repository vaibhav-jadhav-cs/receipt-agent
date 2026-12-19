"""Lambda handler for Subscription Manager endpoints (/subscriptions, /subscriptions/summary, /subscriptions/refresh, /subscriptions/{id})."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

from analytics import ist_today, normalize_currency, parse_iso_date, to_decimal
from config import (
    ALLOWED_DRAFT_CURRENCIES,
    SUBSCRIPTION_CADENCES,
    SUBSCRIPTION_STATUSES,
    get_expenses_table_name,
    get_insights_table_name,
    get_subscription_cancel_grace_days,
    get_subscriptions_table_name,
    get_usage_counters_table_name,
)
from db import (
    ConflictError,
    delete_subscription,
    get_subscription,
    increment_subscriptions_refresh_counter,
    query_expenses_by_date_range,
    query_user_subscriptions,
    update_subscription_optimistic,
    upsert_insight_preserving_dismissed,
    upsert_subscription,
)
from editable_fields import ValidationError, parse_positive_money_2dp
from subscriptions import (
    compute_subscription_id,
    compute_subscriptions_summary,
    compute_yearly_cost,
    reconcile_user_subscriptions,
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
from vendor_key import normalize_vendor_key

logger = get_logger(__name__)

_MAX_SUB_REFRESH_PER_HOUR = 10


def _handle_list(user_id: str, event: dict[str, Any], request_id: str | None) -> dict[str, Any]:
    qp = event.get("queryStringParameters") or {}
    raw_status = str(qp.get("status") or "").strip().upper()
    if raw_status and raw_status not in SUBSCRIPTION_STATUSES:
        return error_response(
            400,
            "INVALID_STATUS",
            f"status must be one of {list(SUBSCRIPTION_STATUSES)}.",
        )
    subs = query_user_subscriptions(
        get_subscriptions_table_name(),
        user_id,
        status=raw_status or None,
    )
    logger.info(
        "Listed subscriptions",
        extra={"requestId": request_id, "userId": user_id, "count": len(subs)},
    )
    return json_response(200, {"subscriptions": subs, "count": len(subs)})


def _handle_summary(user_id: str, request_id: str | None) -> dict[str, Any]:
    subs = query_user_subscriptions(get_subscriptions_table_name(), user_id)
    summary = compute_subscriptions_summary(subs)
    logger.info(
        "Computed subscriptions summary",
        extra={"requestId": request_id, "userId": user_id, "activeCount": summary["activeCount"]},
    )
    return json_response(200, summary)


def _handle_create(user_id: str, event: dict[str, Any], request_id: str | None) -> dict[str, Any]:
    try:
        payload = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    display = " ".join(
        str(payload.get("displayName") or payload.get("vendorName") or "").strip().split()
    )[:120]
    if not display:
        return error_response(400, "MISSING_VENDOR", "displayName or vendorName is required.")

    cadence = str(payload.get("cadence") or "").strip().upper()
    if cadence not in SUBSCRIPTION_CADENCES:
        return error_response(
            400,
            "INVALID_CADENCE",
            f"cadence must be one of {list(SUBSCRIPTION_CADENCES)}.",
        )

    try:
        amount_dec = parse_positive_money_2dp(payload.get("typicalAmount"), "typicalAmount")
    except ValidationError as exc:
        return error_response(400, exc.code, exc.message)

    raw_next = str(payload.get("nextExpectedDate") or "").strip()
    if not raw_next:
        return error_response(400, "MISSING_DATE", "nextExpectedDate (yyyy-mm-dd) is required.")
    try:
        next_date = parse_iso_date(raw_next).isoformat()
    except ValueError as exc:
        return error_response(400, "INVALID_DATE", str(exc))

    cur = normalize_currency(payload.get("currency"))
    if cur not in ALLOWED_DRAFT_CURRENCIES:
        return error_response(400, "INVALID_CURRENCY", f"Unsupported currency '{cur}'.")

    vkey = normalize_vendor_key(display) or display.lower()
    sub_id = compute_subscription_id(vkey, cadence)
    subs_table = get_subscriptions_table_name()
    if get_subscription(subs_table, user_id, sub_id):
        return error_response(
            409,
            "SUBSCRIPTION_EXISTS",
            f"A {cadence.lower()} subscription for '{display}' already exists.",
        )

    now_iso = utc_now_iso()
    sub_item = {
        "userId": user_id,
        "subscriptionId": sub_id,
        "vendorKey": vkey,
        "displayName": display,
        "cadence": cadence,
        "typicalAmount": amount_dec,
        "currency": cur,
        "lastChargeDate": None,
        "nextExpectedDate": next_date,
        "occurrences": 0,
        "yearlyCost": compute_yearly_cost(amount_dec, cadence),
        "status": "ACTIVE",
        "cancelledOn": None,
        "source": "USER",
        "userEdited": True,
        "lastExpenseIds": [],
        "priceChangePct": None,
        "updatedAt": now_iso,
        "version": 1,
    }
    saved = upsert_subscription(subs_table, sub_item)
    logger.info(
        "Created manual subscription",
        extra={"requestId": request_id, "userId": user_id, "subscriptionId": sub_id, "cadence": cadence},
    )
    return json_response(201, {"subscription": saved})


def _handle_patch(
    user_id: str,
    raw_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    sub_id = unquote(raw_id).strip()
    if not sub_id:
        return error_response(400, "INVALID_INPUT", "subscriptionId is required.")

    try:
        payload = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    raw_ver = payload.get("version")
    if raw_ver is None or isinstance(raw_ver, bool):
        return error_response(400, "MISSING_VERSION", "version is required for optimistic locking.")
    try:
        expected_version = int(raw_ver)
    except (TypeError, ValueError):
        return error_response(400, "INVALID_VERSION", "version must be an integer.")

    subs_table = get_subscriptions_table_name()
    current = get_subscription(subs_table, user_id, sub_id)
    if not current:
        return error_response(404, "NOT_FOUND", "Subscription not found.")

    updates: dict[str, Any] = {"updatedAt": utc_now_iso()}

    if "status" in payload:
        st = str(payload["status"] or "").strip().upper()
        if st not in SUBSCRIPTION_STATUSES:
            return error_response(
                400,
                "INVALID_STATUS",
                f"status must be one of {list(SUBSCRIPTION_STATUSES)}.",
            )
        updates["status"] = st
        if st == "CANCELLED":
            raw_cancel = str(payload.get("cancelledOn") or "").strip()
            try:
                updates["cancelledOn"] = (
                    parse_iso_date(raw_cancel).isoformat() if raw_cancel else ist_today().isoformat()
                )
            except ValueError as exc:
                return error_response(400, "INVALID_DATE", str(exc))
        elif st == "ACTIVE" and "cancelledOn" not in payload:
            updates["cancelledOn"] = None

    if "cancelledOn" in payload and "cancelledOn" not in updates:
        raw_c = payload["cancelledOn"]
        if raw_c is None or str(raw_c).strip() == "":
            updates["cancelledOn"] = None
        else:
            try:
                updates["cancelledOn"] = parse_iso_date(str(raw_c)).isoformat()
            except ValueError as exc:
                return error_response(400, "INVALID_DATE", str(exc))

    eff_cadence = str(current.get("cadence") or "MONTHLY").upper()
    if "cadence" in payload:
        cad = str(payload["cadence"] or "").strip().upper()
        if cad not in SUBSCRIPTION_CADENCES:
            return error_response(
                400,
                "INVALID_CADENCE",
                f"cadence must be one of {list(SUBSCRIPTION_CADENCES)}.",
            )
        updates["cadence"] = cad
        eff_cadence = cad

    eff_amt = to_decimal(current.get("typicalAmount"))
    if "typicalAmount" in payload:
        try:
            eff_amt = parse_positive_money_2dp(payload["typicalAmount"], "typicalAmount")
        except ValidationError as exc:
            return error_response(400, exc.code, exc.message)
        updates["typicalAmount"] = eff_amt

    if ("typicalAmount" in updates or "cadence" in updates) and eff_amt is not None:
        updates["yearlyCost"] = compute_yearly_cost(eff_amt, eff_cadence)

    if "nextExpectedDate" in payload:
        raw_nd = payload["nextExpectedDate"]
        if raw_nd is None or str(raw_nd).strip() == "":
            updates["nextExpectedDate"] = None
        else:
            try:
                updates["nextExpectedDate"] = parse_iso_date(str(raw_nd)).isoformat()
            except ValueError as exc:
                return error_response(400, "INVALID_DATE", str(exc))

    if "displayName" in payload:
        dn = " ".join(str(payload["displayName"] or "").strip().split())[:120]
        if not dn:
            return error_response(400, "INVALID_INPUT", "displayName cannot be blank.")
        updates["displayName"] = dn

    try:
        updated = update_subscription_optimistic(
            subs_table,
            user_id,
            sub_id,
            updates,
            expected_version=expected_version,
        )
    except ConflictError as exc:
        return error_response(409, "VERSION_CONFLICT", str(exc))

    if not updated:
        return error_response(404, "NOT_FOUND", "Subscription not found.")

    logger.info(
        "Updated subscription",
        extra={"requestId": request_id, "userId": user_id, "subscriptionId": sub_id},
    )
    return json_response(200, {"subscription": updated})


def _handle_delete(user_id: str, raw_id: str, request_id: str | None) -> dict[str, Any]:
    sub_id = unquote(raw_id).strip()
    if not sub_id:
        return error_response(400, "INVALID_INPUT", "subscriptionId is required.")
    deleted = delete_subscription(get_subscriptions_table_name(), user_id, sub_id)
    if not deleted:
        return error_response(404, "NOT_FOUND", "Subscription not found.")
    logger.info(
        "Deleted subscription",
        extra={"requestId": request_id, "userId": user_id, "subscriptionId": sub_id},
    )
    return json_response(200, {"deleted": True, "subscriptionId": sub_id})


def _handle_refresh(user_id: str, request_id: str | None) -> dict[str, Any]:
    utc_now = datetime.now(timezone.utc)
    ttl_epoch = int((utc_now + timedelta(days=2)).timestamp())
    allowed = increment_subscriptions_refresh_counter(
        get_usage_counters_table_name(),
        user_id,
        utc_now.strftime("%Y-%m-%dT%H"),
        max_per_hour=_MAX_SUB_REFRESH_PER_HOUR,
        ttl_epoch=ttl_epoch,
    )
    if not allowed:
        return error_response(
            429,
            "RATE_LIMIT_EXCEEDED",
            "Subscription refresh rate limit reached (max 10 per hour). Please wait before refreshing again.",
        )

    subs_table = get_subscriptions_table_name()
    expenses = query_expenses_by_date_range(get_expenses_table_name(), user_id, raw=True)
    existing_subs = query_user_subscriptions(subs_table, user_id)
    now_iso = utc_now_iso()
    upserted_subs, sub_insights = reconcile_user_subscriptions(
        raw_expenses=expenses,
        existing_subscriptions=existing_subs,
        now_iso=now_iso,
        cancel_grace_days=get_subscription_cancel_grace_days(),
    )

    for sub in upserted_subs:
        sub["userId"] = user_id
        upsert_subscription(subs_table, sub)

    insights_tbl = get_insights_table_name()
    for ins in sub_insights:
        upsert_insight_preserving_dismissed(
            insights_tbl,
            user_id,
            ins["insightId"],
            insight_type=ins["type"],
            severity=ins["severity"],
            data=ins["data"],
            created_at=now_iso,
        )

    refreshed = query_user_subscriptions(subs_table, user_id)
    summary = compute_subscriptions_summary(refreshed)
    logger.info(
        "Refreshed user subscriptions",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "subscriptionCount": len(refreshed),
            "insightsCreated": len(sub_insights),
        },
    )
    return json_response(
        200,
        {
            "subscriptions": refreshed,
            "summary": summary,
            "insightsUpserted": len(sub_insights),
        },
    )


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Route /subscriptions CRUD, summary, and refresh endpoints."""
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
    sub_id = path_params.get("id") or ""

    norm_path = raw_path.rstrip("/")
    if method == "GET" and norm_path.endswith("/subscriptions/summary"):
        return _handle_summary(user_id, request_id)
    if method == "POST" and norm_path.endswith("/subscriptions/refresh"):
        return _handle_refresh(user_id, request_id)
    if method == "GET" and norm_path.endswith("/subscriptions"):
        return _handle_list(user_id, event, request_id)
    if method == "POST" and norm_path.endswith("/subscriptions"):
        return _handle_create(user_id, event, request_id)
    if method == "PATCH" and "/subscriptions/" in raw_path and sub_id:
        return _handle_patch(user_id, sub_id, event, request_id)
    if method == "DELETE" and "/subscriptions/" in raw_path and sub_id:
        return _handle_delete(user_id, sub_id, request_id)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported method or route.")
