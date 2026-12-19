"""Deterministic warranty detection, duration parsing, calendar expiry math, and validation."""

from __future__ import annotations

import calendar
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from analytics import parse_iso_date, to_decimal
from config import (
    DEFAULT_WARRANTY_MIN_AMOUNT,
    MAX_PRINTED_WARRANTY_SNIPPET,
    MAX_WARRANTY_MONTHS,
    WARRANTY_STATUSES,
)
from models import ValidationError

# Curated durable goods keywords across English, Hindi, and Hinglish.
_DURABLE_KEYWORDS: tuple[str, ...] = (
    # Computing & peripherals
    "laptop", "notebook", "macbook", "chromebook", "desktop", "monitor",
    "keyboard", "mouse", "wireless mouse", "gaming mouse", "trackpad",
    "webcam", "printer", "scanner", "router", "modem", "ssd", "hard drive",
    "hdd", "pendrive", "pen drive", "ups", "nas", "motherboard", "gpu",
    "graphics card", "ram", "processor", "cpu", "tablet", "ipad",
    # Mobile & audio
    "mobile", "smartphone", "phone", "iphone", "earbuds", "earphone",
    "earphones", "headphone", "headphones", "headset", "airpods", "speaker",
    "soundbar", "bluetooth speaker", "smartwatch", "smart watch", "watch", "ghadi",
    "power bank", "powerbank", "camera", "dslr", "mirrorless", "lens", "gopro",
    # Appliances & electronics (English + Hindi/Hinglish)
    "television", "smart tv", "led tv", "oled", "refrigerator", "fridge",
    "washing machine", "dishwasher", "microwave", "oven", "otg", "air fryer",
    "mixer", "grinder", "mixer grinder", "juicer", "blender", "toaster",
    "kettle", "electric kettle", "induction", "cooktop", "chimney",
    "geyser", "water heater", "air conditioner", "split ac", "window ac",
    "cooler", "air cooler", "fan", "ceiling fan", "table fan", "pedestal fan",
    "exhaust fan", "pankha", "inverter", "stabilizer", "voltage stabilizer",
    "vacuum cleaner", "vacuum", "water purifier", "ro purifier", "aquaguard",
    "sewing machine", "silai machine", "trimmer", "shaver", "hair dryer",
    "iron", "steam iron", "istari", "press", "heater", "room heater",
    "treadmill", "projector",
    # Power tools & hardware
    "drill", "angle grinder", "jigsaw", "saw", "screwdriver set", "wrench set",
    "multimeter", "soldering iron", "pressure washer", "water pump", "compressor",
    "bicycle", "cycle", "mattress", "ergonomic chair", "office chair",
    # Devanagari common durable goods
    "लैपटॉप", "मोबाइल", "फोन", "टीवी", "फ्रिज", "वाशिंग मशीन",
    "मिक्सर", "पंखा", "कूलर", "गीजर", "इनवर्टर", "प्रिंटर", "घड़ी", "माउस",
)

# Clear non-durable items / accessories / consumables / fees that should NOT trigger warranty or LLM calls.
_NON_DURABLE_KEYWORDS: tuple[str, ...] = (
    "cable", "wire", "cord", "taar", "adapter", "dongle", "connector",
    "cover", "case", "back cover", "flip cover", "sleeve", "pouch",
    "screen guard", "tempered glass", "protector", "cleaning", "wipe", "cloth",
    "refill", "ink", "cartridge", "toner", "aa battery", "aaa battery", "cell",
    "grocery", "groceries", "milk", "bread", "rice", "dal", "flour", "atta",
    "oil", "ghee", "sugar", "salt", "spice", "masala", "vegetable", "fruit",
    "snack", "biscuit", "chocolate", "meal", "lunch", "dinner", "breakfast",
    "coffee", "tea", "chai", "pizza", "burger", "biryani", "beverage", "juice",
    "medicine", "tablet strip", "syrup", "consultation", "diagnostic", "test",
    "delivery", "shipping", "packing", "packaging", "carry bag", "bag", "service charge",
    "installation", "labour", "labor", "fuel", "petrol", "diesel", "cng",
    "parking", "toll", "fare", "ticket", "subscription", "recharge", "stationary",
    "stationery", "notebook", "diary", "pen", "pencil", "paper", "folder",
    "केबल", "तार", "कवर", "दवाई", "किराना", "खाना", "नाश्ता",
)

_NUMBER_WORDS: dict[str, int] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12,
    "eighteen": 18, "twenty four": 24, "thirty six": 36,
    "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5, "chheh": 6,
    "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "छह": 6,
}

_WARRANTY_KEYWORD_RE = re.compile(
    r"(?:\bwarrant(?:y|ies|ed)?\b|\bguarante(?:e|ed)?\b|\bwarr\.?\b|"
    r"वारंटी|गारंटी)",
    re.IGNORECASE,
)

_DURATION_NUMERIC_RE = re.compile(
    r"(\d{1,3})\s*(?:(years?|yrs?|yr|months?|mos?|mo|saal|sal|baras|mahine|mahina|maha)\b|"
    r"(साल|वर्ष|महीने|महीना|माह))",
    re.IGNORECASE,
)
_DURATION_WORD_RE = re.compile(
    r"(?:\b(one|two|three|four|five|six|seven|eight|nine|ten|twelve|eighteen|"
    r"twenty four|thirty six|ek|do|teen|char|paanch|chheh)\b|(एक|दो|तीन|चार|पांच|छह))\s+"
    r"(?:(years?|yrs?|yr|months?|mos?|mo|saal|sal|baras|mahine|mahina|maha)\b|"
    r"(साल|वर्ष|महीने|महीना|माह))",
    re.IGNORECASE,
)

_YEAR_UNITS = frozenset({"year", "years", "yr", "yrs", "saal", "sal", "baras", "साल", "वर्ष"})


def _contains_keyword(norm_text: str, keywords: tuple[str, ...]) -> bool:
    for kw in keywords:
        if any(ord(ch) > 127 for ch in kw):
            if kw in norm_text:
                return True
        else:
            if re.search(rf"\b{re.escape(kw)}\b", norm_text):
                return True
    return False


def classify_durability_deterministic(description: str | None) -> str:
    """
    Classify an item description deterministically:
    - 'DURABLE': matches curated durable goods keyword (unless explicitly excluded accessory/consumable)
    - 'NON_DURABLE': matches curated consumable/cable/accessory/food/fee keyword
    - 'AMBIGUOUS': neither matched clearly (candidate for optional batched LLM check)
    """
    if not isinstance(description, str) or not description.strip():
        return "NON_DURABLE"
    norm = " ".join(description.strip().lower().split())

    has_non_durable = _contains_keyword(norm, _NON_DURABLE_KEYWORDS)
    has_durable = _contains_keyword(norm, _DURABLE_KEYWORDS)

    # Phrases like "USB cable", "laptop sleeve", "phone cover" should not false-trigger as durable.
    if has_non_durable and not re.search(r"\b(laptop|tv|fridge|ac|washing|microwave|printer|phone|smartphone|camera|mouse)\b", norm):
        return "NON_DURABLE"
    if has_non_durable and re.search(r"\b(cable|cord|wire|cover|case|sleeve|pouch|guard|protector|refill|bag)\b", norm):
        return "NON_DURABLE"

    if has_durable:
        return "DURABLE"
    if has_non_durable:
        return "NON_DURABLE"
    return "AMBIGUOUS"


def is_durable_item(description: str | None) -> bool:
    """Return True if description deterministically matches a durable good."""
    return classify_durability_deterministic(description) == "DURABLE"


def _parse_duration_months(text: str) -> int | None:
    m_num = _DURATION_NUMERIC_RE.search(text)
    if m_num:
        val = int(m_num.group(1))
        unit = (m_num.group(2) or m_num.group(3) or "").lower()
        months = val * 12 if unit in _YEAR_UNITS else val
        if 1 <= months <= MAX_WARRANTY_MONTHS:
            return months
        return None

    m_word = _DURATION_WORD_RE.search(text)
    if m_word:
        word = " ".join((m_word.group(1) or m_word.group(2) or "").lower().split())
        val = _NUMBER_WORDS.get(word)
        if val is None:
            return None
        unit = (m_word.group(3) or m_word.group(4) or "").lower()
        months = val * 12 if unit in _YEAR_UNITS else val
        if 1 <= months <= MAX_WARRANTY_MONTHS:
            return months
    return None


def extract_printed_warranty(ocr_lines: Iterable[str]) -> tuple[int | None, str | None]:
    """
    Scan OCR lines for printed warranty/guarantee statements and durations.
    Returns `(warranty_months, printed_snippet_max_80_chars)` or `(None, None)`.
    """
    best_line: str | None = None
    best_months: int | None = None

    cleaned_lines = [" ".join(str(line).split()) for line in ocr_lines if isinstance(line, str) and line.strip()]
    for idx, line in enumerate(cleaned_lines):
        if not _WARRANTY_KEYWORD_RE.search(line):
            continue
        snippet = line[:MAX_PRINTED_WARRANTY_SNIPPET]
        months = _parse_duration_months(line)
        if months is None and idx + 1 < len(cleaned_lines):
            # Look at immediate next OCR line if duration wrapped onto next line.
            months = _parse_duration_months(cleaned_lines[idx + 1])
            if months is not None:
                combined = f"{line} {cleaned_lines[idx + 1]}"
                snippet = combined[:MAX_PRINTED_WARRANTY_SNIPPET]
        if months is not None:
            return months, snippet
        if best_line is None:
            best_line = snippet

    return best_months, best_line


def add_months_to_date(purchase_date_str: str | None, months: int | None) -> str | None:
    """
    Add `months` calendar months to ISO `purchase_date_str`, clamping day to
    the destination month's end (handles Jan 31 -> Feb 28/29 and leap years).
    """
    if not purchase_date_str or months is None:
        return None
    try:
        dt = parse_iso_date(purchase_date_str)
    except ValueError:
        return None
    if months < 1 or months > MAX_WARRANTY_MONTHS:
        return None

    total_months = (dt.year * 12 + (dt.month - 1)) + months
    target_year, target_month_zero = divmod(total_months, 12)
    target_month = target_month_zero + 1
    max_day = calendar.monthrange(target_year, target_month)[1]
    target_day = min(dt.day, max_day)
    return date(target_year, target_month, target_day).isoformat()


def validate_warranty_months(raw: Any) -> int | None:
    """Validate optional warrantyMonths integer in 1..120."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise ValidationError("INVALID_WARRANTY_MONTHS", "warrantyMonths must be an integer between 1 and 120.")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError("INVALID_WARRANTY_MONTHS", "warrantyMonths must be an integer between 1 and 120.") from exc
    if str(raw).strip() != str(val) and not isinstance(raw, int):
        raise ValidationError("INVALID_WARRANTY_MONTHS", "warrantyMonths must be a whole integer.")
    if val < 1 or val > MAX_WARRANTY_MONTHS:
        raise ValidationError(
            "INVALID_WARRANTY_MONTHS",
            f"warrantyMonths must be between 1 and {MAX_WARRANTY_MONTHS}.",
        )
    return val


def validate_warranty_status(raw: Any) -> str:
    """Validate WarrantyItem status (`ACTIVE`, `CLAIMED`, `IGNORED`, `EXPIRED`)."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValidationError("INVALID_STATUS", "status must be a non-empty string.")
    status = raw.strip().upper()
    if status not in WARRANTY_STATUSES:
        raise ValidationError(
            "INVALID_STATUS",
            f"status must be one of {list(WARRANTY_STATUSES)}.",
        )
    return status


def _line_item_amount(item: dict[str, Any]) -> Decimal | None:
    price = to_decimal(item.get("price"))
    if price is not None:
        return price
    unit_price = to_decimal(item.get("unitPrice"))
    qty = to_decimal(item.get("quantity")) or Decimal("1")
    if unit_price is not None:
        return unit_price * qty
    return None


def detect_warranty_candidates_deterministic(
    extraction: dict[str, Any],
    *,
    ocr_lines: Iterable[str] = (),
    min_amount: Decimal = DEFAULT_WARRANTY_MIN_AMOUNT,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], tuple[int | None, str | None]]:
    """
    Deterministically detect durable warranty candidates & printed warranty text.
    Returns `(durable_candidates, ambiguous_candidates, (printed_months, printed_snippet))`.
    Only line items at or above `min_amount` qualify (or the whole bill when no priced line items exist).
    """
    printed_months, printed_snippet = extract_printed_warranty(ocr_lines)
    raw_items = [it for it in (extraction.get("lineItems") or []) if isinstance(it, dict)]

    # Check if line items carry any usable descriptions & prices
    priced_items: list[tuple[str, Decimal]] = []
    for it in raw_items:
        desc = " ".join(str(it.get("description") or "").split()).strip()
        amt = _line_item_amount(it)
        if desc and amt is not None:
            priced_items.append((desc, amt))

    if not priced_items:
        # Fallback to bill-level description/total when there are no priced line items.
        bill_total = to_decimal(extraction.get("total"))
        if bill_total is None or bill_total < min_amount:
            return [], [], (printed_months, printed_snippet)
        fallback_desc = ""
        for it in raw_items:
            d = " ".join(str(it.get("description") or "").split()).strip()
            if d:
                fallback_desc = d
                break
        if not fallback_desc:
            fallback_desc = " ".join(str(extraction.get("vendorName") or "").split()).strip()
        if not fallback_desc:
            return [], [], (printed_months, printed_snippet)
        priced_items = [(fallback_desc, bill_total)]

    durable: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []

    for desc, amt in priced_items:
        if amt < min_amount:
            continue
        verdict = classify_durability_deterministic(desc)
        if verdict == "DURABLE":
            entry: dict[str, Any] = {
                "itemDescription": desc[:200],
                "amount": str(amt.quantize(Decimal("0.01"))),
                "warrantyMonths": printed_months,
                "warrantySource": "PRINTED" if printed_months is not None else None,
                "printedSnippet": printed_snippet if printed_months is not None else None,
            }
            durable.append(entry)
        elif verdict == "AMBIGUOUS":
            ambiguous.append(
                {
                    "itemDescription": desc[:200],
                    "amount": str(amt.quantize(Decimal("0.01"))),
                }
            )

    return durable, ambiguous, (printed_months, printed_snippet)
