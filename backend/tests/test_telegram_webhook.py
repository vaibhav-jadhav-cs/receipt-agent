"""Unit tests for the Telegram bot webhook Lambda."""

from __future__ import annotations

import importlib.util
import io
import itertools
import json
import logging
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"
LAYER_PYTHON_DIR = BACKEND_DIR / "layers" / "common" / "python"
HANDLER_PATH = BACKEND_DIR / "functions" / "telegram_webhook" / "app.py"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from utils import JsonFormatter  # noqa: E402


def _load_handler():
    spec = importlib.util.spec_from_file_location("telegram_webhook_app", str(HANDLER_PATH))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["telegram_webhook_app"] = mod
    spec.loader.exec_module(mod)
    return mod


tg_app = _load_handler()

TEST_BOT_TOKEN = "123456:FAKE_TELEGRAM_BOT_TOKEN_DO_NOT_LOG"
TEST_WEBHOOK_SECRET = "fake-webhook-secret-token-xyz"


class _FakeHttpResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _setup_env_and_ssm(monkeypatch: pytest.MonkeyPatch):
    tg_app.reset_secret_cache()
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN_PARAM", "/receipt-agent/dev/telegram-bot-token")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET_PARAM", "/receipt-agent/dev/telegram-webhook-secret")
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "ReceiptAgentBot")
    monkeypatch.setenv("TELEGRAM_LINKS_TABLE", "test-tg-links")
    monkeypatch.setenv("EXPENSES_TABLE", "test-expenses")
    monkeypatch.setenv("SUBSCRIPTIONS_TABLE", "test-subs")
    monkeypatch.setenv("WARRANTY_ITEMS_TABLE", "test-warranties")

    ssm = boto3.client("ssm", region_name="us-east-1")
    ssm.put_parameter(Name="/receipt-agent/dev/telegram-bot-token", Value=TEST_BOT_TOKEN, Type="SecureString")
    ssm.put_parameter(Name="/receipt-agent/dev/telegram-webhook-secret", Value=TEST_WEBHOOK_SECRET, Type="SecureString")
    return ssm


def _create_tables():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName="test-tg-links",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "chatId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "chatId", "KeyType": "HASH"}],
    )
    ddb.create_table(
        TableName="test-expenses",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "invoiceDate", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "expenseId", "KeyType": "RANGE"}],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByDate",
                "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "invoiceDate", "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    ddb.create_table(
        TableName="test-subs",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "subscriptionId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "subscriptionId", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName="test-warranties",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "warrantyId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "warrantyId", "KeyType": "RANGE"}],
    )
    return ddb


_UPDATE_SEQ = itertools.count(1)


def _webhook_event(text: str | None, *, secret: str | None = TEST_WEBHOOK_SECRET, header_name: str = "X-Telegram-Bot-Api-Secret-Token") -> dict[str, Any]:
    headers = {header_name: secret} if secret is not None else {}
    msg: dict[str, Any] = {"chat": {"id": 998877}}
    if text is not None:
        msg["text"] = text
    return {
        "requestContext": {"http": {"method": "POST"}},
        "headers": headers,
        "body": json.dumps({"update_id": next(_UPDATE_SEQ), "message": msg}),
    }


@mock_aws
def test_missing_or_wrong_secret_returns_403(monkeypatch: pytest.MonkeyPatch) -> None:
    ssm = _setup_env_and_ssm(monkeypatch)
    sent: list[dict[str, Any]] = []

    def fake_urlopen(req, timeout=8):
        sent.append(json.loads(req.data.decode("utf-8")))
        return _FakeHttpResponse()

    resp_missing = tg_app.lambda_handler(_webhook_event("/start", secret=None), None, ssm_client=ssm, urlopen_fn=fake_urlopen)
    assert resp_missing["statusCode"] == 403

    resp_wrong = tg_app.lambda_handler(_webhook_event("/start", secret="wrong-secret"), None, ssm_client=ssm, urlopen_fn=fake_urlopen)
    assert resp_wrong["statusCode"] == 403
    assert sent == []


@mock_aws
def test_start_and_help_return_200_and_call_send_message(monkeypatch: pytest.MonkeyPatch) -> None:
    ssm = _setup_env_and_ssm(monkeypatch)
    ddb = _create_tables()
    sent: list[dict[str, Any]] = []

    def fake_urlopen(req, timeout=8):
        assert TEST_BOT_TOKEN in req.full_url
        sent.append(json.loads(req.data.decode("utf-8")))
        return _FakeHttpResponse()

    resp_start = tg_app.lambda_handler(
        _webhook_event("/start", header_name="x-telegram-bot-api-secret-token"),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    assert resp_start["statusCode"] == 200
    assert len(sent) == 1
    assert sent[0]["chat_id"] == 998877
    assert "@ReceiptAgentBot" in sent[0]["text"]

    resp_help = tg_app.lambda_handler(
        _webhook_event("/help@ReceiptAgentBot"),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    assert resp_help["statusCode"] == 200
    assert len(sent) == 2
    assert "/summary" in sent[1]["text"]
    assert "/warranty" in sent[1]["text"]


@mock_aws
def test_unlinked_commands_and_unknown_return_200_without_crashing(monkeypatch: pytest.MonkeyPatch) -> None:
    ssm = _setup_env_and_ssm(monkeypatch)
    ddb = _create_tables()
    sent: list[dict[str, Any]] = []

    def fake_urlopen(req, timeout=8):
        sent.append(json.loads(req.data.decode("utf-8")))
        return _FakeHttpResponse()

    for cmd in ("/summary", "/subscriptions", "/warranties", "/unlink"):
        resp = tg_app.lambda_handler(_webhook_event(cmd), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen)
        assert resp["statusCode"] == 200

    assert len(sent) == 4
    assert "not linked" in sent[0]["text"].lower()
    assert "not linked" in sent[3]["text"].lower()

    # Unknown command & non-text update return 200 cleanly
    resp_unknown = tg_app.lambda_handler(_webhook_event("/doesnotexist"), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen)
    assert resp_unknown["statusCode"] == 200
    resp_nontext = tg_app.lambda_handler(_webhook_event(None), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen)
    assert resp_nontext["statusCode"] == 200
    assert len(sent) == 5
    assert "not linked" in sent[4]["text"].lower()


@mock_aws
def test_linked_summary_and_unlink(monkeypatch: pytest.MonkeyPatch) -> None:
    ssm = _setup_env_and_ssm(monkeypatch)
    ddb = _create_tables()
    ddb.Table("test-tg-links").put_item(Item={"chatId": "998877", "userId": "user-123"})
    today = tg_app.ist_today()
    ddb.Table("test-expenses").put_item(
        Item={
            "userId": "user-123",
            "expenseId": "exp-1",
            "invoiceDate": f"{today.year:04d}-{today.month:02d}-05",
            "currency": "INR",
            "total": Decimal("450.50"),
            "status": "CONFIRMED",
        }
    )

    sent: list[dict[str, Any]] = []

    def fake_urlopen(req, timeout=8):
        sent.append(json.loads(req.data.decode("utf-8")))
        return _FakeHttpResponse()

    resp_sum = tg_app.lambda_handler(_webhook_event("/summary"), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen)
    assert resp_sum["statusCode"] == 200
    assert "INR 450.50" in sent[0]["text"]

    resp_unlink = tg_app.lambda_handler(_webhook_event("/unlink"), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen)
    assert resp_unlink["statusCode"] == 200
    assert "sure you want to unlink" in sent[1]["text"].lower()
    cb_unlink = {
        "requestContext": {"http": {"method": "POST"}},
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_WEBHOOK_SECRET},
        "body": json.dumps({
            "update_id": next(_UPDATE_SEQ),
            "callback_query": {"id": "cb-unlink", "data": "u:yes", "message": {"chat": {"id": 998877}}},
        }),
    }
    resp_cb = tg_app.lambda_handler(cb_unlink, None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen)
    assert resp_cb["statusCode"] == 200
    assert "unlinked" in sent[2]["text"].lower()
    assert ddb.Table("test-tg-links").get_item(Key={"chatId": "998877"}).get("Item") is None


@mock_aws
def test_no_secrets_or_message_text_in_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    ssm = _setup_env_and_ssm(monkeypatch)
    ddb = _create_tables()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    old_handlers = list(tg_app.logger.handlers)
    tg_app.logger.handlers = [handler]
    try:
        secret_user_text = "/start SUPER_PRIVATE_USER_NOTE_98765"
        tg_app.lambda_handler(
            _webhook_event(secret_user_text),
            None,
            ssm_client=ssm,
            ddb_resource=ddb,
            urlopen_fn=lambda req, timeout=8: _FakeHttpResponse(),
        )
        log_output = stream.getvalue()
        assert TEST_BOT_TOKEN not in log_output
        assert TEST_WEBHOOK_SECRET not in log_output
        assert "SUPER_PRIVATE_USER_NOTE_98765" not in log_output
    finally:
        tg_app.logger.handlers = old_handlers


LINK_API_PATH = BACKEND_DIR / "functions" / "telegram_link_api" / "app.py"


def _load_link_api():
    spec = importlib.util.spec_from_file_location("telegram_link_api_app", str(LINK_API_PATH))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["telegram_link_api_app"] = mod
    spec.loader.exec_module(mod)
    return mod


tg_link_app = _load_link_api()


def _create_link_tables(ddb):
    ddb.create_table(
        TableName="test-tg-links",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "chatId", "AttributeType": "S"},
            {"AttributeName": "userId", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "chatId", "KeyType": "HASH"}],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByUserId",
                "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    ddb.create_table(
        TableName="test-tg-link-codes",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "code", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "code", "KeyType": "HASH"}],
    )


def _auth_event(user_id: str, method: str, path: str) -> dict[str, Any]:
    return {
        "requestContext": {
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"sub": user_id}}},
        },
        "rawPath": path,
    }


@mock_aws
def test_link_code_status_redeem_and_disconnect_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    ssm = _setup_env_and_ssm(monkeypatch)
    monkeypatch.setenv("TELEGRAM_LINK_CODES_TABLE", "test-tg-link-codes")
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    _create_link_tables(ddb)

    # 1. Initially not connected
    res_status_0 = tg_link_app.lambda_handler(
        _auth_event("user-abc", "GET", "/me/telegram"), None, ddb_resource=ddb
    )
    assert res_status_0["statusCode"] == 200
    body_0 = json.loads(res_status_0["body"])
    assert body_0["connected"] is False
    assert body_0["botUsername"] == "ReceiptAgentBot"

    # 2. Generate link code
    res_code = tg_link_app.lambda_handler(
        _auth_event("user-abc", "POST", "/me/telegram/link-code"), None, ddb_resource=ddb
    )
    assert res_code["statusCode"] == 200
    code_body = json.loads(res_code["body"])
    code = code_body["code"]
    assert 6 <= len(code) <= 8
    assert code_body["deepLink"] == f"https://t.me/ReceiptAgentBot?start={code}"

    sent: list[dict[str, Any]] = []

    def fake_urlopen(req, timeout=8):
        sent.append(json.loads(req.data.decode("utf-8")))
        return _FakeHttpResponse()

    # 3. /start <code> links chat to user-abc
    res_hook = tg_app.lambda_handler(
        _webhook_event(f"/start {code}"),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    assert res_hook["statusCode"] == 200
    assert "now linked" in sent[0]["text"].lower()

    # 4. GET /me/telegram now shows connected=True
    res_status_1 = tg_link_app.lambda_handler(
        _auth_event("user-abc", "GET", "/me/telegram"), None, ddb_resource=ddb
    )
    assert res_status_1["statusCode"] == 200
    assert json.loads(res_status_1["body"])["connected"] is True

    # 5. Reusing the same code or using an expired/invalid code is rejected
    tg_app.lambda_handler(
        _webhook_event(f"/start {code}"),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    assert "invalid or has expired" in sent[1]["text"].lower()

    ddb.Table("test-tg-link-codes").put_item(
        Item={"code": "EXPIRED1", "userId": "user-abc", "used": False, "ttl": 1000}
    )
    tg_app.lambda_handler(
        _webhook_event("/start EXPIRED1"),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    assert "invalid or has expired" in sent[2]["text"].lower()

    # 6. DELETE /me/telegram disconnects
    res_del = tg_link_app.lambda_handler(
        _auth_event("user-abc", "DELETE", "/me/telegram"), None, ddb_resource=ddb
    )
    assert res_del["statusCode"] == 200
    assert json.loads(res_del["body"])["connected"] is False

    res_status_2 = tg_link_app.lambda_handler(
        _auth_event("user-abc", "GET", "/me/telegram"), None, ddb_resource=ddb
    )
    assert json.loads(res_status_2["body"])["connected"] is False


class _FakeBytesResponse:
    status = 200

    def __init__(self, raw: bytes):
        self._raw = raw

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _create_receipts_storage(ddb, s3):
    ddb.create_table(
        TableName="test-receipts",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "receiptId", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "receiptId", "KeyType": "RANGE"}],
    )
    s3.create_bucket(Bucket="test-receipts-bucket")


@mock_aws
def test_telegram_photo_and_document_upload_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    ssm = _setup_env_and_ssm(monkeypatch)
    monkeypatch.setenv("RECEIPTS_BUCKET", "test-receipts-bucket")
    monkeypatch.setenv("RECEIPTS_TABLE", "test-receipts")

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    s3 = boto3.client("s3", region_name="us-east-1")
    _create_link_tables(ddb)
    _create_receipts_storage(ddb, s3)

    sent: list[dict[str, Any]] = []
    downloaded_file_ids: list[str] = []
    fake_jpg = b"\xff\xd8\xff\xe0FAKE_JPEG_BYTES"
    fake_pdf = b"%PDF-1.4\nFAKE_PDF_BYTES"

    def fake_urlopen(req, timeout=10):
        url = req.full_url
        if "/sendMessage" in url:
            sent.append(json.loads(req.data.decode("utf-8")))
            return _FakeHttpResponse()
        if "/getFile?" in url:
            fid = url.split("file_id=")[-1]
            downloaded_file_ids.append(fid)
            path = "photos/large.jpg" if fid == "photo-large" else "documents/bill.pdf"
            return _FakeBytesResponse(json.dumps({"ok": True, "result": {"file_path": path}}).encode("utf-8"))
        if "/file/bot" in url:
            return _FakeBytesResponse(fake_jpg if url.endswith("large.jpg") else fake_pdf)
        raise AssertionError(f"Unexpected URL: {url}")

    # 1. Unlinked user sending a photo -> told to link from Settings, nothing in S3
    photo_event = {
        "requestContext": {"http": {"method": "POST"}},
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_WEBHOOK_SECRET},
        "body": json.dumps(
            {
                "update_id": 10,
                "message": {
                    "chat": {"id": 998877},
                    "photo": [
                        {"file_id": "photo-small", "file_size": 1200},
                        {"file_id": "photo-large", "file_size": 45000},
                    ],
                },
            }
        ),
    }
    res_unlinked = tg_app.lambda_handler(
        photo_event, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=fake_urlopen
    )
    assert res_unlinked["statusCode"] == 200
    assert "not linked" in sent[0]["text"].lower()
    assert s3.list_objects_v2(Bucket="test-receipts-bucket").get("KeyCount", 0) == 0

    # 2. Link chat, then send photo (picks largest)
    ddb.Table("test-tg-links").put_item(Item={"chatId": "998877", "userId": "user-upload-1"})
    res_photo = tg_app.lambda_handler(
        photo_event, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=fake_urlopen
    )
    assert res_photo["statusCode"] == 200
    assert downloaded_file_ids == ["photo-large"]
    assert sent[1]["text"] == "Reading your bill..."

    objs = s3.list_objects_v2(Bucket="test-receipts-bucket", Prefix="uploads/user-upload-1/").get("Contents") or []
    assert len(objs) == 1
    key_jpg = objs[0]["Key"]
    assert key_jpg.endswith("/original.jpg")
    head_jpg = s3.head_object(Bucket="test-receipts-bucket", Key=key_jpg)
    assert head_jpg["ContentType"] == "image/jpeg"
    assert head_jpg["Metadata"]["userid"] == "user-upload-1"
    receipt_id_jpg = head_jpg["Metadata"]["receiptid"]
    rec_jpg = ddb.Table("test-receipts").get_item(Key={"userId": "user-upload-1", "receiptId": receipt_id_jpg}).get("Item")
    assert rec_jpg is not None
    assert rec_jpg["status"] == "UPLOADING"
    assert rec_jpg["s3Key"] == key_jpg

    # 3. Linked user sends PDF document
    doc_event = {
        "requestContext": {"http": {"method": "POST"}},
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_WEBHOOK_SECRET},
        "body": json.dumps(
            {
                "update_id": 11,
                "message": {
                    "chat": {"id": 998877},
                    "document": {
                        "file_id": "doc-pdf-1",
                        "file_name": "invoice.pdf",
                        "mime_type": "application/pdf",
                        "file_size": len(fake_pdf),
                    },
                },
            }
        ),
    }
    res_doc = tg_app.lambda_handler(
        doc_event, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=fake_urlopen
    )
    assert res_doc["statusCode"] == 200
    assert sent[2]["text"] == "Reading your bill..."
    objs2 = s3.list_objects_v2(Bucket="test-receipts-bucket", Prefix="uploads/user-upload-1/").get("Contents") or []
    assert any(o["Key"].endswith("/original.pdf") for o in objs2)

    # 4. Unsupported document type returns 200 with clean message and no S3 upload
    bad_doc_event = {
        "requestContext": {"http": {"method": "POST"}},
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_WEBHOOK_SECRET},
        "body": json.dumps(
            {
                "update_id": 12,
                "message": {
                    "chat": {"id": 998877},
                    "document": {
                        "file_id": "doc-zip-1",
                        "file_name": "archive.zip",
                        "mime_type": "application/zip",
                        "file_size": 100,
                    },
                },
            }
        ),
    }
    res_bad = tg_app.lambda_handler(
        bad_doc_event, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=fake_urlopen
    )
    assert res_bad["statusCode"] == 200
    assert "unsupported file type" in sent[3]["text"].lower()
