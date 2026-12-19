"""Vendor key normalisation and difflib fuzzy matching (pure stdlib, no compiled deps)."""

from __future__ import annotations

import difflib
import re
from typing import Any

_LEGAL_SUFFIXES = frozenset(
    {
        "pvt",
        "private",
        "ltd",
        "limited",
        "llp",
        "inc",
        "incorporated",
        "corp",
        "corporation",
        "llc",
        "plc",
        "opc",
        "co",
    }
)

# Matches store/branch/outlet/unit/shop/kiosk identifiers with numbers (e.g. "store #42", "branch 3").
_STORE_BRANCH_NUM_RE = re.compile(
    r"\b(?:store|branch|outlet|unit|shop|kiosk)\s*(?:no\.?|number|num|#)?\s*\d+\b"
)
# Matches explicit "#123" or "no. 123" store tokens.
_HASH_OR_NO_NUM_RE = re.compile(r"(?:#|\bno\.?\s*)\d+\b")
# Matches standalone trailing branch/outlet keyword.
_TRAILING_BRANCH_WORD_RE = re.compile(r"\b(?:branch|outlet)\s*$")


def normalize_vendor_key(vendor_name: str | None) -> str:
    """
    Produce a stable normalised key for vendor matching and rule lookup:
    - Lowercase
    - Remove apostrophes and replace punctuation with spaces
    - Strip store/branch numbers (#42, Store 12, Branch 03, No. 5)
    - Strip legal entity suffixes (Pvt, Ltd, LLP, Inc, etc.)
    - Collapse whitespace
    """
    if not isinstance(vendor_name, str):
        return ""

    text = vendor_name.strip().lower()
    if not text:
        return ""

    # Remove apostrophes inside names ("McDonald's" -> "mcdonalds", "Haldiram's" -> "haldirams")
    text = re.sub(r"['’]", "", text)
    # Remove store numbers like "#123" or "no. 12" before punctuation stripping destroys '#'
    text = _STORE_BRANCH_NUM_RE.sub(" ", text)
    text = _HASH_OR_NO_NUM_RE.sub(" ", text)
    # Replace remaining non-alphanumeric characters with spaces
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = _TRAILING_BRANCH_WORD_RE.sub("", text).strip()

    tokens = [tok for tok in text.split() if tok not in _LEGAL_SUFFIXES]
    # Strip trailing standalone 2+ digit store code when at least one alphabetic word precedes it.
    while len(tokens) >= 2 and tokens[-1].isdigit() and len(tokens[-1]) >= 2 and any(
        any(c.isalpha() for c in t) for t in tokens[:-1]
    ):
        tokens.pop()

    return " ".join(tokens)


def fuzzy_match_vendor_rule(
    vendor_key: str,
    rules: list[dict[str, Any]],
    cutoff: float = 0.92,
) -> dict[str, Any] | None:
    """
    Find the best matching rule in `rules` for `vendor_key`.
    Checks exact match first, then falls back to difflib.SequenceMatcher >= cutoff.
    """
    if not vendor_key or not rules:
        return None

    for rule in rules:
        if rule.get("vendorKey") == vendor_key:
            return rule

    best_rule: dict[str, Any] | None = None
    best_ratio = 0.0
    for rule in rules:
        candidate = rule.get("vendorKey")
        if not isinstance(candidate, str) or not candidate:
            continue
        ratio = difflib.SequenceMatcher(None, vendor_key, candidate).ratio()
        if ratio >= cutoff and ratio > best_ratio:
            best_ratio = ratio
            best_rule = rule

    return best_rule
