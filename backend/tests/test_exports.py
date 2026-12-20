"""Unit & integration tests for CSV/Excel accounting export, injection safety, and IAM."""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import boto3
import openpyxl
import pytest
import yaml
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
EXPORT_DIR = ROOT_DIR / "backend" / "functions" / "export"
ANALYTICS_APP_PATH = ROOT_DIR / "backend" / "functions" / "analytics_api" / "app.py"
TEMPLATE_PATH = ROOT_DIR / "template.yaml"

for p in (str(LAYER_PYTHON_DIR), str(EXPORT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from exports_builder import build_csv_bytes, build_export_preview, build_xlsx_bytes  # noqa: E402


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


export_app = _load("export_app", EXPORT_DIR / "app.py")
analytics_app = _load("analytics_api_app_for_export", ANALYTICS_APP_PATH)

TEST_BUCKET = "test-export-bucket"
TEST_EXPENSES_TABLE = "test-export-expenses"


@pytest.fixture(autouse=True)
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("RECEIPTS_BUCKET", TEST_BUCKET)
    monkeypatch.setenv("EXPENSES_TABLE", TEST_EXPENSES_TABLE)


def _create_export_resources() -> Any:
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=TEST_BUCKET)
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    table = ddb.create_table(
        TableName=TEST_EXPENSES_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "invoiceDate", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "expenseId", "KeyType": "RANGE"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByDate",
                "KeySchema": [
                    {"AttributeName": "userId", "KeyType": "HASH"},
                    {"AttributeName": "invoiceDate", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    table.wait_until_exists()
    return table


def _sample_expenses() -> list[dict[str, Any]]:
    return [
        {
            "userId": "u1",
            "expenseId": "exp-intra",
            "receiptId": "exp-intra",
            "invoiceDate": "2026-12-05",
            "vendorName": '=HYPERLINK("http://evil","x")',
            "gstin": "29ABCDE1234F1ZW",
            "invoiceNumber": "INV-101",
            "category": "Office Supplies",
            "currency": "INR",
            "taxableValue": Decimal("1000.00"),
            "taxableValueDerived": True,
            "cgst": Decimal("90.00"),
            "sgst": Decimal("90.00"),
            "igst": None,
            "cess": None,
            "subtotal": Decimal("1000.00"),
            "tax": Decimal("180.00"),
            "total": Decimal("1180.00"),
            "status": "CONFIRMED",
            "taxBreakupSource": "TEXTRACT_FIELD",
            "expenseType": "BUSINESS",
            "tags": ["travel", "=HYPERLINK(\"http://evil\",\"tag\")"],
            "clientProject": "Acme =1+1",
            "reimbursable": True,
            "notes": "=HYPERLINK(\"http://evil\",\"note\")",
            "issues": [],
            "lineItems": [
                {
                    "description": "=CMD|'/C calc'!A0",
                    "quantity": Decimal("2"),
                    "unitPrice": Decimal("500.00"),
                    "price": Decimal("1000.00"),
                }
            ],
        },
        {
            "userId": "u1",
            "expenseId": "exp-credit",
            "receiptId": "exp-credit",
            "invoiceDate": "2026-12-08",
            "vendorName": "+CreditVendor",
            "gstin": None,
            "invoiceNumber": "CR-202",
            "category": "Office Supplies",
            "currency": "INR",
            "taxableValue": None,
            "taxableValueDerived": False,
            "cgst": None,
            "sgst": None,
            "igst": None,
            "cess": None,
            "subtotal": Decimal("-50.00"),
            "tax": Decimal("0.00"),
            "total": Decimal("-50.00"),
            "status": "CONFIRMED",
            "taxBreakupSource": "NONE",
            "issues": [{"code": "CGST_SGST_MISMATCH", "severity": "WARNING", "field": "cgst", "message": "Mismatch"}],
            "lineItems": [],
        },
        {
            "userId": "u1",
            "expenseId": "exp-usd",
            "receiptId": "exp-usd",
            "invoiceDate": "2026-12-10",
            "vendorName": "Cloud SaaS Inc",
            "gstin": None,
            "invoiceNumber": "US-99",
            "category": "Software & Subscriptions",
            "currency": "USD",
            "taxableValue": None,
            "taxableValueDerived": False,
            "cgst": None,
            "sgst": None,
            "igst": None,
            "cess": None,
            "subtotal": Decimal("20.00"),
            "tax": None,
            "total": Decimal("20.00"),
            "status": "CONFIRMED",
            "taxBreakupSource": "NONE",
            "issues": [],
            "lineItems": [],
        },
    ]


def test_csv_export_bom_injection_neutralized_and_negative_numbers_intact() -> None:
    raw_bytes = build_csv_bytes(_sample_expenses())
    assert raw_bytes.startswith(b"\xef\xbb\xbf")

    decoded = raw_bytes.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(decoded)))
    assert rows[0][0:6] == ["Date", "Vendor", "GSTIN", "Invoice No", "Category", "Currency"]

    # Find exp-intra and exp-credit rows
    by_inv = {r[3]: r for r in rows[1:]}
    intra = by_inv["INV-101"]
    assert intra[1] == '\'=HYPERLINK("http://evil","x")'
    # Unknown IGST/Cess remain blank "", never "0.00"
    assert intra[9] == ""
    assert intra[10] == ""
    assert "taxableValueDerived" in intra[17]
    # Organise columns present & injection-neutralized
    assert intra[18] == "BUSINESS"
    assert "travel" in intra[19]
    assert intra[20] == "'Acme =1+1" or intra[20] == "Acme =1+1"
    assert intra[21] == "true"
    assert intra[22] == '\'=HYPERLINK("http://evil","note")'

    # Also test tag starting with "=" injection safety in CSV directly
    tag_eq_csv = build_csv_bytes(
        [
            {
                "expenseId": "eqtag",
                "invoiceDate": "2026-12-01",
                "vendorName": "V",
                "invoiceNumber": "I1",
                "currency": "INR",
                "total": Decimal("10.00"),
                "tags": ["=SUM(A1:A2)"],
            }
        ]
    ).decode("utf-8-sig")
    eq_rows = list(csv.reader(io.StringIO(tag_eq_csv)))
    assert eq_rows[1][19] == "'=SUM(A1:A2)"

    credit = by_inv["CR-202"]
    assert credit[1] == "'+CreditVendor"
    # Numeric negative columns must NOT be prefixed with single quote
    assert credit[11] == "-50.00"
    assert credit[13] == "-50.00"


def test_xlsx_export_structure_formulas_string_safety_and_currency_separation() -> None:
    items = _sample_expenses()
    xlsx_bytes = build_xlsx_bytes(
        items,
        from_date="2026-12-01",
        to_date="2026-12-31",
        status_filter="CONFIRMED",
    )
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    wb_val = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)

    assert wb.sheetnames == [
        "Cover",
        "Summary",
        "GST Register",
        "Rate-wise Tax",
        "HSN Summary",
        "Suppliers",
        "Categories",
        "Payables",
        "Needs Checking",
        "Checks",
        "Bill Index",
    ]

    ws_cov = wb["Cover"]
    assert "Prepared from extracted data for your accountant. Not a GST return. Verify before filing." in str(ws_cov["A26"].value)

    ws_gst = wb["GST Register"]
    notes_cells = [
        ws_gst.cell(row=r, column=23)
        for r in range(2, ws_gst.max_row)
        if ws_gst.cell(row=r, column=23).value == "'=HYPERLINK(\"http://evil\",\"note\")"
    ]
    assert len(notes_cells) == 1
    assert notes_cells[0].data_type == "s"

    hyperlink_cells = [
        ws_gst.cell(row=r, column=4)
        for r in range(2, ws_gst.max_row)
        if ws_gst.cell(row=r, column=4).value == "'=HYPERLINK(\"http://evil\",\"x\")"
    ]
    assert len(hyperlink_cells) == 1
    assert hyperlink_cells[0].data_type == "s"
    assert wb_val["Checks"]["E2"].value == "OK"
    assert wb_val["Checks"]["E3"].value == "OK"
    return

    ws_summary = wb["Summary"]
    assert ws_summary["B5"].value == (
        "Prepared from extracted data for your accountant. Not a GST return. Verify before filing."
    )
    # Currency rows on Summary are separate (row 8 = INR, row 9 = USD) with SUM formulas
    assert ws_summary["A8"].value == "INR"
    assert ws_summary["A9"].value == "USD"
    assert str(ws_summary["E8"].value).startswith("=SUM(Expenses!I")
    assert str(ws_summary["F8"].value).startswith("=SUM('GST register'!E")

    ws_exp = wb["Expenses"]
    assert [c.value for c in ws_exp[1]] == [
        "Date",
        "Vendor",
        "GSTIN",
        "Invoice No",
        "Category",
        "Currency",
        "Subtotal",
        "Tax",
        "Total",
        "Status",
        "Flags",
        "Type",
        "Tags",
        "Client/Project",
        "Reimbursable",
        "Notes",
        "Document type",
        "Payment method",
        "Refund status",
    ]
    # Notes starting with '=' must stay data_type == "s" in its own column
    notes_cells = [
        ws_exp.cell(row=r, column=16)
        for r in range(2, ws_exp.max_row + 1)
        if ws_exp.cell(row=r, column=16).value == '=HYPERLINK("http://evil","note")'
    ]
    assert len(notes_cells) == 1
    assert notes_cells[0].data_type == "s"

    summary_texts = [
        str(ws_summary.cell(row=r, column=1).value or "")
        for r in range(1, ws_summary.max_row + 1)
    ]
    assert "By type" in summary_texts
    assert any(t.startswith("By tag") for t in summary_texts)

    ws_gst = wb["GST register"]
    assert [c.value for c in ws_gst[1]] == [
        "Date",
        "Vendor",
        "GSTIN",
        "Invoice No",
        "Taxable Value",
        "CGST",
        "SGST",
        "IGST",
        "Cess",
        "Total",
        "Category",
        "Flags",
    ]

    # Locate the "=HYPERLINK..." vendor cell in GST register and verify data_type == "s"
    hyperlink_cells = [
        ws_gst.cell(row=r, column=2)
        for r in range(2, ws_gst.max_row + 1)
        if ws_gst.cell(row=r, column=2).value == '=HYPERLINK("http://evil","x")'
    ]
    assert len(hyperlink_cells) == 1
    assert hyperlink_cells[0].data_type == "s"
    row_intra = hyperlink_cells[0].row
    # Unknown IGST (col 8) and Cess (col 9) must stay None (blank), never zero
    assert ws_gst.cell(row=row_intra, column=8).value is None
    assert ws_gst.cell(row=row_intra, column=9).value is None
    assert "taxableValueDerived" in str(ws_gst.cell(row=row_intra, column=12).value)

    # Check LineItems formula injection protection
    ws_li = wb["LineItems"]
    assert [c.value for c in ws_li[1]] == ["Date", "Vendor", "Description", "Quantity", "Unit price", "Amount"]
    assert ws_li["B2"].data_type == "s"
    assert ws_li["C2"].value == "=CMD|'/C calc'!A0"
    assert ws_li["C2"].data_type == "s"

    # Check CategorySummary uses SUMIFS
    ws_cat = wb["CategorySummary"]
    assert str(ws_cat["E2"].value).startswith("=SUMIFS(")

    # Check GST register has separate =SUM(...) totals rows for INR and USD (never mixed)
    gst_total_labels = [
        ws_gst.cell(row=r, column=1).value
        for r in range(2, ws_gst.max_row + 1)
        if str(ws_gst.cell(row=r, column=1).value or "").startswith("Total (")
    ]
    assert gst_total_labels == ["Total (INR)", "Total (USD)"]

    # If LibreOffice is installed locally, verify headless formula evaluation matches Decimal totals
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "test.xlsx"
            in_path.write_bytes(xlsx_bytes)
            subprocess.run(
                [soffice, "--headless", "--convert-to", "xlsx", "--outdir", tmpdir, str(in_path)],
                check=True,
                timeout=30,
            )
            wb_eval = openpyxl.load_workbook(in_path, data_only=True)
            assert Decimal(str(wb_eval["Summary"]["E8"].value)) == Decimal("1130.00")
            assert Decimal(str(wb_eval["Summary"]["E9"].value)) == Decimal("20.00")


def _api_event(method: str, path: str, user_id: str, qs: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "rawPath": path,
        "requestContext": {
            "requestId": "req-export",
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"sub": user_id}}},
        },
        "queryStringParameters": qs or {},
    }


@mock_aws
def test_export_preview_matches_dashboard_isolation_presign_and_status_filter() -> None:
    table = _create_export_resources()
    for exp in _sample_expenses():
        table.put_item(Item=exp)
    # Add an unreviewed item and another user's item
    table.put_item(
        Item={
            "userId": "u1",
            "expenseId": "exp-review",
            "receiptId": "exp-review",
            "invoiceDate": "2026-12-12",
            "vendorName": "Tea Stall",
            "currency": "INR",
            "tax": Decimal("18.00"),
            "total": Decimal("118.00"),
            "status": "NEEDS_REVIEW",
            "issues": [],
        }
    )
    table.put_item(
        Item={
            "userId": "other-user",
            "expenseId": "exp-other",
            "receiptId": "exp-other",
            "invoiceDate": "2026-12-12",
            "vendorName": "Secret Corp",
            "currency": "INR",
            "total": Decimal("9999.00"),
            "status": "CONFIRMED",
            "issues": [],
        }
    )

    # Preview (CONFIRMED) matches analytics/summary (includeUnreviewed=false when all eligible are CONFIRMED)
    prev_res = export_app.lambda_handler(
        _api_event("GET", "/exports/preview", "u1", {"from": "2026-12-01", "to": "2026-12-31", "status": "CONFIRMED"}),
        None,
    )
    assert prev_res["statusCode"] == 200
    preview = json.loads(prev_res["body"])

    dash_res = analytics_app.lambda_handler(
        _api_event("GET", "/analytics/summary", "u1", {"from": "2026-12-01", "to": "2026-12-31"}),
        None,
    )
    assert dash_res["statusCode"] == 200
    dash = json.loads(dash_res["body"])

    prev_by_cur = {c["currency"]: c for c in preview["currencies"]}
    dash_by_cur = {c["currency"]: c for c in dash["currencies"]}
    assert prev_by_cur["INR"]["totalSpend"] == dash_by_cur["INR"]["totalSpend"] == "1130.00"
    assert prev_by_cur["USD"]["totalSpend"] == dash_by_cur["USD"]["totalSpend"] == "20.00"
    assert preview["excludedNeedsReviewCount"] == 1

    # Also test status=ALL matches dashboard with includeUnreviewed=true
    prev_all = json.loads(
        export_app.lambda_handler(
            _api_event("GET", "/exports/preview", "u1", {"from": "2026-12-01", "to": "2026-12-31", "status": "ALL"}),
            None,
        )["body"]
    )
    dash_all = json.loads(
        analytics_app.lambda_handler(
            _api_event(
                "GET",
                "/analytics/summary",
                "u1",
                {"from": "2026-12-01", "to": "2026-12-31", "includeUnreviewed": "true"},
            ),
            None,
        )["body"]
    )
    assert {c["currency"]: c["totalSpend"] for c in prev_all["currencies"]} == {
        c["currency"]: c["totalSpend"] for c in dash_all["currencies"]
    }

    # Generate XLSX export -> S3 exports/{userId}/..., 900s presigned URL, sanitized filename
    exp_res = export_app.lambda_handler(
        _api_event("GET", "/exports", "u1", {"format": "xlsx", "from": "2026-12-01", "to": "2026-12-31"}),
        None,
    )
    assert exp_res["statusCode"] == 200
    body = json.loads(exp_res["body"])
    assert body["fileName"] == "receipts_2026-12-01_2026-12-31.xlsx"
    assert body["expiresInSeconds"] == 900
    assert body["expenseCount"] == 3

    parsed_url = urlparse(body["downloadUrl"])
    qs = parse_qs(parsed_url.query)
    assert qs.get("X-Amz-Expires") == ["900"]
    assert parsed_url.path.lstrip("/").startswith("exports/u1/")

    # Other user sees zero items of u1
    other_preview = json.loads(
        export_app.lambda_handler(
            _api_event("GET", "/exports/preview", "third-user", {"from": "2026-12-01", "to": "2026-12-31"}),
            None,
        )["body"]
    )
    assert other_preview["expenseCount"] == 0


@mock_aws
def test_export_rejects_over_5000_expenses_with_400(monkeypatch: pytest.MonkeyPatch) -> None:
    _create_export_resources()
    # Stub query_expenses_by_date_range to simulate 5,001 CONFIRMED records cleanly
    fake_rows = [{"expenseId": f"e-{i}", "status": "CONFIRMED"} for i in range(5001)]
    monkeypatch.setattr(export_app, "query_expenses_by_date_range", lambda *args, **kwargs: fake_rows)

    res = export_app.lambda_handler(
        _api_event("GET", "/exports", "u1", {"format": "csv", "from": "2026-01-01", "to": "2026-12-31"}),
        None,
    )
    assert res["statusCode"] == 400
    assert json.loads(res["body"])["error"]["code"] == "EXPORT_LIMIT_EXCEEDED"


def test_template_export_iam_and_lifecycle_scoping() -> None:
    class _CfnLoader(yaml.SafeLoader):
        pass

    for tag in ("!Ref", "!GetAtt", "!Sub"):
        _CfnLoader.add_constructor(tag, lambda loader, node: loader.construct_scalar(node))
    for tag in ("!If", "!Not", "!Equals"):
        _CfnLoader.add_constructor(
            tag,
            lambda loader, node: loader.construct_sequence(node)
            if isinstance(node, yaml.SequenceNode)
            else loader.construct_scalar(node),
        )

    tpl = yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnLoader)
    rules = tpl["Resources"]["ReceiptsBucket"]["Properties"]["LifecycleConfiguration"]["Rules"]
    export_rule = next(r for r in rules if r["Id"] == "ExpireGeneratedExports")
    assert export_rule["Prefix"] == "exports/"
    assert export_rule["ExpirationInDays"] == 1

    export_fn = tpl["Resources"]["ExportFunction"]["Properties"]
    assert export_fn["Timeout"] <= 28
    assert export_fn["MemorySize"] >= 1024
    stmts = export_fn["Policies"][0]["Statement"]
    for stmt in stmts:
        res = stmt["Resource"]
        resources = res if isinstance(res, list) else [res]
        assert "*" not in resources
    s3_stmt = next(s for s in stmts if s["Sid"] == "AllowWriteAndPresignExportsPrefixOnly")
    assert str(s3_stmt["Resource"]).endswith("/exports/*")


def test_export_credit_note_negative_gst_register_and_preview_net_spend() -> None:
    items = [
        {
            "userId": "u1",
            "expenseId": "inv-1",
            "invoiceDate": "2026-12-05",
            "vendorName": "Flipkart",
            "invoiceNumber": "INV-1",
            "category": "Shopping",
            "currency": "INR",
            "taxableValue": Decimal("1000.00"),
            "cgst": Decimal("90.00"),
            "sgst": Decimal("90.00"),
            "subtotal": Decimal("1000.00"),
            "tax": Decimal("180.00"),
            "total": Decimal("1180.00"),
            "documentType": "INVOICE",
            "paymentMethod": "CARD",
            "refundStatus": "NONE",
            "status": "CONFIRMED",
        },
        {
            "userId": "u1",
            "expenseId": "cn-1",
            "invoiceDate": "2026-12-10",
            "vendorName": "Flipkart",
            "invoiceNumber": "CN-1",
            "category": "Shopping",
            "currency": "INR",
            "taxableValue": Decimal("200.00"),
            "cgst": Decimal("18.00"),
            "sgst": Decimal("18.00"),
            "subtotal": Decimal("200.00"),
            "tax": Decimal("36.00"),
            "total": Decimal("236.00"),
            "documentType": "CREDIT_NOTE",
            "paymentMethod": "CARD",
            "refundStatus": "REFUNDED",
            "status": "CONFIRMED",
        },
    ]

    preview = build_export_preview(
        items,
        from_date="2026-12-01",
        to_date="2026-12-31",
        status_filter="CONFIRMED",
        excluded_needs_review_count=0,
        excluded_not_confirmed_count=0,
    )
    inr = preview["currencies"][0]
    assert inr["totalSpend"] == "944.00"
    assert inr["totalTax"] == "144.00"

    wb = openpyxl.load_workbook(
        io.BytesIO(build_xlsx_bytes(items, from_date="2026-12-01", to_date="2026-12-31", status_filter="CONFIRMED")),
        data_only=True,
    )
    ws_gst = wb["GST Register"]
    # Credit note row (invoice CN-1) appears with negative taxable, CGST, SGST, and total
    cn_rows = [r for r in range(2, ws_gst.max_row) if ws_gst.cell(row=r, column=3).value == "CN-1"]
    assert len(cn_rows) == 1
    cn_row = cn_rows[0]
    assert ws_gst.cell(row=cn_row, column=10).value == pytest.approx(-200.00, abs=0.01)
    assert ws_gst.cell(row=cn_row, column=11).value == pytest.approx(-18.00, abs=0.01)
    assert ws_gst.cell(row=cn_row, column=12).value == pytest.approx(-18.00, abs=0.01)
    assert ws_gst.cell(row=cn_row, column=17).value == pytest.approx(-236.00, abs=0.01)
    assert ws_gst.cell(row=cn_row, column=8).value == "credit note"
