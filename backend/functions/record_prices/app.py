"""Lambda handler for Step Functions RecordPrices state (non-blocking)."""

from __future__ import annotations

from typing import Any

from price_sync import sync_prices_for_expense
from utils import get_logger, is_account_deleting

logger = get_logger(__name__)


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Synchronise unit price observations for the newly saved expense."""
    user_id = str(event.get("userId") or "").strip()
    expense_id = str(
        (event.get("saveResult") or {}).get("expenseId")
        or event.get("expenseId")
        or event.get("receiptId")
        or ""
    ).strip()
    if not user_id or not expense_id:
        raise ValueError("Missing userId or expenseId in RecordPrices input.")
    if is_account_deleting(user_id):
        logger.info("Skipping RecordPrices while account deletion is in progress", extra={"userId": user_id})
        return {"eligible": False, "skipped": True, "reason": "ACCOUNT_DELETING"}

    result = sync_prices_for_expense(user_id, expense_id)
    logger.info(
        "Synchronised price observations",
        extra={
            "userId": user_id,
            "expenseId": expense_id,
            "eligible": result.get("eligible"),
            "recorded": result.get("recorded", 0),
            "deleted": result.get("deleted", 0),
            "skippedMath": result.get("skippedMath", 0),
        },
    )
    return result
