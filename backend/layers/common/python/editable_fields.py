"""Single-source-of-truth registry of voice/chat editable expense fields, schemas, and validators."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Callable, Iterable

from analytics import ist_today
from config import ALLOWED_DRAFT_CURRENCIES, DEFAULT_CURRENCY, MAX_TAGS_PER_EXPENSE, VOICE_EDIT_MAX_TAG_OPS
from models import ValidationError
from organise import (
    normalize_tag,
    validate_client_project,
    validate_expense_type,
    validate_notes,
    validate_reimbursable,
    validate_tags,
)
from parsing import parse_amount, parse_date
from refunds import validate_payment_method

DISALLOWED_VOICE_FIELDS = frozenset({"notes", "lineItems"})

_WEEKDAYS: dict[str, int] = {
    "monday": 0,
    "mon": 0,
    "somwar": 0,
    "somvaar": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "mangalwar": 1,
    "mangalvaar": 1,
    "wednesday": 2,
    "wed": 2,
    "budhwar": 2,
    "budhvaar": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "guruwar": 3,
    "guruvaar": 3,
    "veerwar": 3,
    "brihaspatiwar": 3,
    "friday": 4,
    "fri": 4,
    "shukrawar": 4,
    "shukravaar": 4,
    "saturday": 5,
    "sat": 5,
    "shaniwar": 5,
    "shanivaar": 5,
    "sunday": 6,
    "sun": 6,
    "raviwar": 6,
    "ravivaar": 6,
    "itwaar": 6,
}

_DAY_MONTH_RE = re.compile(
    r"^\s*(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s*$",
    re.IGNORECASE,
)
_MONTH_DAY_RE = re.compile(
    r"^\s*([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?\s*$",
    re.IGNORECASE,
)
_LAST_WEEKDAY_RE = re.compile(
    r"^\s*(?:last|past|previous|pichhle|pichle|gaye|पिछले)\s+([A-Za-z]+)\s*$",
    re.IGNORECASE,
)

_TRUE_WORDS = frozenset({"true", "yes", "y", "1", "haan", "han", "ha", "mark"})
_FALSE_WORDS = frozenset({"false", "no", "n", "0", "nahi", "na", "unmark", "clear"})


def clean_optional_str(val: Any, field: str, max_len: int = 255) -> str | None:
    """Validate and trim an optional string field (blank strings become None)."""
    if val is None:
        return None
    if not isinstance(val, str):
        raise ValidationError("INVALID_FIELD", f"{field} must be a string or null.")
    trimmed = val.strip()
    if len(trimmed) > max_len:
        raise ValidationError("INVALID_FIELD", f"{field} exceeds {max_len} characters.")
    return trimmed or None


def normalize_vendor_name(val: Any) -> str | None:
    """Collapse surrounding whitespace on vendorName."""
    cleaned = clean_optional_str(val, "vendorName", 255)
    if cleaned is None:
        return None
    return " ".join(cleaned.split())


def parse_optional_money(val: Any, field: str) -> Decimal | None:
    """Parse an optional monetary string/number into Decimal (no floats retained)."""
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        raise ValidationError("INVALID_FIELD", f"{field} cannot be a boolean.")
    parsed = parse_amount(str(val))
    if parsed is None:
        raise ValidationError("INVALID_AMOUNT", f"{field} must be a valid decimal amount.")
    return parsed


def parse_optional_tax_money(val: Any, field: str) -> Decimal | None:
    """Parse an optional non-negative monetary amount with at most 2 decimal places."""
    parsed = parse_optional_money(val, field)
    if parsed is None:
        return None
    if parsed < Decimal("0"):
        raise ValidationError("INVALID_AMOUNT", f"{field} must be a non-negative amount.")
    quantized = parsed.quantize(Decimal("0.01"))
    if parsed != quantized:
        raise ValidationError("INVALID_AMOUNT", f"{field} can have at most 2 decimal places.")
    return quantized


def parse_positive_money_2dp(val: Any, field: str = "total") -> Decimal:
    """Validate strictly positive monetary amount with at most 2 decimal places."""
    parsed = parse_optional_money(val, field)
    if parsed is None:
        raise ValidationError("INVALID_AMOUNT", f"{field} must be a positive decimal amount.")
    if parsed <= Decimal("0"):
        raise ValidationError("INVALID_AMOUNT", f"{field} must be greater than zero.")
    quantized = parsed.quantize(Decimal("0.01"))
    if parsed != quantized:
        raise ValidationError("INVALID_AMOUNT", f"{field} can have at most 2 decimal places.")
    return quantized


def parse_reimbursable_value(val: Any) -> bool:
    """Validate/normalise a reimbursable flag from bool or common voice/text words."""
    if isinstance(val, bool) or val is None:
        return validate_reimbursable(val)
    if isinstance(val, str):
        cleaned = val.strip().lower()
        if cleaned in _TRUE_WORDS:
            return True
        if cleaned in _FALSE_WORDS:
            return False
    raise ValidationError("INVALID_REIMBURSABLE", "reimbursable must be true or false.")


def resolve_relative_date(raw_text: str, today: date | None = None) -> str | None:
    """
    Resolve relative English/Hindi/Hinglish and yearless month-name dates in IST
    into ISO `yyyy-mm-dd`, or return None if not a recognised relative expression.
    """
    if not isinstance(raw_text, str):
        return None
    today_d = today or ist_today()
    cleaned = " ".join(raw_text.strip().split())
    if not cleaned:
        return None
    lower = cleaned.casefold()

    if lower in {"today", "aaj", "आज"}:
        return today_d.isoformat()
    if lower in {"yesterday", "kal", "beeta kal", "bita kal", "कल", "बीता कल"}:
        return (today_d - timedelta(days=1)).isoformat()
    if lower in {"day before yesterday", "parso", "parson", "परसों", "परसो"}:
        return (today_d - timedelta(days=2)).isoformat()

    weekday_match = _LAST_WEEKDAY_RE.match(cleaned)
    if weekday_match:
        target_name = weekday_match.group(1).casefold()
        if target_name in _WEEKDAYS:
            target_wd = _WEEKDAYS[target_name]
            days_back = (today_d.weekday() - target_wd) % 7 or 7
            return (today_d - timedelta(days=days_back)).isoformat()

    # Yearless "12 March" / "March 12" -> use current IST year.
    dm = _DAY_MONTH_RE.match(cleaned)
    if dm:
        candidate = f"{dm.group(1)} {dm.group(2)} {today_d.year}"
        parsed = parse_date(candidate, date_order="DMY")
        if parsed:
            return parsed
    md = _MONTH_DAY_RE.match(cleaned)
    if md:
        candidate = f"{md.group(2)} {md.group(1)} {today_d.year}"
        parsed = parse_date(candidate, date_order="DMY")
        if parsed:
            return parsed

    return None


def parse_invoice_date(
    val: Any,
    field: str = "invoiceDate",
    *,
    today: date | None = None,
    allow_relative: bool = False,
) -> str | None:
    """Validate/normalise invoiceDate (strict DMY/ISO for PATCH; optional relative dates for voice)."""
    cleaned = clean_optional_str(val, field, 60)
    if cleaned is None:
        return None
    if allow_relative:
        rel = resolve_relative_date(cleaned, today=today)
        if rel is not None:
            return rel
    parsed = parse_date(cleaned, date_order="DMY")
    if parsed is None:
        raise ValidationError(
            "INVALID_DATE",
            f"{field} must be a valid date (yyyy-mm-dd).",
        )
    return parsed


def match_allowed_category(
    raw_category: Any,
    allowed_categories: Iterable[str],
    *,
    cutoff: float = 0.8,
) -> tuple[str | None, str | None]:
    """
    Match `raw_category` case-insensitively against `allowed_categories`.
    Returns `(canonical_category, None)` on exact match, or `(None, closest_suggestion)`
    using difflib when `ratio >= cutoff`.
    """
    if not isinstance(raw_category, str):
        return None, None
    cleaned = " ".join(raw_category.strip().split())
    if not cleaned:
        return None, None

    canonical_list = [str(c).strip() for c in allowed_categories if str(c).strip()]
    lower_to_canonical = {c.casefold(): c for c in canonical_list}
    exact = lower_to_canonical.get(cleaned.casefold())
    if exact is not None:
        return exact, None

    matches = difflib.get_close_matches(
        cleaned.casefold(),
        list(lower_to_canonical.keys()),
        n=1,
        cutoff=cutoff,
    )
    if matches:
        return None, lower_to_canonical[matches[0]]
    return None, None


def _coerce_tag_input(raw_tags: Any) -> list[str]:
    if raw_tags is None:
        return []
    if isinstance(raw_tags, str):
        parts = [p.strip() for p in re.split(r"[,;]", raw_tags) if p.strip()]
        return parts
    if isinstance(raw_tags, list):
        return [str(p).strip() for p in raw_tags if p is not None and str(p).strip()]
    raise ValidationError("INVALID_TAGS", "Tag values must be a string or list of strings.")


def apply_tag_operations(
    current_tags: list[str] | None,
    *,
    add_tags: Any = None,
    remove_tags: Any = None,
    max_ops: int = VOICE_EDIT_MAX_TAG_OPS,
) -> tuple[list[str], list[dict[str, Any]], list[str]]:
    """
    Normalise and apply add/remove tag operations against `current_tags`.
    Enforces `max_ops` total operations and moves conflicting add/remove tags into
    `unrecognised` with reason `"conflict"`.
    """
    existing = validate_tags(list(current_tags or []))
    raw_adds = _coerce_tag_input(add_tags)
    raw_removes = _coerce_tag_input(remove_tags)

    unrecognised: list[dict[str, Any]] = []
    warnings: list[str] = []

    norm_adds: list[str] = []
    for raw in raw_adds:
        try:
            tag = normalize_tag(raw)
            if tag not in norm_adds:
                norm_adds.append(tag)
        except ValidationError as exc:
            unrecognised.append({"phrase": raw, "reason": exc.message})

    norm_removes: list[str] = []
    for raw in raw_removes:
        try:
            tag = normalize_tag(raw)
            if tag not in norm_removes:
                norm_removes.append(tag)
        except ValidationError as exc:
            unrecognised.append({"phrase": raw, "reason": exc.message})

    conflicts = set(norm_adds) & set(norm_removes)
    if conflicts:
        norm_adds = [t for t in norm_adds if t not in conflicts]
        norm_removes = [t for t in norm_removes if t not in conflicts]
        for tag in sorted(conflicts):
            unrecognised.append({"phrase": tag, "reason": "conflict"})

    total_ops = len(norm_adds) + len(norm_removes)
    if total_ops > max_ops:
        warnings.append(f"At most {max_ops} tag operations are allowed per voice command; extras were skipped.")
        remaining = max_ops
        kept_adds = norm_adds[:remaining]
        remaining -= len(kept_adds)
        kept_removes = norm_removes[:remaining] if remaining > 0 else []
        for dropped in norm_adds[len(kept_adds) :] + norm_removes[len(kept_removes) :]:
            unrecognised.append({"phrase": dropped, "reason": "max_tag_ops_exceeded"})
        norm_adds = kept_adds
        norm_removes = kept_removes

    remove_set = set(norm_removes)
    merged = [t for t in existing if t not in remove_set]
    for tag in norm_adds:
        if tag not in merged:
            merged.append(tag)

    if len(merged) > MAX_TAGS_PER_EXPENSE:
        warnings.append(f"Expenses can have at most {MAX_TAGS_PER_EXPENSE} tags; extra tags skipped.")
        overflow = merged[MAX_TAGS_PER_EXPENSE:]
        merged = merged[:MAX_TAGS_PER_EXPENSE]
        for extra in overflow:
            unrecognised.append({"phrase": extra, "reason": "max_tags_per_expense_exceeded"})

    return validate_tags(merged), unrecognised, warnings


def _validate_expense_type_voice(val: Any) -> str:
    cleaned = validate_expense_type(val)
    if cleaned is None:
        raise ValidationError("INVALID_EXPENSE_TYPE", "expenseType must be BUSINESS or PERSONAL.")
    return cleaned


def _validate_vendor_voice(val: Any) -> str:
    cleaned = normalize_vendor_name(val)
    if not cleaned:
        raise ValidationError("INVALID_FIELD", "vendorName cannot be empty.")
    return cleaned


def _validate_client_project_voice(val: Any) -> str:
    cleaned = validate_client_project(val)
    if not cleaned:
        raise ValidationError("INVALID_CLIENT_PROJECT", "clientProject cannot be empty.")
    return cleaned


def _validate_category_strict(val: Any, allowed_categories: Iterable[str] | None = None) -> str:
    cleaned = clean_optional_str(val, "category", 60)
    if not cleaned:
        raise ValidationError("INVALID_CATEGORY", "category cannot be empty.")
    if allowed_categories is not None:
        matched, _ = match_allowed_category(cleaned, allowed_categories)
        if matched is None:
            raise ValidationError("INVALID_CATEGORY", f"Category '{cleaned}' is not in your allowed categories.")
        return matched
    return cleaned


def _validate_single_tag(val: Any) -> str:
    return normalize_tag(val)


@dataclass(frozen=True)
class EditableFieldSpec:
    """Metadata, validator, normaliser, and schema definition for a voice/chat editable field."""

    name: str
    field_type: str
    schema_fields: tuple[str, ...]
    description: str
    validator: Callable[..., Any]
    normalizer: Callable[..., Any]


EDITABLE_FIELDS: dict[str, EditableFieldSpec] = {
    "total": EditableFieldSpec(
        name="total",
        field_type="money",
        schema_fields=("total",),
        description="Total bill amount as positive decimal string up to 2 decimal places (e.g. '691.00').",
        validator=lambda val, **_: parse_positive_money_2dp(val, "total"),
        normalizer=lambda val, **_: parse_positive_money_2dp(val, "total"),
    ),
    "invoiceDate": EditableFieldSpec(
        name="invoiceDate",
        field_type="date",
        schema_fields=("invoiceDate",),
        description="Invoice/receipt date resolved to yyyy-mm-dd in Asia/Kolkata.",
        validator=lambda val, **kw: parse_invoice_date(
            val, "invoiceDate", today=kw.get("today"), allow_relative=True
        ),
        normalizer=lambda val, **kw: parse_invoice_date(
            val, "invoiceDate", today=kw.get("today"), allow_relative=True
        ),
    ),
    "vendorName": EditableFieldSpec(
        name="vendorName",
        field_type="string",
        schema_fields=("vendorName",),
        description="Merchant/vendor name (trimmed string, max 255 chars).",
        validator=lambda val, **_: _validate_vendor_voice(val),
        normalizer=lambda val, **_: _validate_vendor_voice(val),
    ),
    "category": EditableFieldSpec(
        name="category",
        field_type="category",
        schema_fields=("category",),
        description="One of the user's allowed category names.",
        validator=lambda val, **kw: _validate_category_strict(val, kw.get("allowed_categories")),
        normalizer=lambda val, **kw: _validate_category_strict(val, kw.get("allowed_categories")),
    ),
    "expenseType": EditableFieldSpec(
        name="expenseType",
        field_type="enum",
        schema_fields=("expenseType",),
        description="'BUSINESS' or 'PERSONAL'.",
        validator=lambda val, **_: _validate_expense_type_voice(val),
        normalizer=lambda val, **_: _validate_expense_type_voice(val),
    ),
    "clientProject": EditableFieldSpec(
        name="clientProject",
        field_type="string",
        schema_fields=("clientProject",),
        description="Client or project label (max 60 chars).",
        validator=lambda val, **_: _validate_client_project_voice(val),
        normalizer=lambda val, **_: _validate_client_project_voice(val),
    ),
    "reimbursable": EditableFieldSpec(
        name="reimbursable",
        field_type="boolean",
        schema_fields=("reimbursable",),
        description="Boolean reimbursable flag: 'true' or 'false'.",
        validator=lambda val, **_: parse_reimbursable_value(val),
        normalizer=lambda val, **_: parse_reimbursable_value(val),
    ),
    "paymentMethod": EditableFieldSpec(
        name="paymentMethod",
        field_type="enum",
        schema_fields=("paymentMethod",),
        description="Payment method: 'CASH', 'UPI', 'CARD', 'NETBANKING', 'WALLET', or 'UNKNOWN'.",
        validator=lambda val, **_: validate_payment_method(val),
        normalizer=lambda val, **_: validate_payment_method(val),
    ),
    "tags": EditableFieldSpec(
        name="tags",
        field_type="tag_ops",
        schema_fields=("addTags", "removeTags"),
        description="Use field 'addTags' to add one tag or 'removeTags' to remove one tag per item.",
        validator=lambda val, **_: _validate_single_tag(val),
        normalizer=lambda val, **_: _validate_single_tag(val),
    ),
    "taxableValue": EditableFieldSpec(
        name="taxableValue",
        field_type="tax_money",
        schema_fields=("taxableValue",),
        description="Taxable value as non-negative decimal string (max 2 decimals).",
        validator=lambda val, **_: parse_optional_tax_money(val, "taxableValue"),
        normalizer=lambda val, **_: parse_optional_tax_money(val, "taxableValue"),
    ),
    "cgst": EditableFieldSpec(
        name="cgst",
        field_type="tax_money",
        schema_fields=("cgst",),
        description="CGST amount as non-negative decimal string (max 2 decimals).",
        validator=lambda val, **_: parse_optional_tax_money(val, "cgst"),
        normalizer=lambda val, **_: parse_optional_tax_money(val, "cgst"),
    ),
    "sgst": EditableFieldSpec(
        name="sgst",
        field_type="tax_money",
        schema_fields=("sgst",),
        description="SGST amount as non-negative decimal string (max 2 decimals).",
        validator=lambda val, **_: parse_optional_tax_money(val, "sgst"),
        normalizer=lambda val, **_: parse_optional_tax_money(val, "sgst"),
    ),
    "igst": EditableFieldSpec(
        name="igst",
        field_type="tax_money",
        schema_fields=("igst",),
        description="IGST amount as non-negative decimal string (max 2 decimals).",
        validator=lambda val, **_: parse_optional_tax_money(val, "igst"),
        normalizer=lambda val, **_: parse_optional_tax_money(val, "igst"),
    ),
    "cess": EditableFieldSpec(
        name="cess",
        field_type="tax_money",
        schema_fields=("cess",),
        description="Cess amount as non-negative decimal string (max 2 decimals).",
        validator=lambda val, **_: parse_optional_tax_money(val, "cess"),
        normalizer=lambda val, **_: parse_optional_tax_money(val, "cess"),
    ),
}


def list_schema_field_names() -> list[str]:
    """Return every schema field name derived from the allowed-fields registry."""
    names: list[str] = []
    for spec in EDITABLE_FIELDS.values():
        for sf in spec.schema_fields:
            if sf not in names:
                names.append(sf)
    return names


def schema_field_to_expense_field(schema_field: str) -> str | None:
    """Map a tool schema field name (`addTags`, `total`, ...) back to its expense attribute key."""
    for spec in EDITABLE_FIELDS.values():
        if schema_field in spec.schema_fields:
            return spec.name
    return None


def build_voice_edit_tool_schema() -> dict[str, Any]:
    """Generate the JSON schema for structured voice-edit extraction from EDITABLE_FIELDS."""
    allowed_enum = list_schema_field_names()
    return {
        "type": "object",
        "properties": {
            "edits": {
                "type": "array",
                "description": (
                    "Zero or more proposed edits extracted from the transcript. "
                    "Emit empty array when transcript is chatter, a question, or tries to edit disallowed fields."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "field": {
                            "type": "string",
                            "enum": allowed_enum,
                            "description": "Registered editable field name.",
                        },
                        "value": {
                            "type": "string",
                            "description": (
                                "Normalised value as a string: decimal without currency symbols for money, "
                                "yyyy-mm-dd for dates, exact category name, BUSINESS/PERSONAL, true/false, "
                                "or single tag name."
                            ),
                        },
                        "confidence": {
                            "type": "number",
                            "description": "Confidence in [0.0, 1.0].",
                        },
                        "phrase": {
                            "type": "string",
                            "description": "Short phrase from the transcript motivating this edit.",
                        },
                    },
                    "required": ["field", "value", "confidence", "phrase"],
                },
            },
            "unrecognised": {
                "type": "array",
                "description": "Spoken edit fragments that do not map to any allowed field or look ambiguous.",
                "items": {
                    "type": "object",
                    "properties": {
                        "phrase": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["phrase", "reason"],
                },
            },
        },
        "required": ["edits", "unrecognised"],
    }


def build_voice_edit_field_guide() -> str:
    """Build prompt documentation for all registered editable fields directly from EDITABLE_FIELDS."""
    lines = ["ALLOWED EDITABLE FIELDS:"]
    for spec in EDITABLE_FIELDS.values():
        keys = ", ".join(spec.schema_fields)
        lines.append(f"- {keys} ({spec.field_type}): {spec.description}")
    return "\n".join(lines)


def extract_prompt_context_fields(expense: dict[str, Any]) -> dict[str, Any]:
    """
    Build a sanitized snapshot containing ONLY the current values of registered
    voice-editable fields (excludes notes, lineItems, internal metadata).
    """
    snapshot: dict[str, Any] = {}
    for field_name in EDITABLE_FIELDS:
        val = expense.get(field_name)
        if field_name == "tags":
            snapshot[field_name] = list(val) if isinstance(val, list) else []
        elif field_name == "reimbursable":
            snapshot[field_name] = bool(val) if val is not None else False
        elif isinstance(val, Decimal):
            snapshot[field_name] = str(val)
        else:
            snapshot[field_name] = val
    return snapshot


def validate_draft_fields(
    raw: dict[str, Any],
    *,
    allowed_categories: Iterable[str],
    today: date | None = None,
    partial: bool = False,
) -> dict[str, Any]:
    """
    Validate and normalise chat/UI ExpenseDraft fields strictly through the registered
    editable_fields validators (plus validate_notes for drafts). Never duplicates field rules.
    """
    if not isinstance(raw, dict):
        raise ValidationError("INVALID_DRAFT", "Draft fields must be a JSON object.")

    ref_today = today or ist_today()
    max_future_date = (ref_today + timedelta(days=1)).isoformat()
    validated: dict[str, Any] = {}

    if "vendorName" in raw or not partial:
        vendor = normalize_vendor_name(raw.get("vendorName"))
        if not vendor and not partial:
            raise ValidationError("MISSING_VENDOR", "vendorName is required.")
        validated["vendorName"] = vendor

    if "total" in raw or not partial:
        validated["total"] = parse_positive_money_2dp(raw.get("total"), "total")

    if "currency" in raw or not partial:
        raw_cur = raw.get("currency")
        cur = str(raw_cur or DEFAULT_CURRENCY).strip().upper()
        if cur not in ALLOWED_DRAFT_CURRENCIES:
            raise ValidationError(
                "INVALID_CURRENCY",
                f"currency must be one of {list(ALLOWED_DRAFT_CURRENCIES)}.",
            )
        validated["currency"] = cur

    if "invoiceDate" in raw or not partial:
        raw_dt = raw.get("invoiceDate")
        if raw_dt is None or raw_dt == "":
            parsed_date = ref_today.isoformat()
        else:
            parsed_date = parse_invoice_date(
                raw_dt,
                "invoiceDate",
                today=ref_today,
                allow_relative=True,
            )
            if parsed_date is None:
                parsed_date = ref_today.isoformat()
        if parsed_date > max_future_date:
            raise ValidationError(
                "DATE_IN_FUTURE",
                f"invoiceDate ({parsed_date}) cannot be more than 1 day in the future.",
            )
        validated["invoiceDate"] = parsed_date

    if "category" in raw or not partial:
        raw_cat = raw.get("category")
        if raw_cat is None or str(raw_cat).strip() == "":
            validated["category"] = None
        else:
            matched, _ = match_allowed_category(raw_cat, allowed_categories)
            validated["category"] = matched

    if "paymentMethod" in raw or not partial:
        raw_pm = raw.get("paymentMethod")
        if raw_pm is None or str(raw_pm).strip() == "":
            validated["paymentMethod"] = "UNKNOWN"
        else:
            validated["paymentMethod"] = validate_payment_method(raw_pm)

    if "tags" in raw or not partial:
        raw_tags = raw.get("tags")
        validated["tags"] = validate_tags([] if raw_tags is None else raw_tags)

    if "expenseType" in raw or not partial:
        raw_type = raw.get("expenseType")
        validated["expenseType"] = (
            validate_expense_type(raw_type) if raw_type is not None and raw_type != "" else None
        )

    if "notes" in raw or not partial:
        raw_notes = raw.get("notes")
        validated["notes"] = validate_notes(raw_notes) if raw_notes not in (None, "") else None

    return validated
