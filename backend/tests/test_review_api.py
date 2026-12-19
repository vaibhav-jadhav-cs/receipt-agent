"""Unit tests for review_api and list_expenses endpoints using moto."""

from __future__ import annotations

import importlib.util
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
REVIEW_API_PATH = ROOT_DIR / "backend" / "functions" / "review_api" / "app.py"
LIST_EXPENSES_PATH = ROOT_DIR / "backend" / "functions" / "list_expenses" / "app.py"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


review_app = _load("review_api_app", REVIEW_API_PATH)
list_expenses_app = _load("list_expenses_app", LIST_EXPENSES_PATH)

TEST_BUCKET = "test-receipts-bucket"
TEST_RECEIPTS_TABLE = "test-receipts"
TEST_EXPENSES_TABLE = "test-expenses"
TEST_CORRECTIONS_TABLE = "test-corrections"
TEST_CATEGORIES_TABLE = "test-categories"


@pytest.fixture(autouse=True)
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("RECEIPTS_BUCKET", TEST_BUCKET)
    monkeypatch.setenv("RECEIPTS_TABLE", TEST_RECEIPTS_TABLE)
    monkeypatch.setenv("EXPENSES_TABLE", TEST_EXPENSES_TABLE)
    monkeypatch.setenv("CORRECTIONS_TABLE", TEST_CORRECTIONS_TABLE)
    monkeypatch.setenv("CATEGORIES_TABLE", TEST_CATEGORIES_TABLE)


def _create_resources() -> tuple[Any, Any, Any]:
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=TEST_BUCKET)
    ddb = boto3.resource("dynamodb", region_name="us-east-1")

    receipts = ddb.create_table(
        TableName=TEST_RECEIPTS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "receiptId", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "receiptId", "KeyType": "RANGE"},
        ],
    )
    expenses = ddb.create_table(
        TableName=TEST_EXPENSES_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "dupHash", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "expenseId", "KeyType": "RANGE"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByDupHash",
                "KeySchema": [
                    {"AttributeName": "userId", "KeyType": "HASH"},
                    {"AttributeName": "dupHash", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ],
    )
    corrections = ddb.create_table(
        TableName=TEST_CORRECTIONS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "vendorKey", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "vendorKey", "KeyType": "RANGE"},
        ],
    )
    categories = ddb.create_table(
        TableName=TEST_CATEGORIES_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "categoryName", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "categoryName", "KeyType": "RANGE"},
        ],
    )
    receipts.wait_until_exists()
    expenses.wait_until_exists()
    corrections.wait_until_exists()
    categories.wait_until_exists()
    return receipts, expenses, corrections


def _api_event(method: str, path: str, user_id: str, expense_id: str | None = None, body: dict | None = None, qs: dict | None = None) -> dict[str, Any]:
    event: dict[str, Any] = {
        "rawPath": path,
        "requestContext": {
            "requestId": "req-1",
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"sub": user_id}}},
        },
        "pathParameters": {"expenseId": expense_id} if expense_id else {},
        "queryStringParameters": qs or {},
        "isBase64Encoded": False,
    }
    if body is not None:
        event["body"] = json.dumps(body)
    return event


def _seed_expense(receipts_table: Any, expenses_table: Any, user_id: str = "u1", expense_id: str = "exp-1", *, with_error: bool = False) -> None:
    receipts_table.put_item(
        Item={
            "userId": user_id,
            "receiptId": expense_id,
            "status": "PROCESSED",
            "createdAt": "2026-12-10T10:00:00Z",
            "contentType": "image/jpeg",
            "s3Key": f"uploads/{user_id}/{expense_id}/original.jpg",
        }
    )
    issues = (
        [{"code": "MISSING_TOTAL", "severity": "ERROR", "field": "total", "message": "Total missing"}]
        if with_error
        else [{"code": "LINE_ITEMS_SUM_MISMATCH", "severity": "WARNING", "field": "lineItems", "message": "Mismatch"}]
    )
    expenses_table.put_item(
        Item={
            "userId": user_id,
            "expenseId": expense_id,
            "receiptId": expense_id,
            "s3Key": f"uploads/{user_id}/{expense_id}/original.jpg",
            "contentType": "image/jpeg",
            "status": "NEEDS_REVIEW",
            "createdAt": "2026-12-10T10:00:00Z",
            "vendorName": "Old Vendor Name",
            "invoiceDate": "2026-12-10",
            "currency": "INR",
            "subtotal": Decimal("100.00"),
            "tax": Decimal("18.00"),
            "total": None if with_error else Decimal("118.00"),
            "lineItems": [{"description": "Item", "quantity": Decimal("1"), "unitPrice": Decimal("90.00"), "price": Decimal("90.00")}],
            "fieldConfidence": {"vendorName": Decimal("95"), "invoiceDate": Decimal("92"), "total": Decimal("95")},
            "fieldGeometry": {"vendorName": {"page": 1, "left": Decimal("0.1"), "top": Decimal("0.1"), "width": Decimal("0.2"), "height": Decimal("0.04")}},
            "fieldSource": {"vendorName": "textract"},
            "alternatives": {"vendorName": {"textract": "Old Vendor Name", "bedrock": "Corrected Vendor"}},
            "issues": issues,
            "needsReview": True,
            "version": 1,
            "editHistory": [],
            "category": None,
        }
    )


@mock_aws
def test_get_expense_returns_404_for_other_user() -> None:
    receipts, expenses, _ = _create_resources()
    _seed_expense(receipts, expenses, user_id="owner-1", expense_id="exp-secret")

    res_other = review_app.lambda_handler(
        _api_event("GET", "/expenses/exp-secret", user_id="other-user", expense_id="exp-secret"),
        None,
    )
    assert res_other["statusCode"] == 404

    res_owner = review_app.lambda_handler(
        _api_event("GET", "/expenses/exp-secret", user_id="owner-1", expense_id="exp-secret"),
        None,
    )
    assert res_owner["statusCode"] == 200
    body = json.loads(res_owner["body"])
    assert body["expense"]["expenseId"] == "exp-secret"
    assert body["originalUrl"].startswith("https://")
    assert "vendorName" in body["expense"]["fieldGeometry"]


@mock_aws
def test_patch_expense_optimistic_lock_409_and_revalidation() -> None:
    receipts, expenses, _ = _create_resources()
    _seed_expense(receipts, expenses, user_id="u1", expense_id="exp-1", with_error=False)

    # Fix lineItems so sum matches subtotal (100.00) + fix vendorName -> issues clear, status -> VALIDATED
    patch_ok = review_app.lambda_handler(
        _api_event(
            "PATCH",
            "/expenses/exp-1",
            user_id="u1",
            expense_id="exp-1",
            body={
                "version": 1,
                "vendorName": "Corrected Vendor",
                "lineItems": [{"description": "Item", "quantity": "1", "unitPrice": "100.00", "price": "100.00"}],
            },
        ),
        None,
    )
    assert patch_ok["statusCode"] == 200
    updated = json.loads(patch_ok["body"])["expense"]
    assert updated["version"] == 2
    assert updated["status"] == "VALIDATED"
    assert updated["issues"] == []
    assert len(updated["editHistory"]) == 2

    # Stale version 1 -> 409 Conflict
    patch_conflict = review_app.lambda_handler(
        _api_event(
            "PATCH",
            "/expenses/exp-1",
            user_id="u1",
            expense_id="exp-1",
            body={"version": 1, "vendorName": "Stale Edit"},
        ),
        None,
    )
    assert patch_conflict["statusCode"] == 409


@mock_aws
def test_confirm_rejected_while_error_remains_and_writes_correction() -> None:
    receipts, expenses, corrections = _create_resources()
    _seed_expense(receipts, expenses, user_id="u1", expense_id="exp-err", with_error=True)

    # Cannot confirm while ERROR issue remains without force=true
    res_reject = review_app.lambda_handler(
        _api_event("POST", "/expenses/exp-err/confirm", user_id="u1", expense_id="exp-err", body={}),
        None,
    )
    assert res_reject["statusCode"] == 400
    assert json.loads(res_reject["body"])["error"]["code"] == "ERROR_ISSUES_REMAIN"

    # Fix total, vendorName, and category via PATCH, then confirm
    patch_res = review_app.lambda_handler(
        _api_event(
            "PATCH",
            "/expenses/exp-err",
            user_id="u1",
            expense_id="exp-err",
            body={
                "version": 1,
                "vendorName": "Clean Vendor Ltd",
                "total": "118.00",
                "category": "Office Supplies",
                "lineItems": [{"description": "Item", "quantity": "1", "unitPrice": "100.00", "price": "100.00"}],
            },
        ),
        None,
    )
    assert patch_res["statusCode"] == 200

    confirm_res = review_app.lambda_handler(
        _api_event("POST", "/expenses/exp-err/confirm", user_id="u1", expense_id="exp-err", body={"version": 2}),
        None,
    )
    assert confirm_res["statusCode"] == 200
    confirmed = json.loads(confirm_res["body"])["expense"]
    assert confirmed["status"] == "CONFIRMED"
    assert confirmed["confirmedAt"].endswith("Z")

    # Learned category rule written to CorrectionsTable keyed by (userId, vendorKey)
    corr_item = corrections.get_item(Key={"userId": "u1", "vendorKey": "clean vendor"}).get("Item")
    assert corr_item is not None
    assert corr_item["category"] == "Office Supplies"
    assert corr_item["count"] == 1


@mock_aws
def test_list_expenses_status_filter_and_pagination() -> None:
    receipts, expenses, _ = _create_resources()
    _seed_expense(receipts, expenses, user_id="u1", expense_id="exp-1", with_error=False)
    _seed_expense(receipts, expenses, user_id="u1", expense_id="exp-2", with_error=True)

    res = list_expenses_app.lambda_handler(
        _api_event("GET", "/expenses", user_id="u1", qs={"status": "NEEDS_REVIEW", "limit": "1"}),
        None,
    )
    assert res["statusCode"] == 200
    body = json.loads(res["body"])
    assert body["count"] == 1
    assert body["total"] == 2
    assert body["counts"]["NEEDS_REVIEW"] == 2
    assert body["nextToken"] is not None

    page2 = list_expenses_app.lambda_handler(
        _api_event("GET", "/expenses", user_id="u1", qs={"status": "NEEDS_REVIEW", "limit": "1", "nextToken": body["nextToken"]}),
        None,
    )
    assert page2["statusCode"] == 200
    assert json.loads(page2["body"])["count"] == 1
    assert json.loads(page2["body"])["nextToken"] is None


@mock_aws
def test_patch_tax_breakup_validation_edit_history_and_missing_filter() -> None:
    receipts, expenses, _ = _create_resources()
    _seed_expense(receipts, expenses, user_id="u1", expense_id="exp-gst", with_error=False)
    expenses.update_item(
        Key={"userId": "u1", "expenseId": "exp-gst"},
        UpdateExpression="SET lineItems = :li, taxableValueDerived = :td",
        ExpressionAttributeValues={
            ":li": [{"description": "Item", "quantity": Decimal("1"), "unitPrice": Decimal("100.00"), "price": Decimal("100.00")}],
            ":td": True,
        },
    )

    # Reject negative or >2 decimals
    bad_neg = review_app.lambda_handler(
        _api_event("PATCH", "/expenses/exp-gst", "u1", "exp-gst", body={"version": 1, "cgst": "-1.00"}),
        None,
    )
    assert bad_neg["statusCode"] == 400

    bad_scale = review_app.lambda_handler(
        _api_event("PATCH", "/expenses/exp-gst", "u1", "exp-gst", body={"version": 1, "cgst": "9.123"}),
        None,
    )
    assert bad_scale["statusCode"] == 400

    # Other user -> 404
    other_patch = review_app.lambda_handler(
        _api_event("PATCH", "/expenses/exp-gst", "intruder", "exp-gst", body={"version": 1, "cgst": "9.00"}),
        None,
    )
    assert other_patch["statusCode"] == 404

    # Mismatched CGST vs SGST triggers CGST_SGST_MISMATCH WARNING -> NEEDS_REVIEW
    patch_mismatch = review_app.lambda_handler(
        _api_event(
            "PATCH",
            "/expenses/exp-gst",
            "u1",
            "exp-gst",
            body={"version": 1, "taxableValue": "100.00", "cgst": "12.00", "sgst": "6.00"},
        ),
        None,
    )
    assert patch_mismatch["statusCode"] == 200
    exp_m = json.loads(patch_mismatch["body"])["expense"]
    assert exp_m["status"] == "NEEDS_REVIEW"
    assert exp_m["taxableValueDerived"] is False
    assert any(i["code"] == "CGST_SGST_MISMATCH" for i in exp_m["issues"])
    assert {e["field"] for e in exp_m["editHistory"]} >= {"taxableValue", "cgst", "sgst"}

    # Stale version 1 -> 409 conflict
    conflict = review_app.lambda_handler(
        _api_event("PATCH", "/expenses/exp-gst", "u1", "exp-gst", body={"version": 1, "cgst": "9.00"}),
        None,
    )
    assert conflict["statusCode"] == 409

    # Fix CGST=9.00, SGST=9.00 -> clears issue and returns VALIDATED
    patch_fixed = review_app.lambda_handler(
        _api_event(
            "PATCH",
            "/expenses/exp-gst",
            "u1",
            "exp-gst",
            body={"version": 2, "cgst": "9.00", "sgst": "9.00"},
        ),
        None,
    )
    assert patch_fixed["statusCode"] == 200
    exp_ok = json.loads(patch_fixed["body"])["expense"]
    assert exp_ok["status"] == "VALIDATED"
    assert not any(i["code"] == "CGST_SGST_MISMATCH" for i in exp_ok["issues"])

    # Seed another expense with tax=18 and no breakup, and verify GET /expenses?missingTaxBreakup=true
    _seed_expense(receipts, expenses, user_id="u1", expense_id="exp-nobrk", with_error=False)
    list_missing = list_expenses_app.lambda_handler(
        _api_event("GET", "/expenses", "u1", qs={"missingTaxBreakup": "true"}),
        None,
    )
    assert list_missing["statusCode"] == 200
    listed_ids = [e["expenseId"] for e in json.loads(list_missing["body"])["expenses"]]
    assert listed_ids == ["exp-nobrk"]
