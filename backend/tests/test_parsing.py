"""Unit tests for backend/layers/common/python/parsing.py."""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from parsing import (  # noqa: E402
    extract_gstin,
    normalize_textract_expense,
    parse_amount,
    parse_date,
)


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def test_normalize_clean_receipt_prefers_total_over_amount_paid() -> None:
    """Clean receipt parses all fields into Decimal and prefers TOTAL over AMOUNT_PAID."""
    result = normalize_textract_expense(_load_fixture("clean_receipt.json"))

    assert result["vendorName"] == "Sunrise Office Supplies"
    assert result["vendorAddress"] == "42 MG Road, Bengaluru 560001"
    assert result["invoiceNumber"] == "INV-2026-0412"
    assert result["invoiceDate"] == "2026-12-18"
    assert result["currency"] == "INR"
    assert result["subtotal"] == Decimal("1000.00")
    assert result["tax"] == Decimal("180.00")
    assert result["total"] == Decimal("1180.00")
    assert isinstance(result["total"], Decimal)
    assert result["gstin"] == "29ABCDE1234F1Z5"
    assert len(result["lineItems"]) == 2
    assert result["lineItems"][0]["price"] == Decimal("700.00")
    # min(vendorName=97.5, invoiceDate=94.0, total=96.2) == 94.0
    assert result["overallConfidence"] == 94.0
    assert result["source"] == "textract"


def test_normalize_missing_date_sets_zero_overall_confidence() -> None:
    """Missing invoiceDate returns None and drops overallConfidence to 0."""
    result = normalize_textract_expense(_load_fixture("missing_date_receipt.json"))

    assert result["vendorName"] == "Corner Tea Stall"
    assert result["invoiceDate"] is None
    assert result["total"] == Decimal("85.00")
    assert result["currency"] == "INR"
    assert result["fieldConfidence"]["invoiceDate"] == 0.0
    assert result["overallConfidence"] == 0.0
    assert result["lineItems"] == []


def test_normalize_indian_formats_receipt() -> None:
    """Indian lakh amounts, Rs./-/INR prefixes, DMY dates, and embedded GSTIN parse accurately."""
    result = normalize_textract_expense(_load_fixture("indian_formats_receipt.json"))

    assert result["vendorName"] == "Bharat Industrial Equipment Pvt Ltd"
    assert result["invoiceDate"] == "2026-06-05"
    assert result["currency"] == "INR"
    assert result["subtotal"] == Decimal("100000.50")
    assert result["tax"] == Decimal("18000.00")
    assert result["total"] == Decimal("118000.50")
    assert result["gstin"] == "27AABCU9603R1ZM"
    assert result["lineItems"][0]["unitPrice"] == Decimal("100000.50")
    # min(95.0, 91.5, 96.4) == 91.5
    assert result["overallConfidence"] == 91.5


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("₹ 1,00,000.50", Decimal("100000.50")),
        ("Rs. 1,250/-", Decimal("1250")),
        ("INR 45,678.90", Decimal("45678.90")),
        ("-₹ 42.50", Decimal("-42.50")),
        ("(500.00)", Decimal("-500.00")),
        ("1234", Decimal("1234")),
        ("", None),
        ("N/A", None),
        (None, None),
    ],
)
def test_parse_amount_handles_indian_and_invalid_inputs(
    raw: str | None, expected: Decimal | None
) -> None:
    parsed = parse_amount(raw)
    assert parsed == expected
    if parsed is not None:
        assert isinstance(parsed, Decimal)


@pytest.mark.parametrize(
    ("raw", "order", "expected"),
    [
        ("18/12/2026", "DMY", "2026-12-18"),
        ("05/06/2026", "DMY", "2026-06-05"),
        ("05/06/2026", "MDY", "2026-05-06"),
        ("05/06/2026", "", None),  # Ambiguous without a configured order -> never guess
        ("25-Dec-2026", "DMY", "2026-12-25"),
        ("2026-12-18T14:35:00Z", "DMY", "2026-12-18"),
        ("18/12/2026 09:45 AM", "DMY", "2026-12-18"),
        ("31/02/2026", "DMY", None),
        ("today", "DMY", None),
        (None, "DMY", None),
    ],
)
def test_parse_date_indian_and_ambiguous_cases(
    raw: str | None, order: str, expected: str | None
) -> None:
    assert parse_date(raw, date_order=order) == expected


def test_extract_gstin_validation() -> None:
    assert extract_gstin(["Tax ID: 29aabcu9603r1zm"]) == "29AABCU9603R1ZM"
    assert extract_gstin(["Invalid 29ABC1234567890"]) is None
    assert extract_gstin(["No GSTIN here"]) is None


def test_tax_breakup_intrastate_summary_fields_and_derived_taxable() -> None:
    """(a) Intra-state bill extracts CGST/SGST + rates and derives taxableValue=total-tax."""
    res = normalize_textract_expense(_load_fixture("gst_intrastate_receipt.json"))

    assert res["taxBreakupSource"] == "TEXTRACT_FIELD"
    assert res["cgst"] == Decimal("90.00")
    assert res["sgst"] == Decimal("90.00")
    assert res["igst"] is None
    assert res["cess"] is None
    assert res["rates"] == {
        "cgst": Decimal("9"),
        "sgst": Decimal("9"),
        "igst": None,
        "cess": None,
    }
    assert res["tax"] == Decimal("180.00")
    assert res["total"] == Decimal("1180.00")
    assert res["taxableValue"] == Decimal("1000.00")
    assert res["taxableValueDerived"] is True
    assert res["fieldConfidence"]["cgst"] == 92.5
    assert res["fieldConfidence"]["sgst"] == 91.5


def test_tax_breakup_interstate_igst_with_printed_taxable_value() -> None:
    """(b) Inter-state bill extracts IGST + rate and uses printed taxableValue without deriving."""
    res = normalize_textract_expense(_load_fixture("gst_interstate_receipt.json"))

    assert res["taxBreakupSource"] == "TEXTRACT_FIELD"
    assert res["igst"] == Decimal("1800.00")
    assert res["cgst"] is None
    assert res["sgst"] is None
    assert res["cess"] is None
    assert res["rates"]["igst"] == Decimal("18")
    assert res["taxableValue"] == Decimal("10000.00")
    assert res["taxableValueDerived"] is False
    assert res["fieldConfidence"]["taxableValue"] == 93.8


def test_tax_breakup_no_breakup_never_guesses_components_or_taxable() -> None:
    """(c) Bill with only total tax line and no subtotal leaves breakup and taxableValue None."""
    res = normalize_textract_expense(_load_fixture("gst_no_breakup_receipt.json"))

    assert res["tax"] == Decimal("180.00")
    assert res["total"] == Decimal("1180.00")
    assert res["taxBreakupSource"] == "NONE"
    assert res["cgst"] is None
    assert res["sgst"] is None
    assert res["igst"] is None
    assert res["cess"] is None
    assert res["taxableValue"] is None
    assert res["taxableValueDerived"] is False


def test_tax_breakup_ocr_lines_noisy_indian_lakh_and_prefixes() -> None:
    """(d) Fallback to OCR LINE blocks handles Rs./₹/INR, dots, and Indian lakh grouping."""
    res = normalize_textract_expense(_load_fixture("gst_ocr_lines_noisy_receipt.json"))

    assert res["taxBreakupSource"] == "OCR_LINES"
    assert res["taxableValue"] == Decimal("100000.50")
    assert res["taxableValueDerived"] is False
    assert res["cgst"] == Decimal("9000.05")
    assert res["sgst"] == Decimal("9000.05")
    assert res["cess"] == Decimal("1000.00")
    assert res["igst"] is None
    assert res["rates"] == {
        "cgst": Decimal("9"),
        "sgst": Decimal("9"),
        "igst": None,
        "cess": Decimal("1"),
    }


def test_tax_breakup_utgst_maps_to_sgst_and_prefers_subtotal() -> None:
    """(e) UTGST maps into sgst and printed subtotal supplies taxableValue (derived=False)."""
    res = normalize_textract_expense(_load_fixture("gst_utgst_receipt.json"))

    assert res["taxBreakupSource"] == "TEXTRACT_FIELD"
    assert res["cgst"] == Decimal("10.00")
    assert res["sgst"] == Decimal("10.00")
    assert res["rates"]["cgst"] == Decimal("2.5")
    assert res["rates"]["sgst"] == Decimal("2.5")
    assert res["taxableValue"] == Decimal("400.00")
    assert res["taxableValueDerived"] is False


def test_tax_breakup_ocr_never_confuses_rate_with_amount_and_merge_preserves() -> None:
    """Standalone 'CGST @ 9%' without amount stays None; ambiguous labels skipped; merge preserves breakup."""
    from merge import merge_extractions

    raw = {
        "ExpenseDocuments": [
            {
                "SummaryFields": [
                    {"Type": {"Text": "VENDOR_NAME"}, "ValueDetection": {"Text": "Shop", "Confidence": 95}},
                    {"Type": {"Text": "INVOICE_RECEIPT_DATE"}, "ValueDetection": {"Text": "18/12/2026", "Confidence": 95}},
                    {"Type": {"Text": "TOTAL"}, "ValueDetection": {"Text": "1180.00", "Confidence": 95}},
                ],
                "Blocks": [
                    {"Id": "1", "BlockType": "LINE", "Text": "CGST @ 9%"},
                    {"Id": "2", "BlockType": "LINE", "Text": "Total CGST + SGST Rs. 180.00"},
                ],
                "LineItemGroups": [],
            }
        ]
    }
    res = normalize_textract_expense(raw)
    assert res["cgst"] is None
    assert res["sgst"] is None
    assert res["taxBreakupSource"] == "NONE"

    clean_intra = normalize_textract_expense(_load_fixture("gst_intrastate_receipt.json"))
    merged = merge_extractions(clean_intra, None, threshold=80.0)["extraction"]
    assert merged["cgst"] == Decimal("90.00")
    assert merged["sgst"] == Decimal("90.00")
    assert merged["taxableValue"] == Decimal("1000.00")
    assert merged["taxableValueDerived"] is True
    assert merged["taxBreakupSource"] == "TEXTRACT_FIELD"
