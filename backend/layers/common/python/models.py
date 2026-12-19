"""Typed domain models and validation helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote_plus

from config import ALLOWED_CONTENT_TYPES, MAX_UPLOAD_SIZE_BYTES, ReceiptStatus


class ValidationError(ValueError):
    """Domain validation error carrying a machine-readable error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class PresignRequest:
    """Validated input for generating a presigned S3 upload URL."""

    content_type: str
    file_size: int
    file_name: str | None = None


@dataclass(frozen=True, slots=True)
class ReceiptRecord:
    """DynamoDB record representing an uploaded receipt."""

    user_id: str
    receipt_id: str
    status: str
    created_at: str
    content_type: str
    s3_key: str
    file_size: int | None = None
    file_name: str | None = None
    uploaded_at: str | None = None

    def to_dynamodb_item(self) -> dict[str, Any]:
        """Serialize into a DynamoDB item dict, omitting None fields."""
        item: dict[str, Any] = {
            "userId": self.user_id,
            "receiptId": self.receipt_id,
            "status": self.status,
            "createdAt": self.created_at,
            "contentType": self.content_type,
            "s3Key": self.s3_key,
        }
        if self.file_size is not None:
            item["fileSize"] = self.file_size
        if self.file_name:
            item["fileName"] = self.file_name
        if self.uploaded_at:
            item["uploadedAt"] = self.uploaded_at
        return item


def validate_presign_request(payload: dict[str, Any]) -> PresignRequest:
    """Validate contentType, fileSize, and optional fileName from request JSON."""
    content_type = payload.get("contentType")
    if not isinstance(content_type, str) or content_type not in ALLOWED_CONTENT_TYPES:
        allowed = ", ".join(sorted(ALLOWED_CONTENT_TYPES))
        raise ValidationError(
            code="INVALID_CONTENT_TYPE",
            message=f"Unsupported contentType. Allowed types: {allowed}.",
        )

    file_size = payload.get("fileSize")
    # bool is a subclass of int in Python; reject booleans explicitly.
    if isinstance(file_size, bool) or not isinstance(file_size, int):
        raise ValidationError(
            code="INVALID_FILE_SIZE",
            message="fileSize must be an integer number of bytes.",
        )
    if file_size <= 0 or file_size > MAX_UPLOAD_SIZE_BYTES:
        raise ValidationError(
            code="FILE_TOO_LARGE" if file_size > MAX_UPLOAD_SIZE_BYTES else "INVALID_FILE_SIZE",
            message=f"fileSize must be between 1 and {MAX_UPLOAD_SIZE_BYTES} bytes (10 MB).",
        )

    file_name = payload.get("fileName")
    if file_name is not None:
        if not isinstance(file_name, str) or len(file_name) > 255:
            raise ValidationError(
                code="INVALID_FILE_NAME",
                message="fileName must be a string up to 255 characters.",
            )
        file_name = file_name.strip() or None

    return PresignRequest(
        content_type=content_type,
        file_size=file_size,
        file_name=file_name,
    )


def build_receipt_s3_key(user_id: str, receipt_id: str, content_type: str) -> str:
    """Construct the canonical S3 object key for a receipt upload."""
    ext = ALLOWED_CONTENT_TYPES[content_type]
    return f"uploads/{user_id}/{receipt_id}/original.{ext}"


def parse_receipt_s3_key(raw_key: str) -> tuple[str, str] | None:
    """
    Extract (user_id, receipt_id) from an S3 key matching
    `uploads/{userId}/{receiptId}/original.{ext}`.
    """
    decoded_key = unquote_plus(raw_key)
    parts = decoded_key.split("/")
    if len(parts) != 4:
        return None
    prefix, user_id, receipt_id, filename = parts
    if prefix != "uploads" or not user_id or not receipt_id or not filename.startswith("original."):
        return None
    return user_id, receipt_id


def default_status() -> str:
    """Return initial status for newly presigned receipts."""
    return ReceiptStatus.UPLOADING.value
