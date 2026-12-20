"""Tests for 11-sheet XlsxWriter CA Workbook (cached formulas) and upgraded Accountant Pack ZIP."""

from __future__ import annotations

import io
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws
from openpyxl import load_workbook

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
if str(LAYER_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_DIR))

from ca_workbook import SHEET_NAMES, build_ca_xlsx_bytes  # noqa: E402
from pack_builder import build_accountant_pack_zip_to_path  # noqa: E402


def _sample_expenses() -> list[dict[str, Any]]:
    return [
        {
            "expenseId": "e1",
            "receiptId": "r1",
            "vendorName": "Krishna Trading Co",
            "gstin": "27AAKCK4812P1Z5",
            "invoiceNumber": "KTC/01",
            "invoiceDate": "2026-12-05",
            "documentType": "INVOICE",
            "subtotal": Decimal("1000.00"),
            "taxableValue": Decimal("1000.00"),
            "cgst": Decimal("90.00"),
            "sgst": Decimal("90.00"),
            "igst": Decimal("0.00"),
            "cess": Decimal("0.00"),
            "tax": Decimal("180.00"),
            "total": Decimal("1180.00"),
            "paymentMethod": "UPI",
            "category": "Groceries",
            "status": "CONFIRMED",
            "gstSlabs": [{"rate": "18", "taxableValue": "1000.00", "cgst": "90.00", "sgst": "90.00"}],
            "lineItems": [{"description": "Oil", "hsn": "1514", "quantity": Decimal("2"), "price": Decimal("1000.00"), "gstRate": "18"}],
        },
        {
            "expenseId": "e2",
            "receiptId": "r2",
            "vendorName": "Multi Slab Wholesalers",
            "gstin": "27AABCK7241A1Z0",
            "gstinWarning": "Checksum mismatch",
            "invoiceNumber": "MS/02",
            "invoiceDate": "2026-12-10",
            "documentType": "INVOICE",
            "subtotal": Decimal("2000.00"),
            "taxableValue": Decimal("2000.00"),
            "cgst": Decimal("115.00"),
            "sgst": Decimal("115.00"),
            "tax": Decimal("230.00"),
            "total": Decimal("2230.00"),
            "paymentMethod": "BANK",
            "paymentStatus": "UNPAID",
            "balanceDue": Decimal("2230.00"),
            "dueDate": "2026-12-25",
            "category": "Office Supplies",
            "status": "CONFIRMED",
            "gstSlabs": [
                {"rate": "5", "taxableValue": "1000.00", "cgst": "25.00", "sgst": "25.00"},
                {"rate": "18", "taxableValue": "1000.00", "cgst": "90.00", "sgst": "90.00"},
            ],
        },
        {
            "expenseId": "e3",
            "receiptId": "r3",
            "vendorName": "=SUM(1+1)",
            "gstin": "",
            "invoiceNumber": "CN/03",
            "invoiceDate": "2026-12-12",
            "documentType": "CREDIT_NOTE",
            "subtotal": Decimal("-500.00"),
            "taxableValue": Decimal("-500.00"),
            "cgst": Decimal("-45.00"),
            "sgst": Decimal("-45.00"),
            "tax": Decimal("-90.00"),
            "total": Decimal("-590.00"),
            "paymentMethod": "CASH",
            "category": "Groceries",
            "status": "CONFIRMED",
            "gstSlabs": [{"rate": "18", "taxableValue": "-500.00", "cgst": "-45.00", "sgst": "-45.00"}],
        },
        {
            "expenseId": "e4",
            "receiptId": "r4",
            "vendorName": "Very Long Supplier Name " + ("X" * 90),
            "gstin": "",
            "invoiceNumber": "",
            "invoiceDate": "2027-01-04",
            "documentType": "INVOICE",
            "subtotal": Decimal("1000.00"),
            "taxableValue": Decimal("1000.00"),
            "igst": Decimal("120.00"),
            "tax": Decimal("120.00"),
            "total": Decimal("1120.00"),
            "paymentMethod": "CARD",
            "category": "Travel",
            "status": "NEEDS_REVIEW",
            "autopilotReason": "Missing invoice number",
            "gstSlabs": [{"rate": "12", "taxableValue": "1000.00", "igst": "120.00"}],
        },
    ]


def test_ca_workbook_sheets_cached_formulas_checks_and_injection():
    items = _sample_expenses()
    xlsx = build_ca_xlsx_bytes(
        items,
        from_date="2026-12-01",
        to_date="2027-01-31",
        status_filter="ALL",
        setup_info={"shopName": "Demo Kirana", "gstin": "27AAGCV5291M1Z2"},
        bill_archive_paths={"e1": "bills/2026-12-05_Krishna_KTC01.jpg"},
    )

    wb_f = load_workbook(io.BytesIO(xlsx), data_only=False)
    wb_v = load_workbook(io.BytesIO(xlsx), data_only=True)

    assert tuple(wb_f.sheetnames) == SHEET_NAMES
    assert wb_f["GST Register"].freeze_panes == "E2"

    # Every formula cell has both a formula (data_only=False) and a cached value (data_only=True)
    ws_sum_f = wb_f["Summary"]
    ws_sum_v = wb_v["Summary"]
    assert str(ws_sum_f["B11"].value).startswith("=")
    assert ws_sum_v["B11"].value == pytest.approx(3940.00, abs=0.01)  # 1180 + 2230 - 590 + 1120

    ws_reg_f = wb_f["GST Register"]
    ws_reg_v = wb_v["GST Register"]
    assert str(ws_reg_f["Q6"].value).startswith("=SUBTOTAL(9,")
    assert ws_reg_v["Q6"].value == pytest.approx(3940.00, abs=0.01)
    assert ws_reg_v["O6"].value == pytest.approx(440.00, abs=0.01)  # 180 + 230 - 90 + 120

    # Rate-wise tax equals register tax
    assert wb_v["Rate-wise Tax"]["L7"].value == pytest.approx(440.00, abs=0.01)

    # Formula-injection vendor escaped as literal string
    vendors = [ws_reg_f.cell(row=r, column=4).value for r in range(2, 6)]
    assert "'=SUM(1+1)" in vendors

    # Checks sheet shows OK on all 4 reconciliation rows (cached!)
    ws_chk_v = wb_v["Checks"]
    for r in range(2, 6):
        assert ws_chk_v.cell(row=r, column=5).value == "OK"
        assert ws_chk_v.cell(row=r, column=4).value == pytest.approx(0.0, abs=0.01)


def test_ca_workbook_zero_and_300_bills():
    empty_xlsx = build_ca_xlsx_bytes([], from_date="2026-12-01", to_date="2026-12-31", status_filter="CONFIRMED")
    wb_e = load_workbook(io.BytesIO(empty_xlsx), data_only=True)
    assert wb_e["Summary"]["A3"].value == "No confirmed bills in this period."

    many = [
        {
            "expenseId": f"id-{i}",
            "vendorName": f"Supplier {i % 20}",
            "invoiceNumber": f"INV-{i}",
            "invoiceDate": "2026-12-15",
            "subtotal": Decimal("100.00"),
            "taxableValue": Decimal("100.00"),
            "cgst": Decimal("9.00"),
            "sgst": Decimal("9.00"),
            "tax": Decimal("18.00"),
            "total": Decimal("118.00"),
            "status": "CONFIRMED",
        }
        for i in range(300)
    ]
    big_xlsx = build_ca_xlsx_bytes(many, from_date="2026-12-01", to_date="2026-12-31", status_filter="CONFIRMED")
    wb_b = load_workbook(io.BytesIO(big_xlsx), data_only=True)
    assert wb_b["Summary"]["B11"].value == pytest.approx(300 * 118.00, abs=0.01)
    assert wb_b["Checks"]["E2"].value == "OK"


@mock_aws
def test_upgraded_ca_pack_zip_contents():
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="pack-bkt")
    s3.put_object(Bucket="pack-bkt", Key="uploads/u1/r1/original.jpg", Body=b"\xff\xd8\xff\xe0TESTJPG")

    expenses = _sample_expenses()[:1]
    receipts = {"r1": {"userId": "u1", "receiptId": "r1", "s3Key": "uploads/u1/r1/original.jpg", "contentType": "image/jpeg"}}

    with tempfile.TemporaryDirectory() as td:
        zpath = str(Path(td) / "pack.zip")
        meta = build_accountant_pack_zip_to_path(
            output_zip_path=zpath,
            user_id="u1",
            expenses=expenses,
            receipts_by_id=receipts,
            bucket="pack-bkt",
            s3_client=s3,
            from_date="2026-12-01",
            to_date="2026-12-31",
            status_filter="CONFIRMED",
            include_images=True,
        )
        assert meta["expenseCount"] == 1
        with zipfile.ZipFile(zpath, "r") as zf:
            names = set(zf.namelist())
            assert "01_CA_Workbook/CA_Pack_2026-12.xlsx" in names
            assert "04_CSV_Tally_Import/Purchase_Register_GSTR2B.csv" in names
            assert "04_CSV_Tally_Import/Tally_Purchase_Vouchers_2026-12.xml" in names
            assert "Summary_2026-12.pdf" in names
            assert "README_FOR_CA.txt" in names
            assert any(n.startswith("02_Purchase_Bills/") for n in names)

            # Parse Tally XML
            xml_bytes = zf.read("04_CSV_Tally_Import/Tally_Purchase_Vouchers_2026-12.xml")
            root = ET.fromstring(xml_bytes)
            assert root.tag == "ENVELOPE"

            # PDF non-empty
            pdf_bytes = zf.read("Summary_2026-12.pdf")
            assert pdf_bytes.startswith(b"%PDF-")

            # CSV UTF-8 BOM
            csv_bytes = zf.read("04_CSV_Tally_Import/Purchase_Register_GSTR2B.csv")
            assert csv_bytes.startswith(b"\xef\xbb\xbf")
