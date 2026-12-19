"""Lambda handler for async export/privacy job APIs: POST /exports/accountant-pack and GET /jobs/{jobId}."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

import boto3
from botocore.config import Config

from config import (
    DEFAULT_JOB_TIMEOUT_SECONDS,
    DEFAULT_JOB_TTL_DAYS,
    EXPORT_PRESIGN_EXPIRY_SECONDS,
    EXPORTS_PREFIX,
    get_data_exports_per_user_per_day,
    get_export_jobs_table_name,
    get_export_max_receipts,
    get_expenses_table_name,
    get_jobs_worker_function_name,
    get_packs_per_user_per_day,
    get_receipts_bucket,
    get_usage_counters_table_name,
    get_user_prefs_table_name,
)
from db import (
    create_export_job,
    find_active_job_for_user,
    get_export_job,
    increment_daily_data_export_counter,
    increment_daily_pack_counter,
    query_expenses_by_date_range,
    set_user_deletion_in_progress,
)
from export_workbook import filter_for_export_status
from pack_builder import parse_accountant_pack_params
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


def _get_lambda_client() -> Any:
    return boto3.client("lambda")


def _get_s3_client() -> Any:
    return boto3.client("s3", config=Config(signature_version="s3v4"))


def _handle_create_accountant_pack(
    user_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    raw_body = event.get("body")
    if raw_body is not None and raw_body != "":
        try:
            payload = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))
    else:
        payload = {}

    try:
        from_date, to_date, status_filter, include_images = parse_accountant_pack_params(payload)
    except ValueError as exc:
        return error_response(400, "INVALID_PARAMETERS", str(exc))

    jobs_table = get_export_jobs_table_name()
    active = find_active_job_for_user(
        jobs_table,
        user_id,
        "ACCOUNTANT_PACK",
        timeout_seconds=DEFAULT_JOB_TIMEOUT_SECONDS,
    )
    if active:
        return json_response(
            409,
            {
                "error": {
                    "code": "JOB_ALREADY_RUNNING",
                    "message": "An Accountant Pack job is already queued or running for your account.",
                    "jobId": active.get("jobId"),
                }
            },
        )

    max_receipts = get_export_max_receipts()
    index_rows = query_expenses_by_date_range(
        get_expenses_table_name(),
        user_id,
        from_date,
        to_date,
        raw=True,
    )
    matched_rows, _, _ = filter_for_export_status(index_rows, status_filter)
    if len(matched_rows) > max_receipts:
        return error_response(
            400,
            "EXPORT_LIMIT_EXCEEDED",
            (
                f"Accountant Pack matches {len(matched_rows)} receipts, exceeding the "
                f"{max_receipts}-receipt limit. Please narrow your date range."
            ),
        )

    utc_now = datetime.now(timezone.utc)
    ttl_counter = int((utc_now + timedelta(days=7)).timestamp())
    allowed = increment_daily_pack_counter(
        get_usage_counters_table_name(),
        user_id,
        utc_now.strftime("%Y-%m-%d"),
        max_per_day=get_packs_per_user_per_day(),
        ttl_epoch=ttl_counter,
    )
    if not allowed:
        return error_response(
            429,
            "PACK_LIMIT_REACHED",
            f"Daily Accountant Pack limit ({get_packs_per_user_per_day()}/day) reached. Try again tomorrow.",
        )

    job_id = str(uuid.uuid4())
    now_iso = utc_now_iso()
    ttl_epoch = int((utc_now + timedelta(days=DEFAULT_JOB_TTL_DAYS)).timestamp())
    job_item = {
        "userId": user_id,
        "jobId": job_id,
        "type": "ACCOUNTANT_PACK",
        "params": {
            "from": from_date,
            "to": to_date,
            "status": status_filter,
            "includeImages": include_images,
        },
        "status": "QUEUED",
        "progress": 0,
        "step": "Queued Accountant Pack build",
        "createdAt": now_iso,
        "updatedAt": now_iso,
        "ttl": ttl_epoch,
    }
    created = create_export_job(jobs_table, job_item)

    worker_payload = {
        "userId": user_id,
        "jobId": job_id,
        "type": "ACCOUNTANT_PACK",
    }
    _get_lambda_client().invoke(
        FunctionName=get_jobs_worker_function_name(),
        InvocationType="Event",
        Payload=json.dumps(worker_payload).encode("utf-8"),
    )

    logger.info(
        "Queued accountant pack job",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "jobId": job_id,
            "from": from_date,
            "to": to_date,
            "statusFilter": status_filter,
            "matchedCount": len(matched_rows),
        },
    )
    return json_response(202, {"job": created})


def _handle_get_job(
    user_id: str,
    raw_job_id: str,
    request_id: str | None,
) -> dict[str, Any]:
    job_id = unquote(raw_job_id).strip()
    if not job_id:
        return error_response(400, "INVALID_INPUT", "jobId is required.")

    job = get_export_job(
        get_export_jobs_table_name(),
        user_id,
        job_id,
        timeout_seconds=DEFAULT_JOB_TIMEOUT_SECONDS,
    )
    if not job:
        return error_response(404, "NOT_FOUND", "Job not found.")

    if str(job.get("status") or "").upper() == "DONE" and job.get("resultKey"):
        result_key = str(job["resultKey"])
        # Extra defense-in-depth prefix check before presigning
        expected_prefix = f"{EXPORTS_PREFIX}/{user_id}/"
        if result_key.startswith(expected_prefix):
            file_name = str(job.get("resultFileName") or f"export_{job_id[:8]}.zip")
            s3 = _get_s3_client()
            download_url = s3.generate_presigned_url(
                ClientMethod="get_object",
                Params={
                    "Bucket": get_receipts_bucket(),
                    "Key": result_key,
                    "ResponseContentDisposition": f'attachment; filename="{file_name}"',
                    "ResponseContentType": "application/zip",
                },
                ExpiresIn=EXPORT_PRESIGN_EXPIRY_SECONDS,
            )
            expires_at = (
                datetime.now(timezone.utc) + timedelta(seconds=EXPORT_PRESIGN_EXPIRY_SECONDS)
            ).isoformat().replace("+00:00", "Z")
            job["downloadUrl"] = download_url
            job["downloadExpiresAt"] = expires_at

    logger.info(
        "Retrieved job status",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "jobId": job_id,
            "jobType": job.get("type"),
            "status": job.get("status"),
        },
    )
    return json_response(200, {"job": job})


def _handle_start_data_export(user_id: str, request_id: str | None) -> dict[str, Any]:
    blocked = guard_not_deleting(user_id)
    if blocked:
        return blocked

    jobs_table = get_export_jobs_table_name()
    active = find_active_job_for_user(
        jobs_table,
        user_id,
        "DATA_EXPORT",
        timeout_seconds=DEFAULT_JOB_TIMEOUT_SECONDS,
    )
    if active:
        return json_response(
            409,
            {
                "error": {
                    "code": "JOB_ALREADY_RUNNING",
                    "message": "A personal data export job is already queued or running.",
                    "jobId": active.get("jobId"),
                }
            },
        )

    utc_now = datetime.now(timezone.utc)
    ttl_counter = int((utc_now + timedelta(days=7)).timestamp())
    max_exports = get_data_exports_per_user_per_day()
    allowed = increment_daily_data_export_counter(
        get_usage_counters_table_name(),
        user_id,
        utc_now.strftime("%Y-%m-%d"),
        max_per_day=max_exports,
        ttl_epoch=ttl_counter,
    )
    if not allowed:
        return error_response(
            429,
            "DATA_EXPORT_LIMIT_REACHED",
            f"Daily personal data export limit ({max_exports}/day) reached. Try again tomorrow.",
        )

    job_id = str(uuid.uuid4())
    now_iso = utc_now_iso()
    ttl_epoch = int((utc_now + timedelta(days=DEFAULT_JOB_TTL_DAYS)).timestamp())
    created = create_export_job(
        jobs_table,
        {
            "userId": user_id,
            "jobId": job_id,
            "type": "DATA_EXPORT",
            "params": {},
            "status": "QUEUED",
            "progress": 0,
            "step": "Queued personal data export",
            "createdAt": now_iso,
            "updatedAt": now_iso,
            "ttl": ttl_epoch,
        },
    )
    _get_lambda_client().invoke(
        FunctionName=get_jobs_worker_function_name(),
        InvocationType="Event",
        Payload=json.dumps({"userId": user_id, "jobId": job_id, "type": "DATA_EXPORT"}).encode("utf-8"),
    )
    logger.info(
        "Queued personal data export job",
        extra={"requestId": request_id, "userId": user_id, "jobId": job_id},
    )
    return json_response(202, {"job": created})


def _handle_start_data_delete(
    user_id: str,
    event: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    try:
        payload = parse_json_body(event)
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    if payload.get("confirm") != "DELETE MY DATA":
        return error_response(
            400,
            "INVALID_CONFIRMATION",
            "Confirmation phrase must match 'DELETE MY DATA' exactly.",
        )

    delete_account = bool(payload.get("deleteAccount", False))
    jobs_table = get_export_jobs_table_name()
    active = find_active_job_for_user(
        jobs_table,
        user_id,
        "DATA_DELETE",
        timeout_seconds=DEFAULT_JOB_TIMEOUT_SECONDS,
    )
    if active:
        return json_response(
            409,
            {
                "error": {
                    "code": "JOB_ALREADY_RUNNING",
                    "message": "An account data deletion job is already in progress.",
                    "jobId": active.get("jobId"),
                }
            },
        )

    job_id = str(uuid.uuid4())
    now_iso = utc_now_iso()
    utc_now = datetime.now(timezone.utc)
    ttl_epoch = int((utc_now + timedelta(days=DEFAULT_JOB_TTL_DAYS)).timestamp())

    # Lock all write endpoints & pipeline writes immediately before starting deletion
    set_user_deletion_in_progress(
        get_user_prefs_table_name(),
        user_id,
        in_progress=True,
        now_iso=now_iso,
        job_id=job_id,
    )

    created = create_export_job(
        jobs_table,
        {
            "userId": user_id,
            "jobId": job_id,
            "type": "DATA_DELETE",
            "params": {"deleteAccount": delete_account},
            "status": "QUEUED",
            "progress": 0,
            "step": "Queued data deletion (write lock enabled)",
            "completedTables": [],
            "tableCounts": {},
            "createdAt": now_iso,
            "updatedAt": now_iso,
            "ttl": ttl_epoch,
        },
    )
    _get_lambda_client().invoke(
        FunctionName=get_jobs_worker_function_name(),
        InvocationType="Event",
        Payload=json.dumps({"userId": user_id, "jobId": job_id, "type": "DATA_DELETE"}).encode("utf-8"),
    )
    logger.info(
        "Queued account data deletion job",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "jobId": job_id,
            "deleteAccount": delete_account,
        },
    )
    return json_response(202, {"job": created})


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Route POST /exports/accountant-pack, GET /jobs/{jobId}, GET /me/data-export, and DELETE /me/data."""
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
    path_params = event.get("pathParameters") or {}
    norm_path = raw_path.rstrip("/")

    if method == "POST" and norm_path.endswith("/exports/accountant-pack"):
        blocked = guard_not_deleting(user_id)
        if blocked:
            return blocked
        return _handle_create_accountant_pack(user_id, event, request_id)
    if method == "GET" and norm_path.endswith("/me/data-export"):
        return _handle_start_data_export(user_id, request_id)
    if method == "DELETE" and norm_path.endswith("/me/data"):
        return _handle_start_data_delete(user_id, event, request_id)
    if method == "GET" and "/jobs/" in raw_path:
        job_id = path_params.get("jobId") or path_params.get("id") or norm_path.rsplit("/", 1)[-1]
        return _handle_get_job(user_id, str(job_id), request_id)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported method or route.")
