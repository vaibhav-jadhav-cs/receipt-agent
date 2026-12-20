"""Lambda handler for GET /exports/preview and GET /exports (CSV / Excel accounting export)."""

from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from analytics import parse_iso_date, resolve_relative_period  # noqa: E402
from config import (  # noqa: E402
    EXPORT_PRESIGN_EXPIRY_SECONDS,
    EXPORTS_PREFIX,
    MAX_EXPORT_EXPENSES,
    get_expenses_table_name,
    get_receipts_bucket,
)
from ca_filing_workbook import build_ca_filing_xlsx_bytes  # noqa: E402
from db import batch_get_expenses, query_expenses_by_date_range  # noqa: E402
from exports_builder import (  # noqa: E402
    build_csv_bytes,
    build_export_preview,
    build_xlsx_bytes,
    filter_for_export_status,
    sanitize_filename_part,
)
from utils import (  # noqa: E402
    error_response,
    extract_request_id,
    extract_user_id,
    get_logger,
    json_response,
)

logger = get_logger(__name__)

_VALID_EXPORT_STATUSES = frozenset({"CONFIRMED", "ALL"})
_VALID_FORMATS = frozenset({"csv", "xlsx"})


def _get_s3_client() -> Any:
    return boto3.client("s3", config=Config(signature_version="s3v4"))


def _parse_export_params(
    params: dict[str, Any],
    *,
    require_format: bool,
) -> tuple[str, str, str, str | None]:
    raw_from = (params.get("from") or "").strip() or None
    raw_to = (params.get("to") or "").strip() or None

    if raw_from and raw_to:
        d_from = parse_iso_date(raw_from)
        d_to = parse_iso_date(raw_to)
        if d_to < d_from:
            raise ValueError("'to' date must be on or after 'from' date.")
        from_date, to_date = d_from.isoformat(), d_to.isoformat()
    elif not raw_from and not raw_to:
        period = resolve_relative_period("this month")
        from_date, to_date = period["from"], period["to"]
    else:
        raise ValueError("Both 'from' and 'to' query parameters are required together.")

    raw_status = (params.get("status") or "CONFIRMED").strip().upper()
    if raw_status not in _VALID_EXPORT_STATUSES:
        raise ValueError("status must be 'CONFIRMED' or 'ALL'.")

    fmt: str | None = None
    if require_format:
        raw_fmt = (params.get("format") or "").strip().lower()
        if raw_fmt not in _VALID_FORMATS:
            raise ValueError("format must be 'csv' or 'xlsx'.")
        fmt = raw_fmt

    return from_date, to_date, raw_status, fmt


def _load_matching_expenses(
    *,
    user_id: str,
    from_date: str,
    to_date: str,
    status_filter: str,
) -> tuple[list[dict[str, Any]], int, int]:
    """
    Query ByDate GSI for IDs and statuses, enforce the 5,000-expense cap before
    batch-fetching full items via BatchGetItem.
    """
    table_name = get_expenses_table_name()
    index_rows = query_expenses_by_date_range(
        table_name,
        user_id,
        from_date,
        to_date,
        raw=True,
    )
    matched_index_rows, excluded_needs_review, excluded_not_confirmed = filter_for_export_status(
        index_rows, status_filter
    )

    if len(matched_index_rows) > MAX_EXPORT_EXPENSES:
        raise OverflowError(
            f"Export matches {len(matched_index_rows)} expenses, exceeding the "
            f"{MAX_EXPORT_EXPENSES:,}-expense limit. Please narrow your date range."
        )

    matched_ids = [
        str(row["expenseId"]) for row in matched_index_rows if row.get("expenseId")
    ]
    full_items = batch_get_expenses(table_name, user_id, matched_ids, raw=True)
    return full_items, excluded_needs_review, excluded_not_confirmed


def _handle_preview(
    user_id: str,
    params: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        from_date, to_date, status_filter, _ = _parse_export_params(
            params, require_format=False
        )
    except ValueError as exc:
        return error_response(400, "INVALID_PARAMETERS", str(exc))

    try:
        items, excluded_needs_review, excluded_not_confirmed = _load_matching_expenses(
            user_id=user_id,
            from_date=from_date,
            to_date=to_date,
            status_filter=status_filter,
        )
    except OverflowError as exc:
        return error_response(400, "EXPORT_LIMIT_EXCEEDED", str(exc))

    preview = build_export_preview(
        items,
        from_date=from_date,
        to_date=to_date,
        status_filter=status_filter,
        excluded_needs_review_count=excluded_needs_review,
        excluded_not_confirmed_count=excluded_not_confirmed,
    )
    logger.info(
        "Generated export preview",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "from": from_date,
            "to": to_date,
            "statusFilter": status_filter,
            "expenseCount": preview["expenseCount"],
            "missingTaxBreakupCount": preview["missingTaxBreakupCount"],
        },
    )
    return json_response(200, preview)


def _handle_export(
    user_id: str,
    params: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        from_date, to_date, status_filter, fmt = _parse_export_params(
            params, require_format=True
        )
    except ValueError as exc:
        return error_response(400, "INVALID_PARAMETERS", str(exc))

    assert fmt is not None
    try:
        items, excluded_needs_review, excluded_not_confirmed = _load_matching_expenses(
            user_id=user_id,
            from_date=from_date,
            to_date=to_date,
            status_filter=status_filter,
        )
    except OverflowError as exc:
        return error_response(400, "EXPORT_LIMIT_EXCEEDED", str(exc))

    if fmt == "csv":
        content_bytes = build_csv_bytes(items)
        content_type = "text/csv; charset=utf-8"
    else:
        content_bytes = build_ca_filing_xlsx_bytes(
            items,
            from_date=from_date,
            to_date=to_date,
            status_filter=status_filter,
        )
        content_type = (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )

    safe_from = sanitize_filename_part(from_date)
    safe_to = sanitize_filename_part(to_date)
    download_filename = f"receipts_{safe_from}_{safe_to}.{fmt}"
    s3_key = f"{EXPORTS_PREFIX}/{user_id}/{uuid.uuid4()}.{fmt}"
    bucket = get_receipts_bucket()

    s3 = _get_s3_client()
    s3.put_object(
        Bucket=bucket,
        Key=s3_key,
        Body=content_bytes,
        ContentType=content_type,
    )
    download_url = s3.generate_presigned_url(
        ClientMethod="get_object",
        Params={
            "Bucket": bucket,
            "Key": s3_key,
            "ResponseContentDisposition": f'attachment; filename="{download_filename}"',
            "ResponseContentType": content_type,
        },
        ExpiresIn=EXPORT_PRESIGN_EXPIRY_SECONDS,
    )
    expires_at = (
        datetime.now(timezone.utc) + timedelta(seconds=EXPORT_PRESIGN_EXPIRY_SECONDS)
    ).isoformat().replace("+00:00", "Z")

    logger.info(
        "Generated accounting export",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "format": fmt,
            "from": from_date,
            "to": to_date,
            "statusFilter": status_filter,
            "expenseCount": len(items),
            "sizeBytes": len(content_bytes),
        },
    )
    return json_response(
        200,
        {
            "downloadUrl": download_url,
            "fileName": download_filename,
            "format": fmt,
            "expiresInSeconds": EXPORT_PRESIGN_EXPIRY_SECONDS,
            "expiresAt": expires_at,
            "expenseCount": len(items),
            "excludedNeedsReviewCount": excluded_needs_review,
            "excludedNotConfirmedCount": excluded_not_confirmed,
            "period": {"from": from_date, "to": to_date},
            "statusFilter": status_filter,
        },
    )


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Route GET /exports/preview and GET /exports."""
    request_id = extract_request_id(event)
    user_id = extract_user_id(event)
    if not user_id:
        logger.warning("Missing JWT sub claim", extra={"requestId": request_id})
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user claim.")

    method = (
        event.get("requestContext", {}).get("http", {}).get("method", "")
        or event.get("httpMethod", "")
    ).upper()
    raw_path = event.get("rawPath") or event.get("path") or ""
    params = event.get("queryStringParameters") or {}

    if method == "GET" and raw_path.endswith("/exports/preview"):
        return _handle_preview(user_id, params, request_id)
    if method == "GET" and raw_path.endswith("/exports"):
        return _handle_export(user_id, params, request_id)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported method or route.")
