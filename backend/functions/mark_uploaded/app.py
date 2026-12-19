"""Lambda handler triggered by S3 ObjectCreated events on uploads/."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import unquote_plus

import boto3
from botocore.exceptions import ClientError

from config import (
    EXT_TO_CONTENT_TYPE,
    get_receipts_table_name,
    get_state_machine_arn,
)
from db import mark_receipt_uploaded
from models import parse_receipt_s3_key
from utils import get_logger, is_account_deleting, utc_now_iso

logger = get_logger(__name__)


def _get_sfn_client() -> Any:
    return boto3.client("stepfunctions")


def _infer_content_type(decoded_key: str) -> str:
    ext = decoded_key.rsplit(".", 1)[-1].lower() if "." in decoded_key else ""
    return EXT_TO_CONTENT_TYPE.get(ext, "application/octet-stream")


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """
    Idempotently mark receipt UPLOADED and start the ProcessReceipt state machine
    using receiptId as the execution name to prevent duplicate runs.
    """
    table_name = get_receipts_table_name()
    state_machine_arn = get_state_machine_arn()
    sfn = _get_sfn_client()

    started = 0
    skipped = 0

    for record in event.get("Records", []):
        s3_data = record.get("s3", {})
        bucket = s3_data.get("bucket", {}).get("name", "")
        obj = s3_data.get("object", {})
        raw_key = obj.get("key", "")
        raw_size = obj.get("size")
        file_size = int(raw_size) if isinstance(raw_size, (int, float)) else None

        parsed = parse_receipt_s3_key(raw_key)
        if not parsed or not bucket:
            logger.warning("Ignoring unrecognized S3 object event", extra={"s3Key": raw_key})
            skipped += 1
            continue

        user_id, receipt_id = parsed
        if is_account_deleting(user_id):
            logger.info("Skipping S3 upload trigger while account deletion is in progress", extra={"userId": user_id})
            skipped += 1
            continue
        decoded_key = unquote_plus(raw_key)
        content_type = _infer_content_type(decoded_key)

        mark_receipt_uploaded(
            table_name=table_name,
            user_id=user_id,
            receipt_id=receipt_id,
            uploaded_at=utc_now_iso(),
            file_size=file_size,
        )

        execution_input = {
            "userId": user_id,
            "receiptId": receipt_id,
            "bucket": bucket,
            "key": decoded_key,
            "contentType": content_type,
        }

        try:
            sfn.start_execution(
                stateMachineArn=state_machine_arn,
                name=receipt_id,
                input=json.dumps(execution_input),
            )
            started += 1
            logger.info(
                "Started ProcessReceipt execution",
                extra={"userId": user_id, "receiptId": receipt_id, "s3Key": decoded_key},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ExecutionAlreadyExists":
                skipped += 1
                logger.info(
                    "State machine execution already exists; skipping duplicate event",
                    extra={"userId": user_id, "receiptId": receipt_id},
                )
                continue
            raise

    return {"started": started, "skipped": skipped}
