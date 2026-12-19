"""Comprehensive pytest suite for Feature 5 (Refund Tracker, Payment Method, Net Spend & Backfill)."""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws
from openpyxl import load_workbook

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
EXPORT_DIR = ROOT_DIR / "backend" / "functions" / "export"

for p in (str(LAYER_PYTHON_DIR), str(EXPORT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from analytics import compute_analytics_summary, compute_budget_statuses  # noqa: E402
from exports_builder import build_csv_bytes, build_export_preview, build_xlsx_bytes  # noqa: E402
from insights_engine import detect_insights  # noqa: E402
from refunds import (  # noqa: E402
    detect_document_type,
    detect_payment_method,
    find_refund_match_candidates,
)
from validation import compute_dup_hash  # noqa: E402


def _load_fn(name: str, rel_path: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT_DIR / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


enrich_app = _load_fn("enrich_app_f5", "backend/functions/enrich/app.py")
save_expense_app = _load_fn("save_expense_app_f5", "backend/functions/save_expense/app.py")
review_api_app = _load_fn("review_api_app_f5", "backend/functions/review_api/app.py")
list_expenses_app = _load_fn("list_expenses_app_f5", "backend/functions/list_expenses/app.py")
daily_reminders_app = _load_fn("daily_reminders_app_f5", "backend/functions/daily_reminders/app.py")
backfill_mod = _load_fn("backfill_enrich_mod", "scripts/backfill_enrich.py")

BUCKET = "test-f5-bucket"
EXPENSES_TABLE = "test-f5-expenses"
RECEIPTS_TABLE = "test-f5-receipts"
CATEGORIES_TABLE = "test-f5-categories"
CORRECTIONS_TABLE = "test-f5-corrections"
WARRANTY_TABLE = "test-f5-warranty"
INSIGHTS_TABLE = "test-f5-insights"
USER_PREFS_TABLE = "test-f5-prefs"


def _setup_aws(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("RECEIPTS_BUCKET", BUCKET)
    monkeypatch.setenv("EXPENSES_TABLE", EXPENSES_TABLE)
    monkeypatch.setenv("RECEIPTS_TABLE", RECEIPTS_TABLE)
    monkeypatch.setenv("CATEGORIES_TABLE", CATEGORIES_TABLE)
    monkeypatch.setenv("CORRECTIONS_TABLE", CORRECTIONS_TABLE)
    monkeypatch.setenv("WARRANTY_ITEMS_TABLE", WARRANTY_TABLE)
    monkeypatch.setenv("INSIGHTS_TABLE", INSIGHTS_TABLE)
    monkeypatch.setenv("USER_PREFS_TABLE", USER_PREFS_TABLE)
    monkeypatch.setenv("REFUND_EXPECTED_DAYS", "14")
    monkeypatch.setenv("WARRANTY_LLM_ENABLED", "false")
    monkeypatch.setenv("SENDER_EMAIL", "")

    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=EXPENSES_TABLE,
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "expenseId", "KeyType": "RANGE"}],
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "dupHash", "AttributeType": "S"},
            {"AttributeName": "vendorKey", "AttributeType": "S"},
            {"AttributeName": "invoiceDate", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {"IndexName": "ByDupHash", "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "dupHash", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "KEYS_ONLY"}},
            {"IndexName": "ByVendorKey", "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "vendorKey", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "ALL"}},
            {"IndexName": "ByDate", "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "invoiceDate", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "KEYS_ONLY"}},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    for tname, sk in ((CATEGORIES_TABLE, "categoryName"), (CORRECTIONS_TABLE, "vendorKey"), (WARRANTY_TABLE, "warrantyId"), (INSIGHTS_TABLE, "insightId")):
        ddb.create_table(
            TableName=tname,
            KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": sk, "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": sk, "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
    ddb.create_table(
        TableName=USER_PREFS_TABLE,
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    return s3, ddb


def _api_event(method: str, path: str, user_id: str, *, path_params: dict[str, str] | None = None, query: dict[str, str] | None = None, body: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "rawPath": path,
        "requestContext": {"requestId": "req-5", "http": {"method": method}, "authorizer": {"jwt": {"claims": {"sub": user_id}}}},
        "pathParameters": path_params or {},
        "queryStringParameters": query or {},
        "body": json.dumps(body) if body is not None else None,
    }


def test_document_type_and_payment_method_detection_and_ambiguity() -> None:
    assert detect_document_type({"vendorName": "Amazon", "total": "500.00"}, ["Tax Invoice"]) == "INVOICE"
    assert detect_document_type({"vendorName": "Amazon", "total": "-500.00"}, []) == "CREDIT_NOTE"
    assert detect_document_type({"vendorName": "Flipkart", "total": "500.00"}, ["Credit Note #12"]) == "CREDIT_NOTE"
    assert detect_document_type({"vendorName": "DMart", "total": "250.00"}, ["Sales Return Slip"]) == "RETURN"
    assert detect_document_type({"vendorName": "Local", "total": "100.00"}, ["वापसी रसीद"]) == "RETURN"
    # Non-returnable disclaimer must NOT false-trigger RETURN
    assert detect_document_type({"vendorName": "Store", "total": "200.00"}, ["Goods once sold non-returnable"]) == "INVOICE"

    assert detect_payment_method(["Paid via GPay UPI"]) == "UPI"
    assert detect_payment_method(["VISA Credit Card POS"]) == "CARD"
    assert detect_payment_method(["NEFT Transfer Ref 123"]) == "NETBANKING"
    assert detect_payment_method(["Amazon Pay Wallet"]) == "WALLET"
    assert detect_payment_method(["Paid in Cash"]) == "CASH"
    # Conflicting payment methods -> UNKNOWN
    assert detect_payment_method(["Cash 200 and UPI 300"]) == "UNKNOWN"


def test_dup_hash_unchanged_for_invoice_and_differs_for_credit_note() -> None:
    h_default = compute_dup_hash("DMart", "2026-04-01", Decimal("500.00"))
    h_invoice = compute_dup_hash("DMart", "2026-04-01", Decimal("500.00"), document_type="INVOICE")
    h_credit = compute_dup_hash("DMart", "2026-04-01", Decimal("500.00"), document_type="CREDIT_NOTE")
    assert h_default == h_invoice
    assert h_credit != h_invoice


@mock_aws
def test_save_expense_stores_positive_credit_note_with_suggested_matches_and_link_unlink(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, ddb = _setup_aws(monkeypatch)

    # Save original invoice marked PENDING refund
    save_expense_app.lambda_handler(
        {
            "userId": "u1",
            "receiptId": "inv-1",
            "key": "uploads/u1/inv-1/orig.jpg",
            "contentType": "image/jpeg",
            "extraction": {"vendorName": "Amazon India", "invoiceDate": "2026-04-01", "total": "1000.00"},
            "issues": [],
            "needsReview": False,
            "dupHash": compute_dup_hash("Amazon India", "2026-04-01", "1000.00"),
            "categorization": {"vendorKey": "amazon india", "category": "Shopping", "categorySource": "AGENT"},
            "enrichResult": {"documentType": "INVOICE", "paymentMethod": "CARD", "paymentMethodSource": "PRINTED"},
        },
        None,
    )

    # Mark pending refund via API
    r_pend = review_api_app.lambda_handler(
        _api_event("POST", "/expenses/inv-1/refund", "u1", path_params={"expenseId": "inv-1"}, body={"status": "PENDING", "expectedBy": "2026-04-15"}),
        None,
    )
    assert r_pend["statusCode"] == 200
    assert json.loads(r_pend["body"])["expense"]["refundStatus"] == "PENDING"

    # Save partial credit note 400.00 (printed negative)
    save_expense_app.lambda_handler(
        {
            "userId": "u1",
            "receiptId": "cn-1",
            "key": "uploads/u1/cn-1/orig.jpg",
            "contentType": "image/jpeg",
            "extraction": {"vendorName": "Amazon India", "invoiceDate": "2026-04-05", "total": "-400.00"},
            "issues": [{"code": "TOTAL_NOT_POSITIVE", "severity": "ERROR", "field": "total", "message": "x"}],
            "needsReview": True,
            "dupHash": compute_dup_hash("Amazon India", "2026-04-05", "-400.00"),
            "categorization": {"vendorKey": "amazon india", "category": None},
            "enrichResult": {"documentType": "CREDIT_NOTE", "paymentMethod": "CARD", "paymentMethodSource": "PRINTED"},
        },
        None,
    )
    cn1 = ddb.Table(EXPENSES_TABLE).get_item(Key={"userId": "u1", "expenseId": "cn-1"})["Item"]
    assert cn1["total"] == Decimal("400.00")
    assert cn1["documentType"] == "CREDIT_NOTE"
    assert cn1["suggestedMatches"][0]["expenseId"] == "inv-1"

    # Link partial credit note -> original becomes PARTIAL, credit inherits category
    r_link1 = review_api_app.lambda_handler(
        _api_event("POST", "/expenses/cn-1/link", "u1", path_params={"expenseId": "cn-1"}, body={"originalId": "inv-1"}),
        None,
    )
    assert r_link1["statusCode"] == 200
    b1 = json.loads(r_link1["body"])
    assert b1["original"]["refundStatus"] == "PARTIAL"
    assert b1["original"]["refundedAmount"] == "400.00"
    assert b1["expense"]["linkedExpenseId"] == "inv-1"
    assert b1["expense"]["category"] == "Shopping"

    # Save second credit note 700.00 -> linking would exceed 1000.00 (400 + 700 > 1000) -> 409 OVER_REFUND
    ddb.Table(EXPENSES_TABLE).put_item(
        Item={"userId": "u1", "expenseId": "cn-over", "documentType": "CREDIT_NOTE", "total": Decimal("700.00"), "version": 1, "editHistory": []}
    )
    r_over = review_api_app.lambda_handler(
        _api_event("POST", "/expenses/cn-over/link", "u1", path_params={"expenseId": "cn-over"}, body={"originalId": "inv-1"}),
        None,
    )
    assert r_over["statusCode"] == 409
    assert json.loads(r_over["body"])["error"]["code"] == "OVER_REFUND"

    # Save matching remaining 600.00 credit note -> links cleanly and transitions original to REFUNDED
    ddb.Table(EXPENSES_TABLE).put_item(
        Item={"userId": "u1", "expenseId": "cn-2", "documentType": "CREDIT_NOTE", "total": Decimal("600.00"), "version": 1, "editHistory": []}
    )
    r_link2 = review_api_app.lambda_handler(
        _api_event("POST", "/expenses/cn-2/link", "u1", path_params={"expenseId": "cn-2"}, body={"originalId": "inv-1"}),
        None,
    )
    assert r_link2["statusCode"] == 200
    assert json.loads(r_link2["body"])["original"]["refundStatus"] == "REFUNDED"
    assert json.loads(r_link2["body"])["original"]["refundedAmount"] == "1000.00"

    # Unlink cn-2 -> reverses original back to PARTIAL (400.00)
    r_unlink = review_api_app.lambda_handler(
        _api_event("POST", "/expenses/cn-2/unlink", "u1", path_params={"expenseId": "cn-2"}),
        None,
    )
    assert r_unlink["statusCode"] == 200
    assert json.loads(r_unlink["body"])["original"]["refundStatus"] == "PARTIAL"
    assert json.loads(r_unlink["body"])["original"]["refundedAmount"] == "400.00"

    # Other user isolation check
    assert review_api_app.lambda_handler(
        _api_event("POST", "/expenses/inv-1/refund", "u2", path_params={"expenseId": "inv-1"}, body={"status": "PENDING"}),
        None,
    )["statusCode"] == 404


def test_refund_matching_excludes_old_over90d_and_refunded() -> None:
    credit = {"expenseId": "c1", "documentType": "CREDIT_NOTE", "vendorKey": "flipkart", "invoiceDate": "2026-06-01", "total": "300.00"}
    candidates = [
        {"expenseId": "ok-pending", "documentType": "INVOICE", "vendorKey": "flipkart", "invoiceDate": "2026-05-20", "total": "500.00", "refundStatus": "PENDING"},
        {"expenseId": "too-old", "documentType": "INVOICE", "vendorKey": "flipkart", "invoiceDate": "2026-01-01", "total": "500.00", "refundStatus": "PENDING"},
        {"expenseId": "already-done", "documentType": "INVOICE", "vendorKey": "flipkart", "invoiceDate": "2026-05-25", "total": "500.00", "refundStatus": "REFUNDED"},
    ]
    res = find_refund_match_candidates(credit, candidates)
    assert [r["expenseId"] for r in res] == ["ok-pending"]


def test_net_spend_analytics_budgets_exports_and_gst_reconcile() -> None:
    items = [
        {
            "expenseId": "inv-1",
            "invoiceDate": "2026-04-05",
            "vendorName": "Croma",
            "vendorKey": "croma",
            "category": "Shopping",
            "currency": "INR",
            "subtotal": "847.46",
            "tax": "152.54",
            "total": "1000.00",
            "taxableValue": "847.46",
            "cgst": "76.27",
            "sgst": "76.27",
            "status": "CONFIRMED",
            "paymentMethod": "UPI",
            "documentType": "INVOICE",
            "refundStatus": "PARTIAL",
            "refundedAmount": "300.00",
        },
        {
            "expenseId": "inv-2",
            "invoiceDate": "2026-04-10",
            "vendorName": "Swiggy",
            "vendorKey": "swiggy",
            "category": "Food & Dining",
            "currency": "INR",
            "subtotal": "200.00",
            "tax": "10.00",
            "total": "210.00",
            "status": "CONFIRMED",
            "paymentMethod": "CARD",
            "refundStatus": "PENDING",
            "refundExpectedBy": "2026-04-11",
        },
        {
            "expenseId": "cn-1",
            "invoiceDate": "2026-04-12",
            "vendorName": "Croma",
            "vendorKey": "croma",
            "category": "Shopping",
            "currency": "INR",
            "subtotal": "254.24",
            "tax": "45.76",
            "total": "300.00",
            "taxableValue": "254.24",
            "cgst": "22.88",
            "sgst": "22.88",
            "status": "CONFIRMED",
            "documentType": "CREDIT_NOTE",
            "paymentMethod": "UPI",
        },
    ]

    summary = compute_analytics_summary(
        items, [], from_date="2026-04-01", to_date="2026-04-30", prev_from="2026-03-01", prev_to="2026-03-31"
    )
    inr = summary["currencies"][0]
    assert inr["grossSpend"] == "1210.00"
    assert inr["creditNotesTotal"] == "300.00"
    assert inr["netSpend"] == "910.00"
    assert inr["totalSpend"] == "910.00"
    assert inr["invoiceCount"] == 2
    assert inr["averageBill"] == "605.00"  # (1000 + 210) / 2 invoices only

    # Budget uses cash-basis net spend: Shopping spent = 1000 - 300 = 700
    budgets = compute_budget_statuses(
        [{"budgetKey": "Shopping", "monthlyLimit": Decimal("1000.00"), "currency": "INR", "alertAtPercent": 80}],
        items,
        month_str="2026-04",
        reference_date=date(2026, 4, 20),
    )
    assert budgets["budgets"][0]["spent"] == "700.00"
    assert budgets["budgets"][0]["status"] == "OK"

    # Export preview + XLSX GST register negative row reconcile with dashboard net spend
    preview = build_export_preview(
        items, from_date="2026-04-01", to_date="2026-04-30", status_filter="CONFIRMED", excluded_needs_review_count=0, excluded_not_confirmed_count=0
    )
    assert preview["currencies"][0]["totalSpend"] == inr["netSpend"]

    wb = load_workbook(io.BytesIO(build_xlsx_bytes(items, from_date="2026-04-01", to_date="2026-04-30", status_filter="CONFIRMED")), data_only=False)
    ws_exp = wb["Expenses"]
    assert ws_exp.cell(row=1, column=17).value == "Document type"
    assert ws_exp.cell(row=1, column=18).value == "Payment method"
    assert ws_exp.cell(row=1, column=19).value == "Refund status"
    ws_gst = wb["GST register"]
    # Credit note row (date 2026-04-12 sorted last -> row 4) has negative total -300.00 and CREDIT_NOTE flag
    assert ws_gst.cell(row=4, column=10).value == Decimal("-300.00")
    assert "CREDIT_NOTE" in str(ws_gst.cell(row=4, column=12).value)

    csv_rows = list(csv.reader(io.StringIO(build_csv_bytes(items).decode("utf-8-sig"))))
    assert "Document type" in csv_rows[0]


@mock_aws
def test_list_expenses_backward_compat_and_backfill_enrich_dry_run_vs_apply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s3, ddb = _setup_aws(monkeypatch)
    s3.put_object(
        Bucket=BUCKET,
        Key="processed/u1/old-1/textract.json",
        Body=json.dumps(
            {"Blocks": [{"BlockType": "LINE", "Text": "Paid via PhonePe UPI"}, {"BlockType": "LINE", "Text": "Dell Monitor 24 month warranty"}]}
        ).encode("utf-8"),
    )
    tbl = ddb.Table(EXPENSES_TABLE)
    # Legacy expense without documentType, paymentMethod, refundStatus
    tbl.put_item(
        Item={
            "userId": "u1",
            "expenseId": "old-1",
            "vendorName": "Dell Store",
            "invoiceDate": "2026-04-01",
            "total": Decimal("12000.00"),
            "lineItems": [{"description": "Dell Monitor", "price": Decimal("12000.00")}],
            "status": "CONFIRMED",
            "createdAt": "2026-04-01T10:00:00Z",
        }
    )
    # USER-set paymentMethod must NEVER be overwritten
    tbl.put_item(
        Item={
            "userId": "u1",
            "expenseId": "user-1",
            "vendorName": "Shop",
            "invoiceDate": "2026-04-02",
            "total": Decimal("500.00"),
            "paymentMethod": "CASH",
            "paymentMethodSource": "USER",
            "status": "CONFIRMED",
            "createdAt": "2026-04-02T10:00:00Z",
        }
    )
    s3.put_object(
        Bucket=BUCKET,
        Key="processed/u1/user-1/textract.json",
        Body=json.dumps({"Blocks": [{"BlockType": "LINE", "Text": "VISA Card"}]}).encode("utf-8"),
    )

    # Search filter backward compat: filtering documentType=INVOICE & paymentMethod=UNKNOWN finds old-1
    r_list = list_expenses_app.lambda_handler(
        _api_event("GET", "/expenses", "u1", query={"documentType": "INVOICE", "paymentMethod": "UNKNOWN", "refundStatus": "NONE"}),
        None,
    )
    assert [e["expenseId"] for e in json.loads(r_list["body"])["expenses"]] == ["old-1"]

    # Dry run writes nothing
    dry = backfill_mod.run_backfill(
        s3_client=s3,
        ddb_resource=ddb,
        bucket=BUCKET,
        expenses_table_name=EXPENSES_TABLE,
        warranty_table_name=WARRANTY_TABLE,
        user_id="u1",
        include_warranty=True,
        apply=False,
    )
    assert dry["updatedExpenses"] == 0 and dry["warrantyCreated"] == 0
    assert tbl.get_item(Key={"userId": "u1", "expenseId": "old-1"})["Item"].get("paymentMethod") is None

    # Apply updates old-1 -> UPI + creates warranty item, leaves user-1 CASH untouched
    applied = backfill_mod.run_backfill(
        s3_client=s3,
        ddb_resource=ddb,
        bucket=BUCKET,
        expenses_table_name=EXPENSES_TABLE,
        warranty_table_name=WARRANTY_TABLE,
        user_id="u1",
        include_warranty=True,
        apply=True,
    )
    assert applied["updatedExpenses"] >= 1 and applied["warrantyCreated"] == 1
    assert tbl.get_item(Key={"userId": "u1", "expenseId": "old-1"})["Item"]["paymentMethod"] == "UPI"
    assert tbl.get_item(Key={"userId": "u1", "expenseId": "user-1"})["Item"]["paymentMethod"] == "CASH"


def test_refund_insights_overdue_and_match_suggested_idempotent() -> None:
    expenses = [
        {
            "expenseId": "e1",
            "vendorName": "Flipkart",
            "vendorKey": "flipkart",
            "invoiceDate": "2026-04-01",
            "total": "1000.00",
            "status": "CONFIRMED",
            "refundStatus": "PENDING",
            "refundExpectedBy": "2026-04-10",
            "documentType": "INVOICE",
        },
        {
            "expenseId": "c1",
            "vendorName": "Flipkart",
            "vendorKey": "flipkart",
            "invoiceDate": "2026-04-05",
            "total": "500.00",
            "status": "CONFIRMED",
            "documentType": "CREDIT_NOTE",
        },
    ]
    out1 = detect_insights(expenses, reference_date=date(2026, 4, 15))
    types = {i["type"]: i for i in out1}
    assert "REFUND_OVERDUE" in types and types["REFUND_OVERDUE"]["severity"] == "WARNING"
    assert "REFUND_MATCH_SUGGESTED" in types and types["REFUND_MATCH_SUGGESTED"]["severity"] == "INFO"
    # Same week produces identical insightId for idempotency
    out2 = detect_insights(expenses, reference_date=date(2026, 4, 16))
    id1 = next(i["insightId"] for i in out1 if i["type"] == "REFUND_OVERDUE")
    id2 = next(i["insightId"] for i in out2 if i["type"] == "REFUND_OVERDUE")
    assert id1 == id2
