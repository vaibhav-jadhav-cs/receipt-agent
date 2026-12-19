"""Lambda handler for ExtractTextract step: run Textract AnalyzeExpense and normalise."""

from __future__ import annotations

import json
from typing import Any

import boto3
from botocore.exceptions import ClientError

from config import PROCESSED_PREFIX, get_confidence_threshold
from parsing import decimals_to_str, normalize_textract_expense
from utils import get_logger

logger = get_logger(__name__)


class UnsupportedDocumentError(Exception):
    """Raised when Textract rejects a document (for example a multi-page PDF)."""


def _get_textract_client() -> Any:
    return boto3.client("textract")


def _get_s3_client() -> Any:
    return boto3.client("s3")


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """
    Call Textract AnalyzeExpense on the uploaded S3 object, archive the raw JSON
    to s3://<bucket>/processed/<userId>/<receiptId>/textract.json, and return the
    normalised extraction schema (with Decimal amounts encoded as strings for SFN JSON).
    """
    user_id = event["userId"]
    receipt_id = event["receiptId"]
    bucket = event["bucket"]
    key = event.get("sourceKey") or event["key"]

    textract = _get_textract_client()
    s3 = _get_s3_client()

    try:
        response = textract.analyze_expense(
            Document={"S3Object": {"Bucket": bucket, "Name": key}}
        )
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code == "UnsupportedDocumentException":
            logger.warning(
                "Textract rejected unsupported document",
                extra={"userId": user_id, "receiptId": receipt_id, "errorCode": "UNSUPPORTED_DOCUMENT"},
            )
            raise UnsupportedDocumentError(
                "UNSUPPORTED_DOCUMENT: File format or multi-page PDF is not supported by synchronous AnalyzeExpense. Async multi-page PDF support will be added in a later step."
            ) from exc
        raise

    processed_key = f"{PROCESSED_PREFIX}/{user_id}/{receipt_id}/textract.json"
    s3.put_object(
        Bucket=bucket,
        Key=processed_key,
        Body=json.dumps(response, default=str).encode("utf-8"),
        ContentType="application/json",
    )

    normalized = normalize_textract_expense(response)
    normalized["confidenceThreshold"] = get_confidence_threshold()
    logger.info(
        "Completed Textract extraction",
        extra={
            "userId": user_id,
            "receiptId": receipt_id,
            "overallConfidence": normalized["overallConfidence"],
            "lineItemCount": len(normalized["lineItems"]),
        },
    )
    return decimals_to_str(normalized)
