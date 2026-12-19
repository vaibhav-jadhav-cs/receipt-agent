"""Lambda handler for MergeResults step: merge Textract and Bedrock outputs."""

from __future__ import annotations

from typing import Any

from config import get_confidence_threshold
from merge import merge_extractions
from parsing import decimals_to_str
from utils import get_logger

logger = get_logger(__name__)


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Merge Textract extraction with optional Bedrock vision extraction."""
    user_id = event.get("userId")
    receipt_id = event.get("receiptId")
    textract_ext = event.get("textract") or {}
    bedrock_ext = event.get("bedrock")
    bedrock_issues = event.get("bedrockIssues") or []

    result = merge_extractions(
        textract_ext=textract_ext,
        bedrock_ext=bedrock_ext,
        threshold=get_confidence_threshold(),
        bedrock_issues=bedrock_issues,
    )

    logger.info(
        "Merged extraction results",
        extra={
            "userId": user_id,
            "receiptId": receipt_id,
            "source": result["extraction"].get("source"),
            "overallConfidence": result["extraction"].get("overallConfidence"),
            "issueCodes": [i["code"] for i in result["issues"]],
        },
    )
    return decimals_to_str(result)
