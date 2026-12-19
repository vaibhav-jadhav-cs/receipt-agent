"""Unit tests for the presign_upload Lambda handler using moto."""

from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import boto3
import pytest
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
PRESIGN_PATH = ROOT_DIR / "backend" / "functions" / "presign_upload" / "app.py"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

_spec = importlib.util.spec_from_file_location("presign_upload_app", PRESIGN_PATH)
assert _spec and _spec.loader
presign_app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(presign_app)

TEST_BUCKET = "test-receipts-bucket"
TEST_TABLE = "test-receipts-table"
TEST_USER_ID = "user-sub-12345"


@pytest.fixture(autouse=True)
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure test AWS environment variables."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("RECEIPTS_BUCKET", TEST_BUCKET)
    monkeypatch.setenv("RECEIPTS_TABLE", TEST_TABLE)


def _create_aws_resources() -> Any:
    """Create mocked S3 bucket and DynamoDB Receipts table."""
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=TEST_BUCKET)

    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table = dynamodb.create_table(
        TableName=TEST_TABLE,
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
    table.wait_until_exists()
    return table


def _make_event(
    body: dict[str, Any] | str | None,
    user_id: str | None = TEST_USER_ID,
) -> dict[str, Any]:
    """Build a minimal API Gateway HTTP API v2 event with Cognito JWT claims."""
    event: dict[str, Any] = {
        "requestContext": {
            "requestId": "req-test-001",
        },
        "body": json.dumps(body) if isinstance(body, dict) else body,
        "isBase64Encoded": False,
    }
    if user_id is not None:
        event["requestContext"]["authorizer"] = {
            "jwt": {
                "claims": {
                    "sub": user_id,
                }
            }
        }
    return event


@pytest.mark.parametrize(
    ("content_type", "expected_ext"),
    [
        ("image/jpeg", "jpg"),
        ("image/png", "png"),
        ("application/pdf", "pdf"),
    ],
)
@mock_aws
def test_presign_upload_valid_request(content_type: str, expected_ext: str) -> None:
    """Valid upload request creates an UPLOADING record for JWT sub and returns presigned URL."""
    table = _create_aws_resources()
    event = _make_event(
        {
            "userId": "spoofed-user-must-be-ignored",
            "contentType": content_type,
            "fileSize": 250_000,
            "fileName": "coffee-receipt.jpg",
        }
    )

    response = presign_app.lambda_handler(event, None)
    assert response["statusCode"] == 200

    payload = json.loads(response["body"])
    receipt_id = payload["receiptId"]
    # Ensure generated receiptId is a valid UUID.
    uuid.UUID(receipt_id)

    expected_key = f"uploads/{TEST_USER_ID}/{receipt_id}/original.{expected_ext}"
    assert payload["s3Key"] == expected_key
    assert payload["status"] == "UPLOADING"
    assert payload["expiresIn"] == 300

    parsed_url = urlparse(payload["uploadUrl"])
    assert parsed_url.scheme == "https"
    assert expected_key in parsed_url.path

    db_resp = table.get_item(Key={"userId": TEST_USER_ID, "receiptId": receipt_id})
    item = db_resp.get("Item")
    assert item is not None
    assert item["status"] == "UPLOADING"
    assert item["contentType"] == content_type
    assert item["s3Key"] == expected_key
    assert item["fileSize"] == 250_000
    assert item["createdAt"].endswith("Z")

    # Spoofed userId from body must never be used.
    spoofed_resp = table.get_item(
        Key={"userId": "spoofed-user-must-be-ignored", "receiptId": receipt_id}
    )
    assert "Item" not in spoofed_resp


@mock_aws
def test_presign_upload_rejects_bad_content_type() -> None:
    """Unsupported MIME types return 400 and do not write to DynamoDB."""
    table = _create_aws_resources()
    event = _make_event({"contentType": "text/plain", "fileSize": 1024})

    response = presign_app.lambda_handler(event, None)
    assert response["statusCode"] == 400

    body = json.loads(response["body"])
    assert body["error"]["code"] == "INVALID_CONTENT_TYPE"
    assert table.scan()["Count"] == 0


@pytest.mark.parametrize("file_size", [10 * 1024 * 1024 + 1, 0, -5])
@mock_aws
def test_presign_upload_rejects_invalid_or_oversize_file(file_size: int) -> None:
    """Files over 10 MB or <= 0 bytes return 400 and do not write to DynamoDB."""
    table = _create_aws_resources()
    event = _make_event({"contentType": "image/jpeg", "fileSize": file_size})

    response = presign_app.lambda_handler(event, None)
    assert response["statusCode"] == 400

    body = json.loads(response["body"])
    expected_code = "FILE_TOO_LARGE" if file_size > 10 * 1024 * 1024 else "INVALID_FILE_SIZE"
    assert body["error"]["code"] == expected_code
    assert table.scan()["Count"] == 0


@mock_aws
def test_presign_upload_rejects_missing_auth_claim() -> None:
    """Requests without JWT sub claim return 401 and do not write to DynamoDB."""
    table = _create_aws_resources()
    event = _make_event({"contentType": "image/jpeg", "fileSize": 1024}, user_id=None)

    response = presign_app.lambda_handler(event, None)
    assert response["statusCode"] == 401

    body = json.loads(response["body"])
    assert body["error"]["code"] == "UNAUTHORIZED"
    assert table.scan()["Count"] == 0


@mock_aws
def test_presign_upload_rejects_invalid_json() -> None:
    """Malformed JSON body returns 400 INVALID_JSON."""
    table = _create_aws_resources()
    event = _make_event("{not-valid-json")

    response = presign_app.lambda_handler(event, None)
    assert response["statusCode"] == 400

    body = json.loads(response["body"])
    assert body["error"]["code"] == "INVALID_JSON"
    assert table.scan()["Count"] == 0
