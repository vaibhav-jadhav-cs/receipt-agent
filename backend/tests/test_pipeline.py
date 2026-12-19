"""Pipeline tests: save_expense idempotency, get_receipt isolation, and ASL validation."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
SAVE_EXPENSE_PATH = ROOT_DIR / "backend" / "functions" / "save_expense" / "app.py"
GET_RECEIPT_DIR = ROOT_DIR / "backend" / "functions" / "get_receipt"
ASL_PATH = ROOT_DIR / "backend" / "statemachine" / "process_receipt.asl.json"
TEMPLATE_PATH = ROOT_DIR / "template.yaml"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

_save_spec = importlib.util.spec_from_file_location("save_expense_app", SAVE_EXPENSE_PATH)
assert _save_spec and _save_spec.loader
save_expense_app = importlib.util.module_from_spec(_save_spec)
_save_spec.loader.exec_module(save_expense_app)

TEST_RECEIPTS_TABLE = "test-receipts"
TEST_EXPENSES_TABLE = "test-expenses"
TEST_BUCKET = "test-receipts-bucket"


@pytest.fixture(autouse=True)
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("RECEIPTS_TABLE", TEST_RECEIPTS_TABLE)
    monkeypatch.setenv("EXPENSES_TABLE", TEST_EXPENSES_TABLE)
    monkeypatch.setenv("RECEIPTS_BUCKET", TEST_BUCKET)


def _create_tables() -> tuple[Any, Any]:
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    receipts = dynamodb.create_table(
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
    expenses = dynamodb.create_table(
        TableName=TEST_EXPENSES_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "dupHash", "AttributeType": "S"},
            {"AttributeName": "invoiceDate", "AttributeType": "S"},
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
            },
            {
                "IndexName": "ByDate",
                "KeySchema": [
                    {"AttributeName": "userId", "KeyType": "HASH"},
                    {"AttributeName": "invoiceDate", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
    )
    receipts.wait_until_exists()
    expenses.wait_until_exists()
    return receipts, expenses


@mock_aws
def test_save_expense_is_idempotent_and_stores_decimals() -> None:
    """Calling save_expense twice for the same receiptId creates once and does not overwrite."""
    _, expenses_table = _create_tables()

    event = {
        "userId": "user-123",
        "receiptId": "rec-abc",
        "key": "uploads/user-123/rec-abc/original.jpg",
        "contentType": "image/jpeg",
        "extraction": {
            "vendorName": "Sunrise Store",
            "vendorAddress": "Bengaluru",
            "invoiceNumber": "INV-1",
            "invoiceDate": "2026-12-18",
            "currency": "INR",
            "subtotal": "100.00",
            "tax": "18.00",
            "total": "118.00",
            "gstin": "29ABCDE1234F1Z5",
            "lineItems": [
                {
                    "description": "Notebook",
                    "quantity": "2",
                    "unitPrice": "50.00",
                    "price": "100.00",
                }
            ],
            "fieldConfidence": {"vendorName": 98, "invoiceDate": 95, "total": 99},
            "overallConfidence": 95,
            "source": "textract",
        },
    }

    first = save_expense_app.lambda_handler(event, None)
    assert first == {"expenseId": "rec-abc", "created": True, "status": "VALIDATED"}

    # Simulate a retry with altered payload — must not overwrite the saved record.
    retry_event = {
        **event,
        "extraction": {**event["extraction"], "vendorName": "OVERWRITTEN", "total": "999.00"},
    }
    second = save_expense_app.lambda_handler(retry_event, None)
    assert second == {"expenseId": "rec-abc", "created": False, "status": "VALIDATED"}

    stored = expenses_table.get_item(Key={"userId": "user-123", "expenseId": "rec-abc"})["Item"]
    assert stored["vendorName"] == "Sunrise Store"
    assert stored["total"] == Decimal("118.00")
    assert stored["status"] == "VALIDATED"
    assert stored["category"] is None
    assert stored["needsReview"] is False
    assert stored["version"] == 1


def test_textract_normaliser_extracts_bounding_box_geometry() -> None:
    """Normaliser preserves bounding boxes for vendorName, invoiceDate, and total."""
    from parsing import normalize_textract_expense

    sample = {
        "ExpenseDocuments": [
            {
                "SummaryFields": [
                    {
                        "PageNumber": 1,
                        "Type": {"Text": "VENDOR_NAME"},
                        "ValueDetection": {
                            "Text": "Cafe Mocha",
                            "Confidence": 95.0,
                            "Geometry": {"BoundingBox": {"Left": 0.12, "Top": 0.05, "Width": 0.4, "Height": 0.03}},
                        },
                    },
                    {
                        "PageNumber": 1,
                        "Type": {"Text": "INVOICE_RECEIPT_DATE"},
                        "ValueDetection": {
                            "Text": "18/12/2026",
                            "Confidence": 92.0,
                            "Geometry": {"BoundingBox": {"Left": 0.6, "Top": 0.12, "Width": 0.2, "Height": 0.02}},
                        },
                    },
                    {
                        "PageNumber": 1,
                        "Type": {"Text": "TOTAL"},
                        "ValueDetection": {
                            "Text": "250.00",
                            "Confidence": 97.0,
                            "Geometry": {"BoundingBox": {"Left": 0.7, "Top": 0.85, "Width": 0.15, "Height": 0.03}},
                        },
                    },
                ],
                "LineItemGroups": [],
            }
        ]
    }
    res = normalize_textract_expense(sample)
    assert res["fieldGeometry"]["vendorName"] == {"page": 1, "left": 0.12, "top": 0.05, "width": 0.4, "height": 0.03}
    assert res["fieldGeometry"]["invoiceDate"] == {"page": 1, "left": 0.6, "top": 0.12, "width": 0.2, "height": 0.02}
    assert res["fieldGeometry"]["total"] == {"page": 1, "left": 0.7, "top": 0.85, "width": 0.15, "height": 0.03}


@mock_aws
def test_get_receipt_returns_404_for_another_users_receipt() -> None:
    """GET /receipts/{receiptId} returns 404 when the receipt belongs to a different user."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("get_receipt_app", GET_RECEIPT_DIR / "app.py")
    assert spec and spec.loader
    get_receipt_app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(get_receipt_app)

    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=TEST_BUCKET)
    receipts_table, _ = _create_tables()

    receipts_table.put_item(
        Item={
            "userId": "owner-user",
            "receiptId": "rec-secret",
            "status": "EXTRACTED",
            "createdAt": "2026-12-18T10:00:00Z",
            "contentType": "image/jpeg",
            "s3Key": "uploads/owner-user/rec-secret/original.jpg",
        }
    )

    response = get_receipt_app.lambda_handler(
        {
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "other-user"}}}},
            "pathParameters": {"receiptId": "rec-secret"},
        },
        None,
    )
    assert response["statusCode"] == 404


def test_asl_definition_and_template_substitutions_are_valid() -> None:
    """Verify ASL JSON structure, state transitions, and template DefinitionSubstitutions."""
    asl = json.loads(ASL_PATH.read_text(encoding="utf-8"))
    states = asl["States"]

    assert asl["StartAt"] in states

    for state_name, state in states.items():
        if "Next" in state:
            assert state["Next"] in states, f"{state_name}.Next targets missing state"
        if "Default" in state:
            assert state["Default"] in states, f"{state_name}.Default targets missing state"
        for choice in state.get("Choices", []):
            assert choice["Next"] in states, f"{state_name} choice targets missing state"
        for catch in state.get("Catch", []):
            assert catch["Next"] in states, f"{state_name} catch targets missing state"

    assert any(s.get("Type") == "Succeed" for s in states.values())
    assert any(s.get("Type") == "Fail" for s in states.values())

    # Validate every ${Placeholder} in ASL exists in template.yaml DefinitionSubstitutions.
    asl_text = ASL_PATH.read_text(encoding="utf-8")
    placeholders = set(re.findall(r"\$\{([A-Za-z0-9_]+)\}", asl_text))

    # Ignore CloudFormation intrinsic tags while loading YAML.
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

    template = yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnLoader)
    sfn_props = template["Resources"]["ProcessReceiptStateMachine"]["Properties"]
    substitutions = sfn_props["DefinitionSubstitutions"]

    assert placeholders.issubset(set(substitutions.keys()))
    for key in placeholders:
        if key.endswith("FunctionArn"):
            # DefinitionSubstitutions value is "<LogicalId>.Arn"
            logical_id = substitutions[key].split(".")[0]
            assert logical_id in template["Resources"]


def test_query_dup_hash_matches_falls_back_when_gsi_backfilling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test: backfilling ByDupHash GSI falls back to primary table query instead of failing."""
    from botocore.exceptions import ClientError
    import db

    class _FakeTable:
        def query(self, **kwargs: Any) -> dict[str, Any]:
            if kwargs.get("IndexName") == "ByDupHash":
                raise ClientError(
                    {
                        "Error": {
                            "Code": "ValidationException",
                            "Message": "Cannot read from backfilling global secondary index: ByDupHash",
                        }
                    },
                    "Query",
                )
            return {"Items": [{"expenseId": "exp-existing"}]}

    class _FakeDdb:
        def Table(self, _name: str) -> _FakeTable:
            return _FakeTable()

    monkeypatch.setattr(db, "get_dynamodb_resource", lambda: _FakeDdb())
    matches = db.query_dup_hash_matches(TEST_EXPENSES_TABLE, "u1", "abc123")
    assert matches == ["exp-existing"]


@mock_aws
def test_no_floats_written_to_dynamodb_and_bedrock_failure_routes_to_needs_review() -> None:
    """
    Regression test: Vision fallback failure routes to NEEDS_REVIEW (not FAILED) with
    LLM_FALLBACK_FAILED, and zero Python floats are ever passed to DynamoDB.
    """
    _create_tables()
    merge_spec = importlib.util.spec_from_file_location(
        "merge_results_app",
        ROOT_DIR / "backend" / "functions" / "merge_results" / "app.py",
    )
    val_spec = importlib.util.spec_from_file_location(
        "validate_app",
        ROOT_DIR / "backend" / "functions" / "validate" / "app.py",
    )
    assert merge_spec and merge_spec.loader and val_spec and val_spec.loader
    merge_app = importlib.util.module_from_spec(merge_spec)
    val_app = importlib.util.module_from_spec(val_spec)
    merge_spec.loader.exec_module(merge_app)
    val_spec.loader.exec_module(val_app)

    textract_out = {
        "vendorName": "FRESHMART HYPERMARKET",
        "invoiceDate": "2026-03-12",
        "currency": "INR",
        "subtotal": "1571.00",
        "tax": "39.28",
        "total": "1649.55",
        "lineItems": [{"description": "Rice", "quantity": "1", "unitPrice": "650.00", "price": "650.00"}],
        "fieldConfidence": {"vendorName": 99.97, "invoiceDate": 72.0, "total": 100.0},
        "fieldGeometry": {"vendorName": {"page": 1, "left": 0.27, "top": 0.12, "width": 0.44, "height": 0.02}},
        "overallConfidence": 72.0,
        "source": "textract",
    }

    merged = merge_app.lambda_handler(
        {
            "userId": "u1",
            "receiptId": "7c0fa36b-test",
            "textract": textract_out,
            "bedrock": None,
            "bedrockIssues": [
                {
                    "code": "LLM_FALLBACK_FAILED",
                    "severity": "WARNING",
                    "field": None,
                    "message": "Bedrock throttled",
                }
            ],
        },
        None,
    )

    validated = val_app.lambda_handler(
        {
            "userId": "u1",
            "receiptId": "7c0fa36b-test",
            "mergeResult": merged,
        },
        None,
    )
    assert validated["needsReview"] is True
    assert any(i["code"] == "LLM_FALLBACK_FAILED" for i in validated["issues"])

    saved = save_expense_app.lambda_handler(
        {
            "userId": "u1",
            "receiptId": "7c0fa36b-test",
            "key": "uploads/u1/7c0fa36b-test/original.png",
            "contentType": "image/png",
            "extraction": validated["extraction"],
            "issues": validated["issues"],
            "needsReview": validated["needsReview"],
            "dupHash": validated["dupHash"],
        },
        None,
    )
    assert saved["status"] == "NEEDS_REVIEW"

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    stored = ddb.Table(TEST_EXPENSES_TABLE).get_item(
        Key={"userId": "u1", "expenseId": "7c0fa36b-test"}
    )["Item"]

    def _assert_no_floats(val: Any) -> None:
        assert not isinstance(val, float), f"Found unexpected float in DynamoDB item: {val}"
        if isinstance(val, dict):
            for v in val.values():
                _assert_no_floats(v)
        elif isinstance(val, list):
            for v in val:
                _assert_no_floats(v)

    _assert_no_floats(stored)


@mock_aws
def test_save_expense_omits_missing_invoice_date_for_by_date_gsi() -> None:
    """Bills missing invoiceDate must omit the ByDate GSI key instead of writing DynamoDB NULL."""
    _, expenses_table = _create_tables()
    res = save_expense_app.lambda_handler(
        {
            "userId": "u1",
            "receiptId": "no-date-1",
            "key": "uploads/u1/no-date-1/original.jpg",
            "contentType": "image/jpeg",
            "extraction": {
                "vendorName": "Local Tea Stall",
                "invoiceDate": None,
                "currency": "INR",
                "total": "45.00",
                "overallConfidence": 50,
            },
            "needsReview": True,
        },
        None,
    )
    assert res["created"] is True
    item = expenses_table.get_item(Key={"userId": "u1", "expenseId": "no-date-1"})["Item"]
    assert "invoiceDate" not in item

