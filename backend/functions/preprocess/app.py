"""Lambda handler for Step Functions Preprocess state (non-blocking optional OCR image preprocessing)."""

from __future__ import annotations

import os
from typing import Any

import boto3

from config import PROCESSED_PREFIX, get_preprocess_mode
from db import update_receipt_preprocess_metadata
from image_enhance import (
    enhance_image_bytes,
    evaluate_ocr_preprocess_heuristics,
    is_image_content_type,
)
from utils import get_logger

logger = get_logger(__name__)


def _get_s3_client() -> Any:
    return boto3.client("s3")


def _record_meta(
    user_id: str,
    receipt_id: str,
    *,
    applied: bool,
    original_bytes: int | None = None,
    output_bytes: int | None = None,
    reason: str | None = None,
) -> None:
    receipts_table = os.environ.get("RECEIPTS_TABLE", "").strip()
    if not receipts_table:
        return
    try:
        update_receipt_preprocess_metadata(
            receipts_table,
            user_id,
            receipt_id,
            preprocess_applied=applied,
            original_size=original_bytes,
            preprocessed_size=output_bytes,
            preprocess_reason=reason,
        )
    except Exception as exc:
        logger.warning(
            "Unable to write preprocess metadata to Receipts",
            extra={"userId": user_id, "receiptId": receipt_id, "errorType": type(exc).__name__},
        )


def lambda_handler(event: dict[str, Any], _context: Any, *, s3_client: Any | None = None) -> dict[str, Any]:
    """
    Optionally preprocess receipt images (mode: off | on | auto) using the 'ocr' profile,
    writing `processed/{userId}/{receiptId}/preprocessed.jpg` and never modifying originals.
    """
    user_id = str(event["userId"])
    receipt_id = str(event["receiptId"])
    bucket = str(event["bucket"])
    original_key = str(event["key"])
    content_type = event.get("contentType")

    mode = get_preprocess_mode()
    if mode == "off":
        _record_meta(user_id, receipt_id, applied=False, reason="mode_off")
        return {
            "sourceKey": original_key,
            "preprocessApplied": False,
            "mode": mode,
            "reason": "mode_off",
        }

    if not is_image_content_type(content_type):
        _record_meta(user_id, receipt_id, applied=False, reason="non_image")
        return {
            "sourceKey": original_key,
            "preprocessApplied": False,
            "mode": mode,
            "reason": "non_image",
        }

    client = s3_client or _get_s3_client()
    obj = client.get_object(Bucket=bucket, Key=original_key)
    raw_bytes = obj["Body"].read()
    orig_len = len(raw_bytes)

    reason = "forced_on"
    if mode == "auto":
        should_run, metrics = evaluate_ocr_preprocess_heuristics(raw_bytes)
        reason = str(metrics.get("reason") or "acceptable")
        if not should_run:
            _record_meta(
                user_id,
                receipt_id,
                applied=False,
                original_bytes=orig_len,
                reason=reason,
            )
            return {
                "sourceKey": original_key,
                "preprocessApplied": False,
                "mode": mode,
                "originalBytes": orig_len,
                "reason": reason,
            }

    enhanced_bytes, info = enhance_image_bytes(raw_bytes, profile="ocr")
    out_len = len(enhanced_bytes)
    dest_key = f"{PROCESSED_PREFIX}/{user_id}/{receipt_id}/preprocessed.jpg"
    client.put_object(
        Bucket=bucket,
        Key=dest_key,
        Body=enhanced_bytes,
        ContentType="image/jpeg",
    )

    _record_meta(
        user_id,
        receipt_id,
        applied=True,
        original_bytes=orig_len,
        output_bytes=out_len,
        reason=reason,
    )
    logger.info(
        "Preprocessed receipt image for OCR",
        extra={
            "userId": user_id,
            "receiptId": receipt_id,
            "mode": mode,
            "reason": reason,
            "originalBytes": orig_len,
            "outputBytes": out_len,
        },
    )
    return {
        "sourceKey": dest_key,
        "preprocessApplied": True,
        "mode": mode,
        "originalBytes": orig_len,
        "outputBytes": out_len,
        "width": info.get("width"),
        "height": info.get("height"),
        "reason": reason,
    }
