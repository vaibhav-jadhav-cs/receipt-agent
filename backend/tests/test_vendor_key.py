"""Unit tests for backend/layers/common/python/vendor_key.py."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from vendor_key import fuzzy_match_vendor_rule, normalize_vendor_key  # noqa: E402


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Reliance Fresh Pvt. Ltd. - Store #42", "reliance fresh"),
        ("McDonald's India Pvt Ltd", "mcdonalds india"),
        ("Haldiram's Snacks LLP", "haldirams snacks"),
        ("DMart Avenue Supermarts Ltd Branch 03", "dmart avenue supermarts"),
        ("More Supermarket Store No. 12", "more supermarket"),
        ("Bharti Airtel Limited", "bharti airtel"),
        ("7-Eleven", "7 eleven"),
        ("   ", ""),
        (None, ""),
    ],
)
def test_normalize_vendor_key_indian_merchants(raw: str | None, expected: str) -> None:
    assert normalize_vendor_key(raw) == expected


def test_fuzzy_match_vendor_rule_matches_minor_ocr_typos_and_rejects_near_misses() -> None:
    rules = [
        {"vendorKey": "freshmart hypermarket", "category": "Groceries"},
        {"vendorKey": "apollo pharmacy", "category": "Healthcare"},
        {"vendorKey": "sharma store", "category": "Groceries"},
        {"vendorKey": "zomato", "category": "Food & Dining"},
    ]

    # Exact match
    exact = fuzzy_match_vendor_rule("apollo pharmacy", rules, cutoff=0.92)
    assert exact is not None and exact["category"] == "Healthcare"

    # Minor 1-char OCR typo on long merchant name (ratio ~0.98 >= 0.92) -> matches
    typo = fuzzy_match_vendor_rule("freshmart hypermaket", rules, cutoff=0.92)
    assert typo is not None and typo["vendorKey"] == "freshmart hypermarket"

    # Distinct merchants that look close MUST NOT match at 0.92
    assert fuzzy_match_vendor_rule("apollo hospital", rules, cutoff=0.92) is None
    assert fuzzy_match_vendor_rule("verma store", rules, cutoff=0.92) is None
    assert fuzzy_match_vendor_rule("zudio", rules, cutoff=0.92) is None
