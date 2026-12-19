"""Unit tests for Categories, Rules, Recategorize, and PATCH category learning APIs."""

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

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))


def _load(name: str, rel: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT_DIR / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


categories_app = _load("categories_api_app", "backend/functions/categories_api/app.py")
review_app = _load("review_api_app_step4", "backend/functions/review_api/app.py")
list_expenses_app = _load("list_expenses_app_step4", "backend/functions/list_expenses/app.py")

TEST_BUCKET = "test-receipts-bucket"
TEST_RECEIPTS = "test-receipts"
TEST_EXPENSES = "test-expenses"
TEST_CATEGORIES = "test-categories"
TEST_CORRECTIONS = "test-corrections"


@pytest.fixture(autouse=True)
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("RECEIPTS_BUCKET", TEST_BUCKET)
    monkeypatch.setenv("RECEIPTS_TABLE", TEST_RECEIPTS)
    monkeypatch.setenv("EXPENSES_TABLE", TEST_EXPENSES)
    monkeypatch.setenv("CATEGORIES_TABLE", TEST_CATEGORIES)
    monkeypatch.setenv("CORRECTIONS_TABLE", TEST_CORRECTIONS)


def _create_tables() -> tuple[Any, Any, Any, Any]:
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=TEST_BUCKET)
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    receipts = ddb.create_table(
        TableName=TEST_RECEIPTS,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "receiptId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "receiptId", "KeyType": "RANGE"}],
    )
    expenses = ddb.create_table(
        TableName=TEST_EXPENSES,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "dupHash", "AttributeType": "S"},
            {"AttributeName": "vendorKey", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "expenseId", "KeyType": "RANGE"}],
        GlobalSecondaryIndexes=[
            {"IndexName": "ByDupHash", "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "dupHash", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "KEYS_ONLY"}},
            {"IndexName": "ByVendorKey", "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "vendorKey", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "ALL"}},
        ],
    )
    categories = ddb.create_table(
        TableName=TEST_CATEGORIES,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "categoryName", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "categoryName", "KeyType": "RANGE"}],
    )
    corrections = ddb.create_table(
        TableName=TEST_CORRECTIONS,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "vendorKey", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "vendorKey", "KeyType": "RANGE"}],
    )
    for t in (receipts, expenses, categories, corrections):
        t.wait_until_exists()
    return receipts, expenses, categories, corrections


def _ev(method: str, path: str, user_id: str, *, path_params: dict | None = None, body: dict | None = None, qs: dict | None = None) -> dict[str, Any]:
    event: dict[str, Any] = {
        "rawPath": path,
        "requestContext": {"requestId": "req-1", "http": {"method": method}, "authorizer": {"jwt": {"claims": {"sub": user_id}}}},
        "pathParameters": path_params or {},
        "queryStringParameters": qs or {},
        "isBase64Encoded": False,
    }
    if body is not None:
        event["body"] = json.dumps(body)
    return event


@mock_aws
def test_categories_lazy_seed_create_delete_and_reassign() -> None:
    _, expenses, _, _ = _create_tables()

    # Lazy seed on GET /categories
    res_get = categories_app.lambda_handler(_ev("GET", "/categories", "u1"), None)
    assert res_get["statusCode"] == 200
    cats = json.loads(res_get["body"])["categories"]
    assert len(cats) == 15
    assert any(c["categoryName"] == "Groceries" and c["isDefault"] is True for c in cats)

    # Cannot delete default category
    res_del_def = categories_app.lambda_handler(
        _ev("DELETE", "/categories/Groceries", "u1", path_params={"name": "Groceries"}),
        None,
    )
    assert res_del_def["statusCode"] == 400

    # Create custom category & assign to an expense
    res_post = categories_app.lambda_handler(
        _ev("POST", "/categories", "u1", body={"name": "Pet Care"}),
        None,
    )
    assert res_post["statusCode"] == 201

    expenses.put_item(
        Item={
            "userId": "u1",
            "expenseId": "exp-pet-1",
            "vendorName": "Paws Vet",
            "vendorKey": "paws vet",
            "category": "Pet Care",
            "status": "VALIDATED",
            "createdAt": "2026-12-18T10:00:00Z",
            "total": Decimal("500.00"),
            "version": 1,
        }
    )

    # Delete without reassignTo fails (400 CATEGORY_IN_USE)
    res_del_in_use = categories_app.lambda_handler(
        _ev("DELETE", "/categories/Pet%20Care", "u1", path_params={"name": "Pet%20Care"}),
        None,
    )
    assert res_del_in_use["statusCode"] == 400

    # Delete with reassignTo=Healthcare succeeds and reassigns expense
    res_del_ok = categories_app.lambda_handler(
        _ev("DELETE", "/categories/Pet%20Care", "u1", path_params={"name": "Pet%20Care"}, qs={"reassignTo": "Healthcare"}),
        None,
    )
    assert res_del_ok["statusCode"] == 200
    assert json.loads(res_del_ok["body"])["reassignedCount"] == 1
    assert expenses.get_item(Key={"userId": "u1", "expenseId": "exp-pet-1"})["Item"]["category"] == "Healthcare"


@mock_aws
def test_patch_category_writes_rule_and_recategorize_protects_user_set() -> None:
    _, expenses, _, corrections = _create_tables()

    for idx, (cat, src) in enumerate([("Shopping", "AGENT"), ("Shopping", "RULE"), ("Entertainment", "USER")], start=1):
        expenses.put_item(
            Item={
                "userId": "u1",
                "expenseId": f"exp-{idx}",
                "receiptId": f"exp-{idx}",
                "vendorName": "BigBasket Pvt Ltd",
                "vendorKey": "bigbasket",
                "invoiceDate": "2026-12-10",
                "total": Decimal("450.00"),
                "category": cat,
                "categorySource": src,
                "status": "VALIDATED",
                "createdAt": f"2026-12-1{idx}T10:00:00Z",
                "issues": [],
                "needsReview": False,
                "version": 1,
                "editHistory": [],
            }
        )

    # PATCH exp-1 to Groceries -> sets categorySource=USER, writes rule count=1
    p1 = review_app.lambda_handler(
        _ev("PATCH", "/expenses/exp-1", "u1", path_params={"expenseId": "exp-1"}, body={"version": 1, "category": "Groceries"}),
        None,
    )
    assert p1["statusCode"] == 200
    assert json.loads(p1["body"])["expense"]["categorySource"] == "USER"
    rule = corrections.get_item(Key={"userId": "u1", "vendorKey": "bigbasket"})["Item"]
    assert rule["category"] == "Groceries"
    assert rule["count"] == 1

    # Second PATCH on exp-2 increments rule count to 2
    p2 = review_app.lambda_handler(
        _ev("PATCH", "/expenses/exp-2", "u1", path_params={"expenseId": "exp-2"}, body={"version": 1, "category": "Groceries"}),
        None,
    )
    assert p2["statusCode"] == 200
    assert corrections.get_item(Key={"userId": "u1", "vendorKey": "bigbasket"})["Item"]["count"] == 2

    # Reset exp-2 to AGENT/Shopping to test recategorize dryRun vs apply while exp-3 stays USER/Entertainment
    expenses.update_item(
        Key={"userId": "u1", "expenseId": "exp-2"},
        UpdateExpression="SET category = :c, categorySource = :s",
        ExpressionAttributeValues={":c": "Shopping", ":s": "AGENT"},
    )

    dry = review_app.lambda_handler(
        _ev("POST", "/expenses/recategorize", "u1", body={"vendorKey": "bigbasket", "category": "Groceries", "dryRun": True}),
        None,
    )
    assert dry["statusCode"] == 200
    dry_body = json.loads(dry["body"])
    assert dry_body["count"] == 1
    assert dry_body["examples"][0]["expenseId"] == "exp-2"

    apply_res = review_app.lambda_handler(
        _ev("POST", "/expenses/recategorize", "u1", body={"vendorKey": "bigbasket", "category": "Groceries", "dryRun": False}),
        None,
    )
    assert apply_res["statusCode"] == 200
    assert json.loads(apply_res["body"])["updatedCount"] == 1

    # exp-2 updated, exp-3 (USER-set) untouched
    assert expenses.get_item(Key={"userId": "u1", "expenseId": "exp-2"})["Item"]["category"] == "Groceries"
    assert expenses.get_item(Key={"userId": "u1", "expenseId": "exp-3"})["Item"]["category"] == "Entertainment"
    assert expenses.get_item(Key={"userId": "u1", "expenseId": "exp-3"})["Item"]["categorySource"] == "USER"

    # GET /rules & other-user DELETE /rules -> 404
    rules_res = categories_app.lambda_handler(_ev("GET", "/rules", "u1"), None)
    assert rules_res["statusCode"] == 200
    assert len(json.loads(rules_res["body"])["rules"]) == 1

    del_other = categories_app.lambda_handler(
        _ev("DELETE", "/rules/bigbasket", "other-user", path_params={"vendorKey": "bigbasket"}),
        None,
    )
    assert del_other["statusCode"] == 404

    # List expenses filters: Uncategorised & categorySource=USER
    filt = list_expenses_app.lambda_handler(
        _ev("GET", "/expenses", "u1", qs={"categorySource": "USER"}),
        None,
    )
    assert filt["statusCode"] == 200
    assert json.loads(filt["body"])["total"] == 3
