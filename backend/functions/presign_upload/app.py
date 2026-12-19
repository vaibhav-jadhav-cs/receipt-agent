"""Lambda handler for POST /receipts/presign (with SHA-256 deduplication and rate/daily guards)."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import boto3
from botocore.config import Config

from config import (
    PRESIGN_EXPIRY_SECONDS,
    ReceiptStatus,
    get_max_uploads_per_user_per_day,
    get_presign_rate_per_minute,
    get_receipt_hashes_table_name,
    get_receipts_bucket,
    get_receipts_table_name,
)
from db import (
    claim_receipt_hash,
    create_receipt_record,
    increment_daily_upload_counter,
    increment_presign_minute_rate,
)
from models import (
    ReceiptRecord,
    ValidationError,
    build_receipt_s3_key,
    validate_presign_request,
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


def _get_s3_client() -> Any:
    return boto3.client("s3", config=Config(signature_version="s3v4"))


def _rate_limit_response(code: str, message: str, retry_after_seconds: int) -> dict[str, Any]:
    resp = error_response(429, code, message)
    resp["headers"]["Retry-After"] = str(retry_after_seconds)
    return resp


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Validate upload request, enforce rate/daily/hash guards, create Receipts item, return presigned PUT URL."""
    request_id = extract_request_id(event)
    user_id = extract_user_id(event)
    if not user_id:
        logger.warning("Missing JWT sub claim", extra={"requestId": request_id})
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user claim.")

    blocked = guard_not_deleting(user_id)
    if blocked:
        return blocked

    try:
        payload = parse_json_body(event)
        presign_req = validate_presign_request(payload)
    except ValidationError as exc:
        logger.warning(
            "Validation failed",
            extra={"requestId": request_id, "userId": user_id, "errorCode": exc.code},
        )
        return error_response(400, exc.code, exc.message)
    except ValueError as exc:
        logger.warning(
            "Invalid JSON payload",
            extra={"requestId": request_id, "userId": user_id},
        )
        return error_response(400, "INVALID_JSON", str(exc))

    counters_table = os.environ.get("USAGE_COUNTERS_TABLE", "").strip()
    if counters_table:
        utc_now = datetime.now(timezone.utc)
        minute_ok = increment_presign_minute_rate(
            counters_table,
            user_id,
            utc_now.strftime("%Y-%m-%dT%H:%M"),
            max_per_minute=get_presign_rate_per_minute(),
            ttl_epoch=int((utc_now + timedelta(hours=2)).timestamp()),
        )
        if not minute_ok:
            return _rate_limit_response(
                "PRESIGN_RATE_LIMITED",
                "Too many upload requests per minute. Please wait before retrying.",
                retry_after_seconds=60,
            )

        day_ok = increment_daily_upload_counter(
            counters_table,
            user_id,
            utc_now.strftime("%Y-%m-%d"),
            max_per_day=get_max_uploads_per_user_per_day(),
            ttl_epoch=int((utc_now + timedelta(days=3)).timestamp()),
        )
        if not day_ok:
            return _rate_limit_response(
                "DAILY_UPLOAD_LIMIT_REACHED",
                "Daily upload limit reached for your account. Please try again tomorrow.",
                retry_after_seconds=3600,
            )

    receipt_id = str(uuid.uuid4())
    s3_key = build_receipt_s3_key(user_id, receipt_id, presign_req.content_type)
    created_at = utc_now_iso()

    hashes_table = get_receipt_hashes_table_name()
    if hashes_table and presign_req.content_hash:
        claimed, existing_id = claim_receipt_hash(
            hashes_table,
            user_id,
            presign_req.content_hash,
            receipt_id,
            created_at,
            force=presign_req.force,
        )
        if not claimed:
            logger.info(
                "Detected duplicate receipt upload hash",
                extra={"requestId": request_id, "userId": user_id, "existingReceiptId": existing_id},
            )
            return json_response(
                409,
                {
                    "error": {
                        "code": "DUPLICATE_FILE",
                        "message": "This exact file has already been uploaded.",
                    },
                    "code": "DUPLICATE_FILE",
                    "existingReceiptId": existing_id,
                },
            )

    record = ReceiptRecord(
        user_id=user_id,
        receipt_id=receipt_id,
        status=ReceiptStatus.UPLOADING.value,
        created_at=created_at,
        content_type=presign_req.content_type,
        s3_key=s3_key,
        file_size=presign_req.file_size,
        file_name=presign_req.file_name,
        content_hash=presign_req.content_hash,
    )

    try:
        bucket = get_receipts_bucket()
        table_name = get_receipts_table_name()

        create_receipt_record(table_name, record.to_dynamodb_item())
        upload_url = _get_s3_client().generate_presigned_url(
            ClientMethod="put_object",
            Params={
                "Bucket": bucket,
                "Key": s3_key,
                "ContentType": presign_req.content_type,
            },
            ExpiresIn=PRESIGN_EXPIRY_SECONDS,
        )
    except Exception:
        logger.exception(
            "Failed to generate presigned upload",
            extra={"requestId": request_id, "userId": user_id, "receiptId": receipt_id},
        )
        return error_response(500, "INTERNAL_ERROR", "Unable to initiate receipt upload.")

    logger.info(
        "Created presigned upload",
        extra={
            "requestId": request_id,
            "userId": user_id,
            "receiptId": receipt_id,
            "s3Key": s3_key,
            "contentType": presign_req.content_type,
            "forcedDuplicate": presign_req.force,
        },
    )

    return json_response(
        200,
        {
            "receiptId": receipt_id,
            "uploadUrl": upload_url,
            "s3Key": s3_key,
            "status": ReceiptStatus.UPLOADING.value,
            "expiresIn": PRESIGN_EXPIRY_SECONDS,
        },
    )
