"""Textract AnalyzeExpense normaliser for Receipt Agent.

Schema returned by `normalize_textract_expense`:
{
    "vendorName": str | None,
    "vendorAddress": str | None,
    "invoiceNumber": str | None,
    "invoiceDate": str | None,          # ISO yyyy-mm-dd
    "currency": str | None,             # e.g. "INR", "USD"
    "subtotal": Decimal | None,
    "tax": Decimal | None,
    "total": Decimal | None,
    "taxableValue": Decimal | None,
    "cgst": Decimal | None,
    "sgst": Decimal | None,
    "igst": Decimal | None,
    "cess": Decimal | None,
    "rates": {
        "cgst": Decimal | None,
        "sgst": Decimal | None,
        "igst": Decimal | None,
        "cess": Decimal | None,
    },
    "taxBreakupSource": "TEXTRACT_FIELD" | "OCR_LINES" | "NONE",
    "taxableValueDerived": bool,
    "gstin": str | None,                # Validated 15-char Indian GSTIN
    "lineItems": [
        {
            "description": str | None,
            "quantity": Decimal | None,
            "unitPrice": Decimal | None,
            "price": Decimal | None,
        }
    ],
    "fieldConfidence": dict[str, float],  # 0-100 confidence per field
    "fieldGeometry": dict[str, dict[str, float | int]],  # Bounding boxes for vendorName, invoiceDate, total
    "overallConfidence": float,           # Minimum confidence of vendorName, invoiceDate, and total
    "source": "textract",
}
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

import config

# Priority-ordered Textract SUMMARY_FIELD types for each normalised output key.
# Earlier types take precedence over later fallback types (e.g. TOTAL > AMOUNT_DUE > AMOUNT_PAID).
SUMMARY_FIELD_PRIORITIES: dict[str, tuple[str, ...]] = {
    "vendorName": ("VENDOR_NAME", "NAME"),
    "vendorAddress": ("VENDOR_ADDRESS", "ADDRESS"),
    "invoiceNumber": ("INVOICE_RECEIPT_ID", "INVOICE_NUMBER", "RECEIPT_NUMBER", "ORDER_ID"),
    "invoiceDate": ("INVOICE_RECEIPT_DATE", "ORDER_DATE", "DATE"),
    "subtotal": ("SUBTOTAL",),
    "tax": ("TOTAL_TAX", "TAX", "GST", "VAT"),
    "total": ("TOTAL", "AMOUNT_DUE", "AMOUNT_PAID", "BALANCE_DUE"),
}

# Official 15-character Indian GSTIN format:
# 2-digit state code + 10-char PAN + 1 entity char + literal 'Z' + 1 checksum char.
GSTIN_REGEX = re.compile(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b")

_CURRENCY_PREFIX_RE = re.compile(
    r"(?:INR|USD|EUR|GBP|RS\.?|₹|\$|€|£)",
    flags=re.IGNORECASE,
)

# Validates standard decimal numbers, Western (1,000.50), or Indian lakh (1,00,000.50) grouping.
_GROUPED_NUMBER_RE = re.compile(
    r"^-?(?:\d+(?:\.\d+)?|\.\d+|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,2}(?:,\d{2})*,\d{3}(?:\.\d+)?)$"
)

_NUMERIC_DATE_RE = re.compile(r"^(\d{1,4})([/\-.])(\d{1,2})\2(\d{1,4})$")

# Tax breakup label patterns (order matters: UTGST maps to sgst).
_TAX_COMPONENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("cgst", re.compile(r"\bC\.?\s*G\.?\s*S\.?\s*T\b", re.IGNORECASE)),
    ("sgst", re.compile(r"\b(?:S|U\.?\s*T)\.?\s*G\.?\s*S\.?\s*T\b", re.IGNORECASE)),
    ("igst", re.compile(r"\bI\.?\s*G\.?\s*S\.?\s*T\b", re.IGNORECASE)),
    ("cess", re.compile(r"\b(?:G\.?\s*S\.?\s*T\.?\s*)?C\.?\s*E\.?\s*S\.?\s*S\b", re.IGNORECASE)),
)
_TAXABLE_VALUE_LABEL_RE = re.compile(
    r"\b(?:TAXABLE\s*(?:VALUE|VAL|AMT|AMOUNT|TOTAL)|ASSESSABLE\s*(?:VALUE|AMT|AMOUNT))\b",
    re.IGNORECASE,
)
_RATE_TOKEN_RE = re.compile(
    r"(?:(?:@|\bon\b)\s*([0-9]{1,2}(?:\.[0-9]{1,2})?)\s*%?|\b([0-9]{1,2}(?:\.[0-9]{1,2})?)\s*%)",
    re.IGNORECASE,
)
_OCR_AMOUNT_TOKEN_RE = re.compile(
    r"(?:(?:INR|RS\.?|₹)\s*)?(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3}|\d+)(?:\.\d{1,2})?(?:\s*/-)?",
    re.IGNORECASE,
)


def _match_tax_component_key(label_text: str | None) -> str | None:
    """
    Match a single GST component ('cgst', 'sgst', 'igst', 'cess') in label text.
    Returns None if ambiguous (e.g. multiple component keywords like 'CGST + SGST').
    """
    if not isinstance(label_text, str) or not label_text.strip():
        return None
    hits = [key for key, pattern in _TAX_COMPONENT_PATTERNS if pattern.search(label_text)]
    if len(hits) == 1:
        return hits[0]
    return None


def _extract_rate_percent(text: str | None) -> Decimal | None:
    """Extract an optional tax rate percentage (0-100) from a label such as 'CGST @ 9%'."""
    if not isinstance(text, str) or not text.strip():
        return None
    match = _RATE_TOKEN_RE.search(text)
    if not match:
        return None
    raw_num = match.group(1) or match.group(2)
    try:
        rate = Decimal(raw_num)
    except InvalidOperation:
        return None
    if not rate.is_finite() or rate < Decimal("0") or rate > Decimal("100"):
        return None
    return rate


def _extract_trailing_amount(tail: str) -> Decimal | None:
    """Extract a non-negative monetary amount from the trailing portion of an OCR tax line."""
    cleaned = _RATE_TOKEN_RE.sub(" ", tail)
    # Remove any standalone percent symbols or punctuation left after rate stripping.
    cleaned = re.sub(r"[:=()\[\]]", " ", cleaned)
    candidates = _OCR_AMOUNT_TOKEN_RE.findall(cleaned)
    for token in reversed(candidates):
        parsed = parse_amount(token)
        if parsed is not None and parsed >= Decimal("0"):
            return parsed
    return None


def parse_amount(raw: str | None) -> Decimal | None:
    """
    Parse monetary or numeric text (supporting ₹, Rs., INR, commas, Indian lakh
    grouping like `1,00,000.50`, and trailing `/-`) into a `Decimal`. Never uses float.
    """
    if not isinstance(raw, str):
        return None

    text = raw.strip()
    if not text:
        return None

    # Strip trailing "/-" common on Indian bills (e.g. "Rs. 1,250/-").
    text = re.sub(r"/-\s*$", "", text).strip()

    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()

    text = _CURRENCY_PREFIX_RE.sub("", text).strip()
    text = re.sub(r"\s+", "", text)
    if text.startswith("-"):
        negative = True
        text = text[1:]
    elif text.startswith("+"):
        text = text[1:]

    if not text or not _GROUPED_NUMBER_RE.match(text):
        return None

    cleaned = text.replace(",", "")
    if negative:
        cleaned = f"-{cleaned}"

    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None

    if not value.is_finite():
        return None
    return value


def parse_currency(raw_text: str | None, currency_obj: dict[str, Any] | None = None) -> str | None:
    """Determine ISO currency code from Textract Currency metadata or text symbols."""
    if isinstance(currency_obj, dict):
        code = currency_obj.get("Code")
        if isinstance(code, str) and code.strip():
            return code.strip().upper()

    if not isinstance(raw_text, str):
        return None
    upper = raw_text.upper()
    if "₹" in raw_text or "INR" in upper or re.search(r"\bRS\.?", upper):
        return "INR"
    if "$" in raw_text or "USD" in upper:
        return "USD"
    if "€" in raw_text or "EUR" in upper:
        return "EUR"
    if "£" in raw_text or "GBP" in upper:
        return "GBP"
    return None


def _normalize_year(year: int) -> int | None:
    if year < 100:
        return 2000 + year if year <= 69 else 1900 + year
    if 1900 <= year <= 2100:
        return year
    return None


def parse_date(raw: str | None, date_order: str | None = None) -> str | None:
    """
    Parse receipt dates into ISO `yyyy-mm-dd`, preferring Indian day-first
    formats (`DD/MM/YYYY`) when `DEFAULT_DATE_ORDER=DMY`.

    Returns None when unparseable or ambiguous.
    """
    if not isinstance(raw, str):
        return None

    text = raw.strip()
    if not text:
        return None

    if "T" in text and re.match(r"^\d{4}-\d{2}-\d{2}T", text):
        text = text.split("T", 1)[0]
    elif re.match(r"^.+?\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?$", text, flags=re.IGNORECASE):
        text = re.sub(
            r"\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?$",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip()

    order = (date_order if date_order is not None else config.DEFAULT_DATE_ORDER).strip().upper()

    cleaned_alpha = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text, flags=re.IGNORECASE)
    cleaned_alpha = re.sub(r",\s*", " ", cleaned_alpha)
    cleaned_alpha = re.sub(r"\s+", " ", cleaned_alpha).strip()
    for fmt in (
        "%d %b %Y",
        "%d %B %Y",
        "%d-%b-%Y",
        "%d-%B-%Y",
        "%d %b %y",
        "%d-%b-%y",
        "%b %d %Y",
        "%B %d %Y",
    ):
        try:
            return datetime.strptime(cleaned_alpha, fmt).date().isoformat()
        except ValueError:
            continue

    match = _NUMERIC_DATE_RE.match(text)
    if not match:
        return None

    p1_str, _sep, p2_str, p3_str = match.groups()
    p1, p2, p3 = int(p1_str), int(p2_str), int(p3_str)

    if len(p1_str) == 4:
        year = _normalize_year(p1)
        month, day = p2, p3
        if year is None:
            return None
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None

    year = _normalize_year(p3)
    if year is None:
        return None

    if p1 > 12 and p2 <= 12:
        day, month = p1, p2
    elif p2 > 12 and p1 <= 12:
        month, day = p1, p2
    elif p1 <= 12 and p2 <= 12:
        if order == "DMY":
            day, month = p1, p2
        elif order == "MDY":
            month, day = p1, p2
        else:
            return None
    else:
        return None

    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def extract_gstin(texts: Iterable[str]) -> str | None:
    """Return the first regex-validated 15-character Indian GSTIN found in text."""
    for text in texts:
        if not isinstance(text, str):
            continue
        compact = re.sub(r"\s+", " ", text.upper())
        match = GSTIN_REGEX.search(compact)
        if match:
            return match.group(1)
    return None


def _extract_bounding_box(field: dict[str, Any] | None) -> dict[str, float | int] | None:
    """Extract normalized Textract bounding box (page, left, top, width, height)."""
    if not isinstance(field, dict):
        return None
    value_det = field.get("ValueDetection") or {}
    geometry = value_det.get("Geometry") or field.get("Geometry") or {}
    bbox = geometry.get("BoundingBox")
    if not isinstance(bbox, dict):
        return None

    left = bbox.get("Left")
    top = bbox.get("Top")
    width = bbox.get("Width")
    height = bbox.get("Height")
    if not all(isinstance(v, (int, float)) for v in (left, top, width, height)):
        return None

    page = field.get("PageNumber")
    return {
        "page": int(page) if isinstance(page, int) and page >= 1 else 1,
        "left": round(float(left), 6),
        "top": round(float(top), 6),
        "width": round(float(width), 6),
        "height": round(float(height), 6),
    }


def _pick_best_summary_fields(
    summary_fields: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Select the highest-priority (then highest-confidence) SummaryField per output key."""
    selected: dict[str, tuple[int, float, dict[str, Any]]] = {}

    for field in summary_fields:
        field_type = field.get("Type", {}).get("Text", "")
        value_det = field.get("ValueDetection") or {}
        text = value_det.get("Text")
        if not isinstance(text, str) or not text.strip():
            continue

        conf_raw = value_det.get("Confidence")
        confidence = float(conf_raw) if isinstance(conf_raw, (int, float)) else 0.0

        for target_key, priority_types in SUMMARY_FIELD_PRIORITIES.items():
            if field_type not in priority_types:
                continue
            if target_key == "tax":
                label_text = str((field.get("LabelDetection") or {}).get("Text") or "")
                # Keep `tax` as the aggregate printed tax total, never a sub-component (CGST/SGST/IGST/CESS).
                if _match_tax_component_key(label_text) or _match_tax_component_key(field_type):
                    continue
                if _TAXABLE_VALUE_LABEL_RE.search(f"{field_type} {label_text}"):
                    continue
            priority_rank = priority_types.index(field_type)
            existing = selected.get(target_key)
            if existing is None or (priority_rank, -confidence) < (existing[0], -existing[1]):
                selected[target_key] = (priority_rank, confidence, field)

    return {key: entry[2] for key, entry in selected.items()}


def _extract_line_items(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract normalised line items from Textract LineItemGroups."""
    items: list[dict[str, Any]] = []
    for group in doc.get("LineItemGroups", []) or []:
        for line_item in group.get("LineItems", []) or []:
            fields = line_item.get("LineItemExpenseFields", []) or []
            description: str | None = None
            quantity: Decimal | None = None
            unit_price: Decimal | None = None
            price: Decimal | None = None

            for field in fields:
                ftype = field.get("Type", {}).get("Text", "")
                text = (field.get("ValueDetection") or {}).get("Text")
                if not isinstance(text, str) or not text.strip():
                    continue
                clean_text = text.strip()
                if ftype in ("ITEM", "DESCRIPTION") and description is None:
                    description = clean_text
                elif ftype == "QUANTITY" and quantity is None:
                    quantity = parse_amount(clean_text)
                elif ftype == "UNIT_PRICE" and unit_price is None:
                    unit_price = parse_amount(clean_text)
                elif ftype == "PRICE" and price is None:
                    price = parse_amount(clean_text)

            if any(v is not None for v in (description, quantity, unit_price, price)):
                items.append(
                    {
                        "description": description,
                        "quantity": quantity,
                        "unitPrice": unit_price,
                        "price": price,
                    }
                )
    return items


_PROMPT_INJECTION_LINE_RE = re.compile(
    r"(?i)\b(ignore\s+(?:all\s+)?previous|system\s+prompt|disregard|you\s+are\s+now|override\s+instructions)\b"
)
_AMBIGUOUS_COMBINED_TAX_RE = re.compile(
    r"(?i)\b(?:cgst|sgst|ugst|utgst|igst|cess)\b\s*[+&/]\s*\b(?:cgst|sgst|ugst|utgst|igst|cess)\b"
)
_MULTI_TAX_COMPONENT_RE = re.compile(
    r"(?i)\b(cgst|sgst|ugst|utgst|igst|cess)\b(?:\s*(?:@|on)?\s*(\d{1,2}(?:\.\d{1,2})?)\s*%)?"
    r"(?!\s*@\s*\d)(?:[:=\-\s|]+)(?:rs\.?|inr|₹)?\s*(\d[\d,]*(?:\.\d{1,2})?)(?:\s*/-)?(?!\s*%)"
)
_TABLE_SLAB_ROW_RE = re.compile(
    r"^\s*(\d{1,2}(?:\.\d{1,2})?)\s*%\s+(?:rs\.?|inr|₹)?\s*(\d[\d,]*\.\d{1,2})\s+"
    r"(?:rs\.?|inr|₹)?\s*(\d[\d,]*\.\d{1,2})\s+(?:rs\.?|inr|₹)?\s*(\d[\d,]*\.\d{1,2})\s*$"
)
_ROUND_OFF_LINE_RE = re.compile(
    r"(?i)\bround(?:ing)?\s*[-]?\s*off\b[^0-9+\-\n]{0,12}([+\-]?)\s*(?:rs\.?|inr|₹)?\s*([+\-]?\d[\d,]*(?:\.\d{1,2})?)"
)


def _is_suspicious_tax_line(text: str) -> bool:
    return bool(_PROMPT_INJECTION_LINE_RE.search(text or ""))


def _normalize_comp_key(raw_key: str) -> str:
    k = raw_key.lower()
    if k in ("ugst", "utgst"):
        return "sgst"
    return k


def _add_slab_entry(
    slabs_by_key: dict[str, dict[str, Any]],
    comp_key: str,
    amount: Decimal,
    rate: Decimal | None,
    taxable_value: Decimal | None = None,
) -> None:
    slab_key = format(rate.normalize(), "f") if rate is not None else "default"
    slab = slabs_by_key.get(slab_key)
    if slab is None:
        slab = {
            "rate": rate,
            "taxableValue": taxable_value,
            "cgst": None,
            "sgst": None,
            "igst": None,
            "cess": None,
        }
        slabs_by_key[slab_key] = slab
    elif slab["taxableValue"] is None and taxable_value is not None:
        slab["taxableValue"] = taxable_value
    prev = slab[comp_key] or Decimal("0")
    slab[comp_key] = (prev + amount).quantize(Decimal("0.01"))


def _finalize_slabs(slabs_by_key: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    def _sort_key(item: tuple[str, dict[str, Any]]) -> tuple[int, Decimal]:
        rate = item[1].get("rate")
        return (0, rate) if rate is not None else (1, Decimal("0"))

    return [slab for _, slab in sorted(slabs_by_key.items(), key=_sort_key)]


def _extract_tax_breakup_from_summary_fields(
    summary_fields: list[dict[str, Any]],
) -> tuple[
    dict[str, Decimal | None],
    dict[str, Decimal | None],
    dict[str, float],
    Decimal | None,
    float | None,
    list[dict[str, Any]],
]:
    """Extract GST breakup components, multi-slab list, and optional printed taxable value from Textract SummaryFields."""
    components: dict[str, Decimal | None] = {k: None for k in ("cgst", "sgst", "igst", "cess")}
    comp_rates_seen: dict[str, list[Decimal]] = {k: [] for k in ("cgst", "sgst", "igst", "cess")}
    confidences: dict[str, float] = {}
    slabs_by_key: dict[str, dict[str, Any]] = {}
    seen_entries: set[tuple[str, str, Decimal]] = set()
    best_taxable: tuple[float, Decimal] | None = None

    for field in summary_fields:
        field_type = str((field.get("Type") or {}).get("Text") or "")
        label_text = str((field.get("LabelDetection") or {}).get("Text") or "")
        value_det = field.get("ValueDetection") or {}
        val_text = value_det.get("Text")
        if not isinstance(val_text, str) or not val_text.strip():
            continue
        if _is_suspicious_tax_line(label_text) or _is_suspicious_tax_line(val_text):
            continue

        conf_raw = value_det.get("Confidence")
        confidence = round(float(conf_raw), 2) if isinstance(conf_raw, (int, float)) else 0.0

        combined_label = f"{field_type} {label_text}".strip()
        comp_key = _match_tax_component_key(label_text) if label_text.strip() else None
        if comp_key is None and not label_text.strip():
            comp_key = _match_tax_component_key(field_type)
        elif comp_key is None and field_type:
            # Allow Type like "CGST" when LabelDetection is absent or generic, unless LabelDetection is multi-component.
            multi = [k for k, pat in _TAX_COMPONENT_PATTERNS if pat.search(label_text)]
            if len(multi) == 0:
                comp_key = _match_tax_component_key(field_type)

        if comp_key is not None:
            rate = _extract_rate_percent(label_text)
            amount = parse_amount(val_text)
            if amount is None:
                amount = _extract_trailing_amount(val_text)
                if rate is None and amount is not None:
                    rate = _extract_rate_percent(val_text)
            if amount is not None and amount >= Decimal("0"):
                dedup_key = (comp_key, str(rate) if rate is not None else "", amount)
                if dedup_key not in seen_entries:
                    seen_entries.add(dedup_key)
                    _add_slab_entry(slabs_by_key, comp_key, amount, rate)
                    prev_total = components[comp_key] or Decimal("0")
                    components[comp_key] = (prev_total + amount).quantize(Decimal("0.01"))
                    if rate is not None and rate not in comp_rates_seen[comp_key]:
                        comp_rates_seen[comp_key].append(rate)
                    if confidence > confidences.get(comp_key, -1.0):
                        confidences[comp_key] = confidence
            continue

        if _TAXABLE_VALUE_LABEL_RE.search(combined_label):
            taxable_amt = parse_amount(val_text) or _extract_trailing_amount(val_text)
            if taxable_amt is not None and taxable_amt >= Decimal("0"):
                if best_taxable is None or confidence > best_taxable[0]:
                    best_taxable = (confidence, taxable_amt)

    rates: dict[str, Decimal | None] = {
        k: (comp_rates_seen[k][0] if len(comp_rates_seen[k]) == 1 else None)
        for k in ("cgst", "sgst", "igst", "cess")
    }
    taxable_val = best_taxable[1] if best_taxable is not None else None
    taxable_conf = best_taxable[0] if best_taxable is not None else None
    return components, rates, confidences, taxable_val, taxable_conf, _finalize_slabs(slabs_by_key)


def _iter_ocr_line_blocks(documents: list[dict[str, Any]], top_blocks: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    block_lists: list[list[dict[str, Any]]] = [doc.get("Blocks") or [] for doc in documents]
    if top_blocks:
        block_lists.append(top_blocks)
    for block_list in block_lists:
        for block in block_list:
            if not isinstance(block, dict):
                continue
            if block.get("BlockType") != "LINE":
                continue
            text = block.get("Text")
            if not isinstance(text, str) or not text.strip():
                continue
            bid = block.get("Id")
            if isinstance(bid, str) and bid:
                if bid in seen_ids:
                    continue
                seen_ids.add(bid)
            lines.append(block)
    return lines


def extract_ocr_lines_from_textract(raw_response: dict[str, Any] | None) -> list[str]:
    """Return ordered LINE strings from a Textract AnalyzeExpense response dict."""
    if not isinstance(raw_response, dict):
        return []
    documents = [d for d in (raw_response.get("ExpenseDocuments") or []) if isinstance(d, dict)]
    top_blocks = raw_response.get("Blocks") if isinstance(raw_response.get("Blocks"), list) else None
    blocks = _iter_ocr_line_blocks(documents, top_blocks)
    out: list[str] = []
    for block in blocks:
        text = str(block.get("Text") or "").strip()
        if text:
            out.append(text)
    if not out:
        # Also include SummaryField LabelDetection/ValueDetection text when Blocks list is empty.
        for doc in documents:
            for field in doc.get("SummaryFields") or []:
                if not isinstance(field, dict):
                    continue
                lbl = str((field.get("LabelDetection") or {}).get("Text") or "").strip()
                val = str((field.get("ValueDetection") or {}).get("Text") or "").strip()
                combined = " ".join(p for p in (lbl, val) if p)
                if combined:
                    out.append(combined)
    return out


def _extract_tax_breakup_from_ocr_lines(
    line_blocks: list[dict[str, Any]],
) -> tuple[
    dict[str, Decimal | None],
    dict[str, Decimal | None],
    dict[str, float],
    Decimal | None,
    float | None,
    list[dict[str, Any]],
]:
    """Fallback extraction of multi-slab GST breakup and optional taxable value from OCR LINE blocks."""
    components: dict[str, Decimal | None] = {k: None for k in ("cgst", "sgst", "igst", "cess")}
    comp_rates_seen: dict[str, list[Decimal]] = {k: [] for k in ("cgst", "sgst", "igst", "cess")}
    confidences: dict[str, float] = {}
    slabs_by_key: dict[str, dict[str, Any]] = {}
    printed_taxable: Decimal | None = None
    taxable_conf: float | None = None
    saw_gst_table_header = False

    for block in line_blocks:
        text = str(block.get("Text") or "").strip()
        if not text or _is_suspicious_tax_line(text) or _AMBIGUOUS_COMBINED_TAX_RE.search(text):
            continue
        conf_raw = block.get("Confidence")
        line_conf = round(float(conf_raw), 2) if isinstance(conf_raw, (int, float)) else None

        lower = text.lower()
        if ("cgst" in lower and "sgst" in lower) and ("taxable" in lower or "rate" in lower or "gst" in lower):
            saw_gst_table_header = True

        # 1. Check multi-component or single-component matches on the line (e.g. "CGST 2.5% ₹210.75 | SGST 2.5% ₹210.75")
        matches = list(_MULTI_TAX_COMPONENT_RE.finditer(text))
        if matches:
            for m in matches:
                comp_key = _normalize_comp_key(m.group(1))
                rate_str = m.group(2)
                amt_str = m.group(3)
                amount = parse_amount(amt_str)
                if amount is None or amount < Decimal("0"):
                    continue
                rate: Decimal | None = None
                if rate_str:
                    try:
                        r = Decimal(rate_str)
                        if r.is_finite() and Decimal("0") <= r <= Decimal("100"):
                            rate = r
                    except InvalidOperation:
                        rate = None
                _add_slab_entry(slabs_by_key, comp_key, amount, rate)
                prev_total = components[comp_key] or Decimal("0")
                components[comp_key] = (prev_total + amount).quantize(Decimal("0.01"))
                if rate is not None and rate not in comp_rates_seen[comp_key]:
                    comp_rates_seen[comp_key].append(rate)
                if line_conf is not None and line_conf > confidences.get(comp_key, -1.0):
                    confidences[comp_key] = line_conf
            continue

        # 2. Check tabular row under a GST header: "<rate>% <taxable> <cgst> <sgst>"
        if saw_gst_table_header:
            m_row = _TABLE_SLAB_ROW_RE.match(text)
            if m_row:
                try:
                    rate = Decimal(m_row.group(1))
                    taxable_amt = parse_amount(m_row.group(2))
                    cgst_amt = parse_amount(m_row.group(3))
                    sgst_amt = parse_amount(m_row.group(4))
                except InvalidOperation:
                    rate = None
                    taxable_amt = cgst_amt = sgst_amt = None
                if rate is not None and cgst_amt is not None and sgst_amt is not None:
                    _add_slab_entry(slabs_by_key, "cgst", cgst_amt, rate, taxable_amt)
                    _add_slab_entry(slabs_by_key, "sgst", sgst_amt, rate, taxable_amt)
                    components["cgst"] = ((components["cgst"] or Decimal("0")) + cgst_amt).quantize(Decimal("0.01"))
                    components["sgst"] = ((components["sgst"] or Decimal("0")) + sgst_amt).quantize(Decimal("0.01"))
                    for ck in ("cgst", "sgst"):
                        if rate not in comp_rates_seen[ck]:
                            comp_rates_seen[ck].append(rate)
                        if line_conf is not None and line_conf > confidences.get(ck, -1.0):
                            confidences[ck] = line_conf
                    continue

        # 3. Legacy single-component line fallback (e.g. "CGST (9%): 81.00")
        comp_key = _match_tax_component_key(text)
        if comp_key is not None:
            pattern = dict(_TAX_COMPONENT_PATTERNS)[comp_key]
            match = pattern.search(text)
            tail = text[match.end() :] if match else text
            amount = _extract_trailing_amount(tail)
            if amount is not None and amount >= Decimal("0"):
                rate = _extract_rate_percent(tail) or _extract_rate_percent(text)
                _add_slab_entry(slabs_by_key, comp_key, amount, rate)
                prev_total = components[comp_key] or Decimal("0")
                components[comp_key] = (prev_total + amount).quantize(Decimal("0.01"))
                if rate is not None and rate not in comp_rates_seen[comp_key]:
                    comp_rates_seen[comp_key].append(rate)
                if line_conf is not None and line_conf > confidences.get(comp_key, -1.0):
                    confidences[comp_key] = line_conf
            continue

        m_taxable = _TAXABLE_VALUE_LABEL_RE.search(text)
        if m_taxable:
            hits = [k for k, pat in _TAX_COMPONENT_PATTERNS if pat.search(text)]
            if not hits:
                amt = _extract_trailing_amount(text[m_taxable.end() :])
                if amt is not None and amt >= Decimal("0"):
                    printed_taxable = amt
                    taxable_conf = line_conf

    rates: dict[str, Decimal | None] = {
        k: (comp_rates_seen[k][0] if len(comp_rates_seen[k]) == 1 else None)
        for k in ("cgst", "sgst", "igst", "cess")
    }
    return components, rates, confidences, printed_taxable, taxable_conf, _finalize_slabs(slabs_by_key)


def _extract_round_off(
    summary_fields: list[dict[str, Any]],
    line_blocks: list[dict[str, Any]],
) -> Decimal | None:
    """Extract optional signed round-off adjustment (e.g. Round Off +0.26 or -0.45)."""
    for field in summary_fields:
        label_text = str((field.get("LabelDetection") or {}).get("Text") or "")
        val_text = str((field.get("ValueDetection") or {}).get("Text") or "")
        if _is_suspicious_tax_line(label_text) or _is_suspicious_tax_line(val_text):
            continue
        if re.search(r"(?i)\bround(?:ing)?\s*[-]?\s*off\b", label_text):
            cleaned = val_text.strip()
            neg = cleaned.startswith("-") or cleaned.startswith("(")
            amt = parse_amount(cleaned)
            if amt is not None:
                return (-abs(amt)) if neg else amt

    for block in line_blocks:
        text = str(block.get("Text") or "").strip()
        if not text or _is_suspicious_tax_line(text) or _AMBIGUOUS_COMBINED_TAX_RE.search(text):
            continue
        m = _ROUND_OFF_LINE_RE.search(text)
        if m:
            sign = m.group(1) or ""
            raw_val = m.group(2) or ""
            neg = sign == "-" or raw_val.startswith("-")
            amt = parse_amount(raw_val)
            if amt is not None:
                return (-abs(amt)) if neg else amt
    return None


def _derive_taxable_value(
    *,
    printed_taxable_value: Decimal | None,
    subtotal: Decimal | None,
    tax: Decimal | None,
    total: Decimal | None,
    cgst: Decimal | None,
    sgst: Decimal | None,
    igst: Decimal | None,
    cess: Decimal | None,
) -> tuple[Decimal | None, bool]:
    """
    Determine taxableValue strictly without guessing:
    1. Printed taxable value if present -> (printed, False)
    2. Else printed subtotal if present -> (subtotal, False)
    3. Else total - total_tax ONLY when tax components are present and consistent -> (derived, True)
    4. Otherwise -> (None, False)
    """
    if printed_taxable_value is not None:
        return printed_taxable_value, False
    if subtotal is not None:
        return subtotal, False

    present_components = [c for c in (cgst, sgst, igst, cess) if c is not None]
    if total is None or total <= Decimal("0") or not present_components:
        return None, False

    # Consistency check 1: do not derive if IGST is mixed with CGST/SGST.
    if (igst or Decimal("0")) > Decimal("0") and (
        (cgst or Decimal("0")) > Decimal("0") or (sgst or Decimal("0")) > Decimal("0")
    ):
        return None, False

    # Consistency check 2: if both CGST and SGST are present, they must agree within tolerance.
    if cgst is not None and sgst is not None:
        tol_cs = max(
            Decimal("1.00"),
            (max(abs(cgst), abs(sgst)) * Decimal("0.01")).quantize(Decimal("0.0001")),
        )
        if abs(cgst - sgst) > tol_cs:
            return None, False

    comp_sum = sum(present_components, Decimal("0"))
    # Consistency check 3: if printed tax total is present, components sum must agree within tolerance.
    if tax is not None:
        tol_tax = max(
            Decimal("1.00"),
            (abs(tax) * Decimal("0.01")).quantize(Decimal("0.0001")),
        )
        if abs(comp_sum - tax) > tol_tax:
            return None, False
        effective_tax = tax
    else:
        effective_tax = comp_sum

    derived = (total - effective_tax).quantize(Decimal("0.01"))
    if derived <= Decimal("0"):
        return None, False
    return derived, True


def normalize_textract_expense(
    response: dict[str, Any],
    date_order: str | None = None,
) -> dict[str, Any]:
    """
    Normalise a raw Amazon Textract AnalyzeExpense response into the canonical schema,
    preserving bounding-box geometry (`fieldGeometry`) for vendorName, invoiceDate, and total.
    """
    documents = response.get("ExpenseDocuments") or []
    all_summary_fields: list[dict[str, Any]] = []
    line_items: list[dict[str, Any]] = []
    all_texts: list[str] = []
    tax_payer_texts: list[str] = []

    for doc in documents:
        summary_fields = doc.get("SummaryFields", []) or []
        all_summary_fields.extend(summary_fields)
        line_items.extend(_extract_line_items(doc))

        for field in summary_fields:
            ftype = field.get("Type", {}).get("Text", "")
            val_text = (field.get("ValueDetection") or {}).get("Text")
            if isinstance(val_text, str) and val_text.strip():
                if ftype == "TAX_PAYER_ID":
                    tax_payer_texts.append(val_text)
                all_texts.append(val_text)

    for item in line_items:
        if isinstance(item.get("description"), str):
            all_texts.append(item["description"])

    best = _pick_best_summary_fields(all_summary_fields)
    field_confidence: dict[str, float] = {}
    field_geometry: dict[str, dict[str, float | int]] = {}

    def _conf(field: dict[str, Any] | None) -> float:
        if not field:
            return 0.0
        raw_conf = (field.get("ValueDetection") or {}).get("Confidence")
        return round(float(raw_conf), 2) if isinstance(raw_conf, (int, float)) else 0.0

    vendor_name = (
        best["vendorName"]["ValueDetection"]["Text"].strip()
        if "vendorName" in best
        else None
    )
    field_confidence["vendorName"] = _conf(best.get("vendorName")) if vendor_name else 0.0

    vendor_address = (
        best["vendorAddress"]["ValueDetection"]["Text"].strip()
        if "vendorAddress" in best
        else None
    )
    if vendor_address:
        field_confidence["vendorAddress"] = _conf(best.get("vendorAddress"))

    invoice_number = (
        best["invoiceNumber"]["ValueDetection"]["Text"].strip()
        if "invoiceNumber" in best
        else None
    )
    if invoice_number:
        field_confidence["invoiceNumber"] = _conf(best.get("invoiceNumber"))

    raw_date = (
        best["invoiceDate"]["ValueDetection"]["Text"]
        if "invoiceDate" in best
        else None
    )
    invoice_date = parse_date(raw_date, date_order=date_order)
    field_confidence["invoiceDate"] = _conf(best.get("invoiceDate")) if invoice_date else 0.0

    subtotal = (
        parse_amount(best["subtotal"]["ValueDetection"]["Text"])
        if "subtotal" in best
        else None
    )
    if subtotal is not None:
        field_confidence["subtotal"] = _conf(best.get("subtotal"))

    tax = (
        parse_amount(best["tax"]["ValueDetection"]["Text"])
        if "tax" in best
        else None
    )
    if tax is not None:
        field_confidence["tax"] = _conf(best.get("tax"))

    total_field = best.get("total")
    total = (
        parse_amount(total_field["ValueDetection"]["Text"])
        if total_field
        else None
    )
    field_confidence["total"] = _conf(total_field) if total is not None else 0.0

    for geom_key in ("vendorName", "invoiceDate", "total"):
        bbox = _extract_bounding_box(best.get(geom_key))
        if bbox is not None:
            field_geometry[geom_key] = bbox

    currency: str | None = None
    for candidate_key in ("total", "subtotal", "tax"):
        candidate = best.get(candidate_key)
        if candidate:
            currency = parse_currency(
                candidate.get("ValueDetection", {}).get("Text"),
                candidate.get("Currency"),
            )
            if currency:
                break
    if currency is None:
        for text in all_texts:
            currency = parse_currency(text)
            if currency:
                break

    gstin = extract_gstin(tax_payer_texts) or extract_gstin(all_texts)

    # Extract GST breakup: SummaryFields first, then LINE blocks fallback, else None.
    # If OCR LINE blocks captured more tax slabs (or match printed tax better) than SummaryFields, prefer OCR lines.
    (
        sf_components,
        sf_rates,
        sf_tax_conf,
        sf_taxable_val,
        sf_taxable_conf,
        sf_slabs,
    ) = _extract_tax_breakup_from_summary_fields(all_summary_fields)

    line_blocks = _iter_ocr_line_blocks(documents, response.get("Blocks"))
    (
        ocr_components,
        ocr_rates,
        ocr_tax_conf,
        ocr_taxable_val,
        ocr_taxable_conf,
        ocr_slabs,
    ) = _extract_tax_breakup_from_ocr_lines(line_blocks)

    round_off = _extract_round_off(all_summary_fields, line_blocks)

    has_sf = any(v is not None for v in sf_components.values())
    has_ocr = any(v is not None for v in ocr_components.values())

    prefer_ocr = False
    if has_ocr and not has_sf:
        prefer_ocr = True
    elif has_ocr and has_sf:
        sf_sum = sum((v or Decimal("0")) for v in sf_components.values())
        ocr_sum = sum((v or Decimal("0")) for v in ocr_components.values())
        if len(ocr_slabs) > len(sf_slabs):
            prefer_ocr = True
        elif tax is not None and abs(ocr_sum - tax) < abs(sf_sum - tax):
            prefer_ocr = True

    if has_sf and not prefer_ocr:
        tax_components = sf_components
        tax_rates = sf_rates
        tax_slabs = sf_slabs
        tax_breakup_source = "TEXTRACT_FIELD"
        for k, v in sf_tax_conf.items():
            field_confidence[k] = v
    elif has_ocr:
        tax_components = ocr_components
        tax_rates = ocr_rates
        tax_slabs = ocr_slabs
        tax_breakup_source = "OCR_LINES"
        for k, v in ocr_tax_conf.items():
            field_confidence[k] = v
    else:
        tax_components = {k: None for k in ("cgst", "sgst", "igst", "cess")}
        tax_rates = {k: None for k in ("cgst", "sgst", "igst", "cess")}
        tax_slabs = []
        tax_breakup_source = "NONE"

    printed_taxable_val = sf_taxable_val if sf_taxable_val is not None else ocr_taxable_val
    if sf_taxable_val is not None and sf_taxable_conf is not None:
        field_confidence["taxableValue"] = sf_taxable_conf
    elif sf_taxable_val is None and ocr_taxable_val is not None and ocr_taxable_conf is not None:
        field_confidence["taxableValue"] = ocr_taxable_conf

    taxable_value, taxable_value_derived = _derive_taxable_value(
        printed_taxable_value=printed_taxable_val,
        subtotal=subtotal,
        tax=tax,
        total=total,
        cgst=tax_components["cgst"],
        sgst=tax_components["sgst"],
        igst=tax_components["igst"],
        cess=tax_components["cess"],
    )

    overall_confidence = min(
        field_confidence["vendorName"],
        field_confidence["invoiceDate"],
        field_confidence["total"],
    )

    return {
        "vendorName": vendor_name,
        "vendorAddress": vendor_address,
        "invoiceNumber": invoice_number,
        "invoiceDate": invoice_date,
        "currency": currency,
        "subtotal": subtotal,
        "tax": tax,
        "roundOff": round_off,
        "total": total,
        "taxableValue": taxable_value,
        "cgst": tax_components["cgst"],
        "sgst": tax_components["sgst"],
        "igst": tax_components["igst"],
        "cess": tax_components["cess"],
        "rates": tax_rates,
        "taxSlabs": tax_slabs,
        "taxBreakupSource": tax_breakup_source,
        "taxableValueDerived": taxable_value_derived,
        "gstin": gstin,
        "lineItems": line_items,
        "fieldConfidence": field_confidence,
        "fieldGeometry": field_geometry,
        "overallConfidence": overall_confidence,
        "source": "textract",
    }


def decimals_to_str(value: Any) -> Any:
    """Convert Decimal instances to strings recursively for Step Functions JSON transport."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, list):
        return [decimals_to_str(item) for item in value]
    if isinstance(value, dict):
        return {k: decimals_to_str(v) for k, v in value.items()}
    return value


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val))
    except InvalidOperation:
        return None


def _geometry_to_dynamodb(geometry: dict[str, Any] | None) -> dict[str, dict[str, Decimal | int]]:
    result: dict[str, dict[str, Decimal | int]] = {}
    if not isinstance(geometry, dict):
        return result
    for field_name, box in geometry.items():
        if not isinstance(box, dict):
            continue
        left = _to_decimal(box.get("left"))
        top = _to_decimal(box.get("top"))
        width = _to_decimal(box.get("width"))
        height = _to_decimal(box.get("height"))
        if None in (left, top, width, height):
            continue
        result[field_name] = {
            "page": int(box.get("page") or 1),
            "left": left,
            "top": top,
            "width": width,
            "height": height,
        }
    return result


def extraction_to_dynamodb_fields(extraction: dict[str, Any]) -> dict[str, Any]:
    """Convert normalised extraction payload into DynamoDB-ready types (Decimal for money & numbers)."""
    line_items = []
    for item in extraction.get("lineItems") or []:
        line_items.append(
            {
                "description": item.get("description"),
                "quantity": _to_decimal(item.get("quantity")),
                "unitPrice": _to_decimal(item.get("unitPrice")),
                "price": _to_decimal(item.get("price")),
            }
        )

    field_confidence = {
        k: _to_decimal(v)
        for k, v in (extraction.get("fieldConfidence") or {}).items()
        if _to_decimal(v) is not None
    }

    fields: dict[str, Any] = {
        "vendorName": extraction.get("vendorName"),
        "vendorAddress": extraction.get("vendorAddress"),
        "invoiceNumber": extraction.get("invoiceNumber"),
        "currency": extraction.get("currency"),
        "subtotal": _to_decimal(extraction.get("subtotal")),
        "tax": _to_decimal(extraction.get("tax")),
        "roundOff": _to_decimal(extraction.get("roundOff")),
        "total": _to_decimal(extraction.get("total")),
        "taxableValue": _to_decimal(extraction.get("taxableValue")),
        "cgst": _to_decimal(extraction.get("cgst")),
        "sgst": _to_decimal(extraction.get("sgst")),
        "igst": _to_decimal(extraction.get("igst")),
        "cess": _to_decimal(extraction.get("cess")),
        "rates": {
            k: _to_decimal((extraction.get("rates") or {}).get(k))
            for k in ("cgst", "sgst", "igst", "cess")
        },
        "taxSlabs": [
            {
                "rate": _to_decimal(slab.get("rate")),
                "taxableValue": _to_decimal(slab.get("taxableValue")),
                "cgst": _to_decimal(slab.get("cgst")),
                "sgst": _to_decimal(slab.get("sgst")),
                "igst": _to_decimal(slab.get("igst")),
                "cess": _to_decimal(slab.get("cess")),
            }
            for slab in (extraction.get("taxSlabs") or [])
            if isinstance(slab, dict)
        ],
        "taxBreakupSource": extraction.get("taxBreakupSource") or "NONE",
        "taxableValueDerived": bool(extraction.get("taxableValueDerived", False)),
        "gstin": extraction.get("gstin"),
        "lineItems": line_items,
        "fieldConfidence": field_confidence,
        "fieldGeometry": _geometry_to_dynamodb(extraction.get("fieldGeometry")),
        "overallConfidence": _to_decimal(extraction.get("overallConfidence")) or Decimal("0"),
        "source": extraction.get("source") or "textract",
    }
    invoice_date = extraction.get("invoiceDate")
    if isinstance(invoice_date, str) and invoice_date.strip():
        # Omit invoiceDate when missing/null so DynamoDB ByDate GSI never sees a NULL key.
        fields["invoiceDate"] = invoice_date.strip()

    if "fieldSource" in extraction and isinstance(extraction["fieldSource"], dict):
        fields["fieldSource"] = extraction["fieldSource"]
    if "alternatives" in extraction and isinstance(extraction["alternatives"], dict):
        fields["alternatives"] = extraction["alternatives"]

    return fields
