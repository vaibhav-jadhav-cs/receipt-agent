"""Unit tests for backend/layers/common/python/merge.py."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from merge import merge_extractions  # noqa: E402


def _sample_textract() -> dict:
    return {
        "vendorName": "Textract Vendor",
        "vendorAddress": None,
        "invoiceNumber": "INV-1",
        "invoiceDate": "2026-12-10",
        "currency": "INR",
        "subtotal": Decimal("400.00"),
        "tax": Decimal("50.00"),
        "total": Decimal("450.00"),
        "gstin": None,
        "lineItems": [{"description": "Tea", "quantity": Decimal("1"), "unitPrice": Decimal("400.00"), "price": Decimal("400.00")}],
        "fieldConfidence": {"vendorName": 92.0, "invoiceDate": 65.0, "total": 70.0, "subtotal": 85.0, "tax": 82.0},
        "fieldGeometry": {"vendorName": {"page": 1, "left": 0.1, "top": 0.1, "width": 0.3, "height": 0.05}},
        "overallConfidence": 65.0,
        "source": "textract",
    }


def _sample_bedrock() -> dict:
    return {
        "vendorName": "Bedrock Vendor",
        "vendorAddress": "MG Road",
        "invoiceNumber": "INV-1",
        "invoiceDate": "2026-12-11",
        "currency": "INR",
        "subtotal": Decimal("450.00"),
        "tax": Decimal("90.00"),
        "total": Decimal("540.00"),
        "gstin": "27AAPFU0939F1ZV",
        "lineItems": [{"description": "Coffee", "quantity": Decimal("1"), "unitPrice": Decimal("450.00"), "price": Decimal("450.00")}],
        "fieldConfidence": {"vendorName": 90.0, "invoiceDate": 88.0, "total": 91.0, "vendorAddress": 80.0},
        "fieldGeometry": {},
        "overallConfidence": 88.0,
        "source": "bedrock_vision",
    }


def test_merge_keeps_high_confidence_textract_and_uses_bedrock_for_low_confidence() -> None:
    res = merge_extractions(_sample_textract(), _sample_bedrock(), threshold=80.0)
    ext = res["extraction"]

    # Textract vendorName >= 80 -> kept
    assert ext["vendorName"] == "Textract Vendor"
    assert ext["fieldSource"]["vendorName"] == "textract"

    # Textract total (70) & invoiceDate (65) < 80 -> replaced by Bedrock
    assert ext["total"] == Decimal("540.00")
    assert ext["fieldSource"]["total"] == "bedrock_vision"
    assert ext["invoiceDate"] == "2026-12-11"
    assert ext["fieldSource"]["invoiceDate"] == "bedrock_vision"

    # Missing in Textract -> filled by Bedrock
    assert ext["vendorAddress"] == "MG Road"
    assert ext["gstin"] == "27AAPFU0939F1ZV"

    # Alternatives recorded
    assert ext["alternatives"]["total"] == {"textract": "450.00", "bedrock": "540.00"}
    assert ext["alternatives"]["invoiceDate"] == {"textract": "2026-12-10", "bedrock": "2026-12-11"}

    # SOURCES_DISAGREE emitted for both total and invoiceDate
    disagrees = {i["field"] for i in res["issues"] if i["code"] == "SOURCES_DISAGREE"}
    assert disagrees == {"total", "invoiceDate"}

    # Geometry preserved from Textract
    assert "vendorName" in ext["fieldGeometry"]
    assert ext["source"] == "merged"


def test_merge_keeps_high_confidence_textract_total_but_still_warns_sources_disagree() -> None:
    t = _sample_textract()
    t["fieldConfidence"]["total"] = 95.0
    b = _sample_bedrock()
    res = merge_extractions(t, b, threshold=80.0)
    ext = res["extraction"]

    # Textract >= 80 -> keeps Textract value
    assert ext["total"] == Decimal("450.00")
    assert ext["fieldSource"]["total"] == "textract"
    # Still emits SOURCES_DISAGREE warning
    assert any(i["code"] == "SOURCES_DISAGREE" and i["field"] == "total" for i in res["issues"])


def test_merge_without_bedrock_preserves_textract_and_fallback_issues() -> None:
    fallback_issue = {"code": "LLM_FALLBACK_FAILED", "severity": "WARNING", "field": None, "message": "failed"}
    res = merge_extractions(_sample_textract(), None, threshold=80.0, bedrock_issues=[fallback_issue])
    assert res["extraction"]["total"] == Decimal("450.00")
    assert res["extraction"]["fieldSource"]["vendorName"] == "textract"
    assert res["issues"] == [fallback_issue]
