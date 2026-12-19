"""Lambda handler for CreateWarrantyItems step: persist WarrantyItems and create enhanced vault copy."""

from __future__ import annotations

import io
import uuid
from decimal import Decimal
from typing import Any

import boto3
from PIL import Image, ImageEnhance, ImageOps

from analytics import ist_today, to_decimal
from config import (
    MAX_WARRANTY_ENHANCED_DIM,
    VAULT_PREFIX,
    WARRANTY_ENHANCED_QUALITY,
    get_warranty_items_table_name,
)
from db import put_warranty_item_if_not_exists
from utils import get_logger, utc_now_iso
from warranty import add_months_to_date

logger = get_logger(__name__)

_IMAGE_MIME_TYPES = frozenset({"image/jpeg", "image/jpg", "image/png"})


def _get_s3_client() -> Any:
    return boto3.client("s3")


def create_enhanced_vault_copy(
    *,
    bucket: str,
    original_key: str,
    user_id: str,
    receipt_id: str,
    content_type: str | None,
    s3_client: Any | None = None,
) -> str | None:
    """
    Create an enhanced archival JPEG copy under `vault/{userId}/{receiptId}/enhanced.jpg`
    without modifying the original file under `uploads/`. Skips gracefully on PDFs or
    corrupt/oversize images.
    """
    mime = str(content_type or "").strip().lower()
    if mime not in _IMAGE_MIME_TYPES:
        return None
    if not bucket or not original_key:
        return None

    client = s3_client or _get_s3_client()
    vault_key = f"{VAULT_PREFIX}/{user_id}/{receipt_id}/enhanced.jpg"

    try:
        obj = client.get_object(Bucket=bucket, Key=original_key)
        raw_bytes = obj["Body"].read()
        with Image.open(io.BytesIO(raw_bytes)) as img:
            oriented = ImageOps.exif_transpose(img)
            gray = oriented.convert("L")
            boosted = ImageOps.autocontrast(gray, cutoff=1)
            boosted = ImageEnhance.Contrast(boosted).enhance(1.2)
            w, h = boosted.size
            longest = max(w, h)
            if longest > MAX_WARRANTY_ENHANCED_DIM:
                scale = MAX_WARRANTY_ENHANCED_DIM / float(longest)
                new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
                resampling = getattr(Image, "Resampling", Image).LANCZOS
                boosted = boosted.resize(new_size, resampling)

            out_buf = io.BytesIO()
            boosted.save(
                out_buf,
                format="JPEG",
                quality=WARRANTY_ENHANCED_QUALITY,
                optimize=True,
            )
            enhanced_bytes = out_buf.getvalue()

        client.put_object(
            Bucket=bucket,
            Key=vault_key,
            Body=enhanced_bytes,
            ContentType="image/jpeg",
        )
        return vault_key
    except (MemoryError, Image.DecompressionBombError, OSError, Exception) as exc:
        logger.warning(
            "Skipped enhanced vault copy due to image error",
            extra={
                "userId": user_id,
                "receiptId": receipt_id,
                "errorType": type(exc).__name__,
            },
        )
        return None


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Create WarrantyItems records and optional enhanced archival copy."""
    user_id = event["userId"]
    receipt_id = event["receiptId"]
    bucket = event.get("bucket") or ""
    original_key = event.get("key") or ""
    content_type = event.get("contentType")
    extraction = event.get("extraction") or {}
    enrich_result = event.get("enrichResult") or {}
    save_result = event.get("saveResult") or {}

    candidates = [
        c for c in (enrich_result.get("warrantyCandidates") or []) if isinstance(c, dict)
    ]
    if not candidates:
        return {"createdCount": 0, "skipped": True}

    enhanced_key = create_enhanced_vault_copy(
        bucket=bucket,
        original_key=original_key,
        user_id=user_id,
        receipt_id=receipt_id,
        content_type=content_type,
    )

    expense_id = str(save_result.get("expenseId") or receipt_id)
    purchase_date = str(extraction.get("invoiceDate") or "").strip() or ist_today().isoformat()
    vendor_name = str(extraction.get("vendorName") or "").strip() or None
    now = utc_now_iso()
    table_name = get_warranty_items_table_name()

    created_count = 0
    for idx, cand in enumerate(candidates):
        warranty_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{user_id}:{receipt_id}:{idx}"))
        months_raw = cand.get("warrantyMonths")
        warranty_months = int(months_raw) if isinstance(months_raw, int) and not isinstance(months_raw, bool) else None
        expires_on = add_months_to_date(purchase_date, warranty_months) if warranty_months else None
        amt_dec = to_decimal(cand.get("amount")) or to_decimal(extraction.get("total"))

        item: dict[str, Any] = {
            "userId": user_id,
            "warrantyId": warranty_id,
            "expenseId": expense_id,
            "receiptId": receipt_id,
            "itemDescription": str(cand.get("itemDescription") or vendor_name or "Durable Item")[:200],
            "purchaseDate": purchase_date,
            "vendorName": vendor_name,
            "amount": amt_dec.quantize(Decimal("0.01")) if amt_dec is not None else None,
            "warrantyMonths": warranty_months,
            "warrantySource": cand.get("warrantySource"),
            "printedSnippet": cand.get("printedSnippet"),
            "status": "ACTIVE",
            "proofOriginalKey": original_key or None,
            "proofEnhancedKey": enhanced_key,
            "remindersSent": {},
            "version": 1,
            "createdAt": now,
            "updatedAt": now,
        }
        if expires_on:
            # Omit expiresOn when unknown so ByExpiry GSI never receives a NULL key.
            item["expiresOn"] = expires_on

        if put_warranty_item_if_not_exists(table_name, item):
            created_count += 1

    logger.info(
        "Created warranty vault items",
        extra={
            "userId": user_id,
            "receiptId": receipt_id,
            "expenseId": expense_id,
            "createdCount": created_count,
            "candidateCount": len(candidates),
            "hasEnhancedCopy": bool(enhanced_key),
        },
    )
    return {
        "createdCount": created_count,
        "hasEnhancedCopy": bool(enhanced_key),
    }
