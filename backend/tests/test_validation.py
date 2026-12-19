"""Unit tests for backend/layers/common/python/validation.py."""

from __future__ import annotations

import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from validation import compute_dup_hash, is_valid_gstin, validate_expense  # noqa: E402

REF_DATE = date(2026, 12, 18)


def _base_valid_extraction() -> dict:
    return {
        "vendorName": "Sunrise Office Supplies",
        "invoiceDate": "2026-12-10",
        "subtotal": Decimal("100.00"),
        "taxableValue": Decimal("100.00"),
        "cgst": Decimal("9.00"),
        "sgst": Decimal("9.00"),
        "tax": Decimal("18.00"),
        "total": Decimal("118.00"),
        "gstin": "27AAPFU0939F1ZV",
        "lineItems": [
            {"description": "Paper", "quantity": Decimal("2"), "unitPrice": Decimal("50.00"), "price": Decimal("100.00")}
        ],
        "fieldConfidence": {"vendorName": 95, "invoiceDate": 92, "total": 96},
    }


def test_clean_expense_validates_with_no_review_needed() -> None:
    res = validate_expense(_base_valid_extraction(), reference_date=REF_DATE)
    assert res["issues"] == []
    assert res["needsReview"] is False
    assert res["dupHash"] is not None


def test_missing_core_fields_emit_error_issues() -> None:
    res = validate_expense(
        {"vendorName": None, "invoiceDate": None, "total": None},
        reference_date=REF_DATE,
    )
    codes = {i["code"]: i["severity"] for i in res["issues"]}
    assert codes["MISSING_VENDOR"] == "ERROR"
    assert codes["MISSING_DATE"] == "ERROR"
    assert codes["MISSING_TOTAL"] == "ERROR"
    assert res["needsReview"] is True


def test_total_not_positive_emits_error() -> None:
    for bad_total in (Decimal("0"), Decimal("-15.00")):
        ext = _base_valid_extraction()
        ext["total"] = bad_total
        res = validate_expense(ext, reference_date=REF_DATE)
        assert any(i["code"] == "TOTAL_NOT_POSITIVE" and i["severity"] == "ERROR" for i in res["issues"])


def test_line_items_sum_mismatch_and_tolerance_boundaries() -> None:
    # Exactly at 1.00 tolerance (100.00 vs 101.00) -> passes
    ext_ok = _base_valid_extraction()
    ext_ok["lineItems"] = [{"description": "Paper", "price": Decimal("101.00")}]
    res_ok = validate_expense(ext_ok, reference_date=REF_DATE)
    assert not any(i["code"] == "LINE_ITEMS_SUM_MISMATCH" for i in res_ok["issues"])

    # Just over 1.00 tolerance (100.00 vs 101.01) -> triggers WARNING
    ext_bad = _base_valid_extraction()
    ext_bad["lineItems"] = [{"description": "Paper", "price": Decimal("101.01")}]
    res_bad = validate_expense(ext_bad, reference_date=REF_DATE)
    assert any(i["code"] == "LINE_ITEMS_SUM_MISMATCH" and i["severity"] == "WARNING" for i in res_bad["issues"])
    assert res_bad["needsReview"] is True

    # 1% tolerance boundary on 500.00 -> tolerance is 5.00
    ext_pct_ok = _base_valid_extraction()
    ext_pct_ok["subtotal"] = Decimal("500.00")
    ext_pct_ok["tax"] = Decimal("0.00")
    ext_pct_ok["total"] = Decimal("500.00")
    ext_pct_ok["lineItems"] = [{"description": "Bulk", "price": Decimal("505.00")}]
    assert not any(
        i["code"] == "LINE_ITEMS_SUM_MISMATCH"
        for i in validate_expense(ext_pct_ok, reference_date=REF_DATE)["issues"]
    )


def test_subtotal_tax_total_mismatch() -> None:
    ext = _base_valid_extraction()
    ext["total"] = Decimal("125.00")
    res = validate_expense(ext, reference_date=REF_DATE)
    assert any(i["code"] == "SUBTOTAL_TAX_TOTAL_MISMATCH" and i["severity"] == "WARNING" for i in res["issues"])


def test_date_in_future_and_date_too_old() -> None:
    future_ext = _base_valid_extraction()
    future_ext["invoiceDate"] = (REF_DATE + timedelta(days=2)).isoformat()
    res_future = validate_expense(future_ext, reference_date=REF_DATE)
    assert any(i["code"] == "DATE_IN_FUTURE" and i["severity"] == "WARNING" for i in res_future["issues"])

    old_ext = _base_valid_extraction()
    old_ext["invoiceDate"] = (REF_DATE - timedelta(days=800)).isoformat()
    res_old = validate_expense(old_ext, max_age_days=730, reference_date=REF_DATE)
    assert any(i["code"] == "DATE_TOO_OLD" and i["severity"] == "WARNING" for i in res_old["issues"])


def test_gstin_checksum_and_state_code() -> None:
    assert is_valid_gstin("27AAPFU0939F1ZV") == (True, None)
    assert is_valid_gstin("29ABCDE1234F1ZW") == (True, None)

    # Wrong mod-36 check digit
    valid, _ = is_valid_gstin("27AAPFU0939F1ZA")
    assert valid is False

    # Invalid state code (99 outside 01-38)
    valid_state, _ = is_valid_gstin("99AAPFU0939F1Z5")
    assert valid_state is False

    ext = _base_valid_extraction()
    ext["gstin"] = "27AAPFU0939F1ZA"
    res = validate_expense(ext, reference_date=REF_DATE)
    assert any(i["code"] == "INVALID_GSTIN" and i["severity"] == "WARNING" for i in res["issues"])


def test_duplicate_suspected_via_duphash() -> None:
    ext = _base_valid_extraction()
    h1 = compute_dup_hash("Sunrise Office Supplies!", "2026-12-10", "118.0")
    h2 = compute_dup_hash("sunrise office supplies", "2026-12-10", Decimal("118.00"))
    assert h1 == h2

    # Same expenseId should not self-flag
    res_self = validate_expense(
        ext,
        existing_dup_ids=["exp-1"],
        current_expense_id="exp-1",
        reference_date=REF_DATE,
    )
    assert not any(i["code"] == "DUPLICATE_SUSPECTED" for i in res_self["issues"])

    # Another expenseId should flag DUPLICATE_SUSPECTED
    res_dup = validate_expense(
        ext,
        existing_dup_ids=["exp-1", "exp-2"],
        current_expense_id="exp-2",
        reference_date=REF_DATE,
    )
    assert any(i["code"] == "DUPLICATE_SUSPECTED" and i["severity"] == "WARNING" for i in res_dup["issues"])


def test_low_confidence_field_rule() -> None:
    ext = _base_valid_extraction()
    ext["fieldConfidence"] = {"vendorName": 65, "invoiceDate": 92, "total": 96, "subtotal": 70}
    res = validate_expense(ext, threshold=80.0, reference_date=REF_DATE)
    low_fields = {i["field"]: i["severity"] for i in res["issues"] if i["code"] == "LOW_CONFIDENCE_FIELD"}
    assert low_fields["vendorName"] == "WARNING"
    assert low_fields["subtotal"] == "INFO"


def test_gst_breakup_validation_rules_and_tolerance_boundaries() -> None:
    # 1. CGST_SGST_MISMATCH: diff == 1.00 within tolerance -> pass; diff == 1.01 -> WARNING
    ext_within = _base_valid_extraction()
    ext_within["taxableValue"] = Decimal("100.00")
    ext_within["cgst"] = Decimal("8.50")
    ext_within["sgst"] = Decimal("9.50")
    res_within = validate_expense(ext_within, reference_date=REF_DATE)
    assert not any(i["code"] == "CGST_SGST_MISMATCH" for i in res_within["issues"])

    ext_mismatch = _base_valid_extraction()
    ext_mismatch["taxableValue"] = Decimal("100.00")
    ext_mismatch["cgst"] = Decimal("8.49")
    ext_mismatch["sgst"] = Decimal("9.50")
    res_mismatch = validate_expense(ext_mismatch, reference_date=REF_DATE)
    assert any(i["code"] == "CGST_SGST_MISMATCH" and i["severity"] == "WARNING" for i in res_mismatch["issues"])
    assert res_mismatch["needsReview"] is True

    # 2. IGST_WITH_CGST_SGST: igst > 0 with cgst > 0 -> WARNING; igst == 0 -> pass
    ext_mixed = _base_valid_extraction()
    ext_mixed["cgst"] = Decimal("9.00")
    ext_mixed["sgst"] = None
    ext_mixed["igst"] = Decimal("9.00")
    res_mixed = validate_expense(ext_mixed, reference_date=REF_DATE)
    assert any(i["code"] == "IGST_WITH_CGST_SGST" and i["severity"] == "WARNING" for i in res_mixed["issues"])

    ext_zero_igst = _base_valid_extraction()
    ext_zero_igst["cgst"] = Decimal("9.00")
    ext_zero_igst["sgst"] = Decimal("9.00")
    ext_zero_igst["igst"] = Decimal("0.00")
    assert not any(
        i["code"] == "IGST_WITH_CGST_SGST"
        for i in validate_expense(ext_zero_igst, reference_date=REF_DATE)["issues"]
    )

    # 3. TAX_COMPONENT_SUM_MISMATCH: tax=18.00 vs sum=19.00 -> pass; sum=19.01 -> WARNING
    ext_sum_ok = _base_valid_extraction()
    ext_sum_ok["tax"] = Decimal("18.00")
    ext_sum_ok["cgst"] = Decimal("9.50")
    ext_sum_ok["sgst"] = Decimal("9.50")
    assert not any(
        i["code"] == "TAX_COMPONENT_SUM_MISMATCH"
        for i in validate_expense(ext_sum_ok, reference_date=REF_DATE)["issues"]
    )

    ext_sum_bad = _base_valid_extraction()
    ext_sum_bad["tax"] = Decimal("18.00")
    ext_sum_bad["cgst"] = Decimal("10.00")
    ext_sum_bad["sgst"] = Decimal("9.01")
    res_sum_bad = validate_expense(ext_sum_bad, reference_date=REF_DATE)
    assert any(
        i["code"] == "TAX_COMPONENT_SUM_MISMATCH" and i["severity"] == "WARNING"
        for i in res_sum_bad["issues"]
    )

    # 4. TAX_RATE_INCONSISTENT: printed 9% vs 9.50% -> pass; 9.51% -> INFO
    ext_rate_ok = _base_valid_extraction()
    ext_rate_ok["taxableValue"] = Decimal("100.00")
    ext_rate_ok["cgst"] = Decimal("9.50")
    ext_rate_ok["sgst"] = Decimal("9.50")
    ext_rate_ok["rates"] = {"cgst": Decimal("9"), "sgst": Decimal("9")}
    assert not any(
        i["code"] == "TAX_RATE_INCONSISTENT"
        for i in validate_expense(ext_rate_ok, reference_date=REF_DATE)["issues"]
    )

    ext_rate_bad = _base_valid_extraction()
    ext_rate_bad["taxableValue"] = Decimal("100.00")
    ext_rate_bad["cgst"] = Decimal("9.51")
    ext_rate_bad["sgst"] = Decimal("9.51")
    ext_rate_bad["rates"] = {"cgst": Decimal("9"), "sgst": Decimal("9")}
    res_rate_bad = validate_expense(ext_rate_bad, reference_date=REF_DATE)
    assert any(
        i["code"] == "TAX_RATE_INCONSISTENT" and i["severity"] == "INFO"
        for i in res_rate_bad["issues"]
    )

    # 5. MISSING_TAX_BREAKUP: GSTIN + tax > 0 + no breakup -> INFO (needsReview stays False)
    ext_no_breakup = _base_valid_extraction()
    ext_no_breakup["cgst"] = None
    ext_no_breakup["sgst"] = None
    res_no_breakup = validate_expense(ext_no_breakup, reference_date=REF_DATE)
    assert any(
        i["code"] == "MISSING_TAX_BREAKUP" and i["severity"] == "INFO"
        for i in res_no_breakup["issues"]
    )
    assert res_no_breakup["needsReview"] is False
