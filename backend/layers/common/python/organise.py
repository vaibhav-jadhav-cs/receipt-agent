"""Deterministic normalisation, validation, and Unicode search helpers for organise & search fields."""

from __future__ import annotations

import unicodedata
from typing import Any

from config import (
    MAX_CLIENT_PROJECT_LENGTH,
    MAX_NOTES_LENGTH,
    MAX_TAG_LENGTH,
    MAX_TAGS_PER_EXPENSE,
)
from models import ValidationError

ALLOWED_EXPENSE_TYPES = frozenset({"BUSINESS", "PERSONAL"})


def _has_disallowed_control_char(text: str, *, allow_newline: bool = False) -> bool:
    for ch in text:
        cat = unicodedata.category(ch)
        if cat.startswith("C"):
            if allow_newline and ch == "\n":
                continue
            return True
    return False


def normalize_tag(raw_tag: Any) -> str:
    """
    Validate and normalise a single expense tag:
    - trim, NFKC normalise, lowercase, collapse internal whitespace
    - length 1..30 chars
    - allowed characters: Unicode letters/marks/digits, space, hyphen, underscore (no emoji/symbols)
    """
    if not isinstance(raw_tag, str):
        raise ValidationError("INVALID_TAGS", "Each tag must be a string.")
    norm = " ".join(unicodedata.normalize("NFKC", raw_tag).strip().lower().split())
    if not norm:
        raise ValidationError("INVALID_TAGS", "Tags cannot be empty.")
    if len(norm) > MAX_TAG_LENGTH:
        raise ValidationError(
            "INVALID_TAGS",
            f"Each tag must be at most {MAX_TAG_LENGTH} characters.",
        )
    for ch in norm:
        if ch in (" ", "-", "_"):
            continue
        cat = unicodedata.category(ch)
        # Allow Unicode letters (L*), combining marks for Indic/accented scripts (M*), and digits (Nd/Nl/No).
        if cat[0] in ("L", "N", "M"):
            continue
        raise ValidationError(
            "INVALID_TAGS",
            "Tags may only contain Unicode letters, digits, spaces, hyphens, and underscores.",
        )
    return norm


def validate_tags(raw_tags: Any) -> list[str]:
    """Validate and deduplicate a list of up to 10 tags, preserving order."""
    if raw_tags is None:
        return []
    if not isinstance(raw_tags, list):
        raise ValidationError("INVALID_TAGS", "tags must be a list of strings.")

    deduped: list[str] = []
    seen: set[str] = set()
    for item in raw_tags:
        norm = normalize_tag(item)
        if norm not in seen:
            seen.add(norm)
            deduped.append(norm)
        if len(deduped) > MAX_TAGS_PER_EXPENSE:
            raise ValidationError(
                "INVALID_TAGS",
                f"At most {MAX_TAGS_PER_EXPENSE} tags are allowed per expense.",
            )
    return deduped


def validate_notes(raw_notes: Any) -> str | None:
    """Validate plain-text expense notes (max 500 chars, reject control chars except newline)."""
    if raw_notes is None:
        return None
    if not isinstance(raw_notes, str):
        raise ValidationError("INVALID_NOTES", "notes must be a string or null.")
    normalized = raw_notes.replace("\r\n", "\n").strip()
    if not normalized:
        return None
    if _has_disallowed_control_char(normalized, allow_newline=True):
        raise ValidationError(
            "INVALID_NOTES",
            "notes cannot contain control characters except newline.",
        )
    if len(normalized) > MAX_NOTES_LENGTH:
        raise ValidationError(
            "INVALID_NOTES",
            f"notes must be {MAX_NOTES_LENGTH} characters or fewer.",
        )
    return normalized


def validate_expense_type(raw_type: Any) -> str | None:
    """Validate expenseType as 'BUSINESS', 'PERSONAL', or None (Unset)."""
    if raw_type is None:
        return None
    if not isinstance(raw_type, str):
        raise ValidationError("INVALID_EXPENSE_TYPE", "expenseType must be BUSINESS, PERSONAL, or null.")
    cleaned = raw_type.strip().upper()
    if not cleaned:
        return None
    if cleaned not in ALLOWED_EXPENSE_TYPES:
        raise ValidationError(
            "INVALID_EXPENSE_TYPE",
            "expenseType must be BUSINESS, PERSONAL, or null.",
        )
    return cleaned


def validate_client_project(raw_val: Any) -> str | None:
    """Validate clientProject plain text (max 60 chars, no control chars)."""
    if raw_val is None:
        return None
    if not isinstance(raw_val, str):
        raise ValidationError("INVALID_CLIENT_PROJECT", "clientProject must be a string or null.")
    if _has_disallowed_control_char(raw_val, allow_newline=False):
        raise ValidationError(
            "INVALID_CLIENT_PROJECT",
            "clientProject cannot contain control characters.",
        )
    cleaned = " ".join(raw_val.strip().split())
    if not cleaned:
        return None
    if len(cleaned) > MAX_CLIENT_PROJECT_LENGTH:
        raise ValidationError(
            "INVALID_CLIENT_PROJECT",
            f"clientProject must be {MAX_CLIENT_PROJECT_LENGTH} characters or fewer.",
        )
    return cleaned


def validate_reimbursable(raw_val: Any) -> bool:
    """Validate reimbursable strictly as a boolean (None defaults to False)."""
    if raw_val is None:
        return False
    if not isinstance(raw_val, bool):
        raise ValidationError("INVALID_REIMBURSABLE", "reimbursable must be a boolean.")
    return raw_val


def normalize_search_text(text: Any) -> str:
    """Normalize text with Unicode NFKC + casefold for case-insensitive substring matching."""
    if text is None:
        return ""
    return unicodedata.normalize("NFKC", str(text)).casefold()


def matches_search_query(expense: dict[str, Any], raw_query: str) -> bool:
    """
    Case-insensitive NFKC substring matching over vendor, notes, tags,
    clientProject, invoice number, and line item descriptions (no stored searchText field).
    """
    needle = normalize_search_text(raw_query).strip()
    if not needle:
        return True

    candidates: list[Any] = [
        expense.get("vendorName"),
        expense.get("notes"),
        expense.get("clientProject"),
        expense.get("invoiceNumber"),
    ]
    for tag in expense.get("tags") or []:
        candidates.append(tag)
    for item in expense.get("lineItems") or []:
        if isinstance(item, dict):
            candidates.append(item.get("description"))

    return any(needle in normalize_search_text(val) for val in candidates if val)
