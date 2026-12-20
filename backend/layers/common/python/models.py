"""Typed domain models and validation helpers."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any
from urllib.parse import unquote_plus

from config import ALLOWED_CONTENT_TYPES, MAX_UPLOAD_SIZE_BYTES, ReceiptStatus

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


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
    content_hash: str | None = None
    force: bool = False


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
    content_hash: str | None = None
    source: str | None = None
    telegram_chat_id: str | None = None
    telegram_message_id: str | None = None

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
        if self.content_hash:
            item["contentHash"] = self.content_hash
        if self.source:
            item["source"] = self.source
        if self.telegram_chat_id:
            item["telegramChatId"] = self.telegram_chat_id
        if self.telegram_message_id:
            item["telegramMessageId"] = self.telegram_message_id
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

    raw_hash = payload.get("contentHash")
    content_hash: str | None = None
    if raw_hash is not None and raw_hash != "":
        if not isinstance(raw_hash, str) or not _SHA256_HEX_RE.match(raw_hash.strip()):
            raise ValidationError(
                code="INVALID_CONTENT_HASH",
                message="contentHash must be a 64-character hexadecimal SHA-256 digest.",
            )
        content_hash = raw_hash.strip().lower()

    raw_force = payload.get("force", False)
    if not isinstance(raw_force, bool):
        raise ValidationError(code="INVALID_FORCE", message="force must be a boolean.")

    return PresignRequest(
        content_type=content_type,
        file_size=file_size,
        file_name=file_name,
        content_hash=content_hash,
        force=raw_force,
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
