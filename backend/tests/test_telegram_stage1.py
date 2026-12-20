"""Stage 1 tests for Telegram single-bill card flow, notifier, idempotency, and callbacks."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"
LAYER_PYTHON_DIR = BACKEND_DIR / "layers" / "common" / "python"
WEBHOOK_PATH = BACKEND_DIR / "functions" / "telegram_webhook" / "app.py"
NOTIFY_PATH = BACKEND_DIR / "functions" / "telegram_notify" / "app.py"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from analytics import ist_today  # noqa: E402
from telegram_cards import escape_telegram_html, format_bill_card, format_line_items_details, validate_receipt_file_bytes  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


tg_webhook = _load("tg_webhook_s1", WEBHOOK_PATH)
tg_notify = _load("tg_notify_s1", NOTIFY_PATH)

TEST_TOKEN = "123456:TEST_TOKEN"
TEST_SECRET = "test-secret-xyz"


class _FakeResp:
    status = 200

    def __init__(self, body: bytes = b'{"ok":true,"result":{"message_id":777}}') -> None:
        self._buf = io.BytesIO(body)

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _setup_aws(monkeypatch: pytest.MonkeyPatch):
    tg_webhook.reset_secret_cache()
    tg_notify.reset_secret_cache()
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN_PARAM", "/receipt-agent/dev/telegram-bot-token")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET_PARAM", "/receipt-agent/dev/telegram-webhook-secret")
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "ReceiptAgentBot")
    monkeypatch.setenv("TELEGRAM_LINKS_TABLE", "tg-links")
    monkeypatch.setenv("TELEGRAM_LINK_CODES_TABLE", "tg-codes")
    monkeypatch.setenv("RECEIPTS_BUCKET", "tg-bucket")
    monkeypatch.setenv("RECEIPTS_TABLE", "tg-receipts")
    monkeypatch.setenv("EXPENSES_TABLE", "tg-expenses")
    monkeypatch.setenv("BUDGETS_TABLE", "tg-budgets")
    monkeypatch.setenv("WARRANTY_ITEMS_TABLE", "tg-warranties")
    monkeypatch.setenv("BATCHES_TABLE", "tg-batches")
    monkeypatch.setenv("BATCH_ITEMS_TABLE", "tg-batch-items")
    monkeypatch.setenv("AUTOPILOT_AUDIT_TABLE", "tg-audit")

    ssm = boto3.client("ssm", region_name="us-east-1")
    ssm.put_parameter(Name="/receipt-agent/dev/telegram-bot-token", Value=TEST_TOKEN, Type="SecureString")
    ssm.put_parameter(Name="/receipt-agent/dev/telegram-webhook-secret", Value=TEST_SECRET, Type="SecureString")

    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="tg-bucket")

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName="tg-links",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "chatId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "chatId", "KeyType": "HASH"}],
    )
    ddb.create_table(
        TableName="tg-codes",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "code", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "code", "KeyType": "HASH"}],
    )
    ddb.create_table(
        TableName="tg-receipts",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "receiptId", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "receiptId", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName="tg-expenses",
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
                "KeySchema": [
                    {"AttributeName": "userId", "KeyType": "HASH"},
                    {"AttributeName": "invoiceDate", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    ddb.create_table(
        TableName="tg-budgets",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "category", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "category", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName="tg-warranties",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "warrantyId", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "warrantyId", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName="tg-batches",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "batchId", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "batchId", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName="tg-batch-items",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "itemSk", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "itemSk", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName="tg-audit",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "auditId", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "auditId", "KeyType": "RANGE"}],
    )
    return ssm, ddb, s3


def test_bill_card_variants_and_html_injection():
    # 1. Clean auto-approved bill + HTML injection in vendor name
    clean = {
        "expenseId": "exp-clean-1",
        "vendorName": "<script>alert(1)</script> Krishna & Co\x00",
        "invoiceNumber": "KTC/2026/0942",
        "invoiceDate": "2026-12-19",
        "total": Decimal("15312.00"),
        "subtotal": Decimal("14170.00"),
        "roundOff": Decimal("0.52"),
        "taxTotal": Decimal("1141.48"),
        "gstSlabs": [
            {"rate": "5", "cgst": "86.00", "sgst": "86.00"},
            {"rate": "12", "cgst": "230.40", "sgst": "230.40"},
        ],
        "paymentMethod": "UPI",
        "paymentStatus": "PAID",
        "documentType": "INVOICE",
        "category": "Groceries",
        "categorySource": "RULE",
        "tags": ["wholesale"],
        "status": "CONFIRMED",
        "autopilotReason": "Clean bill within ₹1,00,000 limit",
    }
    text, markup = format_bill_card(
        clean,
        month_context={"monthTotal": Decimal("45000"), "categoryTotal": Decimal("15312"), "deltaPct": 12},
        budget_status="Budget: 62% used",
    )
    assert "<script>" not in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; Krishna &amp; Co" in text
    assert "₹15,312" in text
    assert "Auto-approved" in text
    assert "This month: ₹45,000 spent, ₹15,312 on Groceries (+12% vs usual)" in text
    assert "Budget: 62% used" in text
    btns = [b["text"] for r in markup["inline_keyboard"] for b in r]
    assert "Confirm" not in btns
    assert "Undo" in btns and "Category" in btns and "Edit total" in btns and "Paid / On credit" in btns and "Details" in btns and "Open in app" in btns

    # 2. Held bill with reasons & warnings + duplicate
    held = {
        **clean,
        "expenseId": "exp-held-1",
        "status": "NEEDS_REVIEW",
        "gstinWarning": "GSTIN checksum mismatch",
        "taxBreakupWarning": "Incomplete",
        "issues": [{"code": "DUPLICATE_SUSPECTED"}],
        "refundMatchCandidates": [{"expenseId": "orig-1"}],
        "autopilotDecision": {
            "approved": False,
            "reasons": [{"code": "AMOUNT_OVER_LIMIT", "humanSentence": "Total exceeds first-time limit"}],
        },
    }
    held_text, held_markup = format_bill_card(held)
    assert "Needs your attention" in held_text
    assert "Total exceeds first-time limit" in held_text
    assert "GSTIN could not be verified" in held_text
    assert "Tax split incomplete" in held_text
    assert "Possible duplicate" in held_text
    assert "Possible refund match" in held_text
    held_btns = [b["text"] for r in held_markup["inline_keyboard"] for b in r]
    assert "Confirm" in held_btns

    # 3. Credit note
    cn = {**clean, "documentType": "CREDIT_NOTE", "total": Decimal("-500.00")}
    cn_text, _ = format_bill_card(cn)
    assert "Credit note" in cn_text

    # 4. Warranty bill + Credit purchase bill
    cw = {
        **clean,
        "paymentStatus": "UNPAID",
        "balanceDue": Decimal("13960.00"),
        "dueDate": "2026-12-29",
    }
    cw_text, _ = format_bill_card(
        cw,
        warranties=[{"itemName": "POS Printer", "warrantyExpiresAt": "2027-12-14"}],
    )
    assert "Supplier balance due: ₹13,960 • Due: 2026-12-29" in cw_text
    assert "Warranty: POS Printer (exp 2027-12-14)" in cw_text

    # 5. Unreadable image pre-check
    ok_bad, err_bad = validate_receipt_file_bytes(b"NOT_AN_IMAGE_BYTES", "image/jpeg")
    assert not ok_bad
    assert "clearer photo" in (err_bad or "").lower()
    assert "lay it flat, good light" in (err_bad or "").lower()


@mock_aws
def test_single_bill_instant_reply_notify_edit_and_90s_delay(monkeypatch: pytest.MonkeyPatch):
    ssm, ddb, s3 = _setup_aws(monkeypatch)
    ddb.Table("tg-links").put_item(Item={"chatId": "101", "userId": "u1"})
    today_iso = ist_today().isoformat()

    calls: list[tuple[str, dict[str, Any]]] = []
    fake_jpg = b"\xff\xd8\xff\xe0VALID_JPG"

    def fake_urlopen(req, timeout=10):
        url = req.full_url
        if "/sendMessage" in url:
            body = json.loads(req.data.decode("utf-8"))
            calls.append(("sendMessage", body))
            return _FakeResp(json.dumps({"ok": True, "result": {"message_id": 500 + len(calls)}}).encode("utf-8"))
        if "/editMessageText" in url:
            body = json.loads(req.data.decode("utf-8"))
            calls.append(("editMessageText", body))
            return _FakeResp(b'{"ok":true}')
        if "/getFile?" in url:
            return _FakeResp(b'{"ok":true,"result":{"file_path":"photos/a.jpg"}}')
        if "/file/bot" in url:
            return _FakeResp(fake_jpg)
        raise AssertionError(url)

    event = {
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_SECRET},
        "body": json.dumps({
            "update_id": 9001,
            "message": {"chat": {"id": 101}, "photo": [{"file_id": "f1", "file_size": len(fake_jpg)}]},
        }),
    }
    res = tg_webhook.lambda_handler(event, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=fake_urlopen)
    assert res["statusCode"] == 200
    assert calls[0][0] == "sendMessage"
    assert calls[0][1]["text"] == "Reading your bill..."

    receipts = ddb.Table("tg-receipts").scan()["Items"]
    assert len(receipts) == 1
    rid = receipts[0]["receiptId"]
    assert receipts[0]["source"] == "telegram"
    assert receipts[0]["telegramChatId"] == "101"
    assert receipts[0]["telegramMessageId"] == "501"

    # 90s delay check while still UPLOADING -> sends "Still reading..." once
    d1 = tg_notify.lambda_handler(
        {"Records": [{"body": json.dumps({"kind": "STILL_READING", "userId": "u1", "receiptId": rid, "chatId": "101", "messageId": "501"})}]},
        None,
        ddb_resource=ddb,
        ssm_client=ssm,
        urlopen_fn=fake_urlopen,
    )
    assert d1["processed"] == 1
    assert any("Still reading this one" in c[1]["text"] for c in calls if c[0] == "editMessageText")

    # Save expense and trigger NotifyTelegram twice (idempotent!)
    ddb.Table("tg-expenses").put_item(
        Item={
            "userId": "u1",
            "expenseId": rid,
            "vendorName": "Techtronics",
            "invoiceDate": today_iso,
            "total": Decimal("25960.00"),
            "subtotal": Decimal("22000.00"),
            "taxTotal": Decimal("3960.00"),
            "category": "Office Supplies",
            "categorySource": "AGENT",
            "status": "CONFIRMED",
            "autopilotReason": "Within limit",
        }
    )
    n1 = tg_notify.lambda_handler(
        {"userId": "u1", "receiptId": rid, "status": "PROCESSED"},
        None,
        ddb_resource=ddb,
        ssm_client=ssm,
        urlopen_fn=fake_urlopen,
    )
    n2 = tg_notify.lambda_handler(
        {"userId": "u1", "receiptId": rid, "status": "PROCESSED"},
        None,
        ddb_resource=ddb,
        ssm_client=ssm,
        urlopen_fn=fake_urlopen,
    )
    assert n1["notified"] is True
    assert n2 == {"skipped": True, "reason": "ALREADY_NOTIFIED"}
    card_edits = [c for c in calls if c[0] == "editMessageText" and "Techtronics" in c[1]["text"]]
    assert len(card_edits) == 1


@mock_aws
def test_20_duplicate_updates_and_media_group_of_4(monkeypatch: pytest.MonkeyPatch):
    ssm, ddb, s3 = _setup_aws(monkeypatch)
    ddb.Table("tg-links").put_item(Item={"chatId": "202", "userId": "u2"})
    fake_jpg = b"\xff\xd8\xff\xe0VALID_JPG"
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_urlopen(req, timeout=10):
        url = req.full_url
        if "/sendMessage" in url:
            body = json.loads(req.data.decode("utf-8"))
            calls.append(("sendMessage", body))
            return _FakeResp(json.dumps({"ok": True, "result": {"message_id": 800 + len(calls)}}).encode("utf-8"))
        if "/editMessageText" in url:
            calls.append(("editMessageText", json.loads(req.data.decode("utf-8"))))
            return _FakeResp(b'{"ok":true}')
        if "/getFile?" in url:
            return _FakeResp(b'{"ok":true,"result":{"file_path":"photos/m.jpg"}}')
        if "/file/bot" in url:
            return _FakeResp(fake_jpg)
        raise AssertionError(url)

    # 20 duplicate updates with same update_id -> 1 sendMessage, 1 S3 object
    dup_event = {
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_SECRET},
        "body": json.dumps({
            "update_id": 55555,
            "message": {"chat": {"id": 202}, "photo": [{"file_id": "fdup", "file_size": len(fake_jpg)}]},
        }),
    }
    for _ in range(20):
        res = tg_webhook.lambda_handler(dup_event, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=fake_urlopen)
        assert res["statusCode"] == 200
    assert len([c for c in calls if c[0] == "sendMessage"]) == 1
    assert s3.list_objects_v2(Bucket="tg-bucket", Prefix="uploads/u2/")["KeyCount"] == 1

    # Media group of 4 -> only 1 sendMessage for the batch
    calls.clear()
    for i in range(4):
        mg_event = {
            "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_SECRET},
            "body": json.dumps({
                "update_id": 60000 + i,
                "message": {
                    "chat": {"id": 202},
                    "media_group_id": "album-99",
                    "photo": [{"file_id": f"mg-{i}", "file_size": len(fake_jpg)}],
                },
            }),
        }
        # Vary bytes slightly so batch file-hash dedup doesn't treat them as identical files
        fake_jpg_i = b"\xff\xd8\xff\xe0VALID_JPG_" + str(i).encode("ascii")
        def mg_urlopen(req, timeout=10, b=fake_jpg_i):
            if "/file/bot" in req.full_url:
                return _FakeResp(b)
            return fake_urlopen(req, timeout=timeout)
        tg_webhook.lambda_handler(mg_event, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=mg_urlopen)

    assert len([c for c in calls if c[0] == "sendMessage"]) == 1
    assert len([c for c in calls if c[0] == "editMessageText"]) == 3


@mock_aws
def test_forged_callbacks_rejected_and_owner_callbacks_work(monkeypatch: pytest.MonkeyPatch):
    ssm, ddb, s3 = _setup_aws(monkeypatch)
    ddb.Table("tg-links").put_item(Item={"chatId": "301", "userId": "owner-u"})
    ddb.Table("tg-links").put_item(Item={"chatId": "302", "userId": "attacker-u"})
    ddb.Table("tg-expenses").put_item(
        Item={
            "userId": "owner-u",
            "expenseId": "exp-1",
            "vendorName": "Sharma Stores",
            "total": Decimal("500.00"),
            "status": "NEEDS_REVIEW",
            "lineItems": [{"description": "Tea", "quantity": 2, "totalPrice": "500.00"}],
        }
    )

    sent: list[dict[str, Any]] = []

    def fake_urlopen(req, timeout=10):
        if "/sendMessage" in req.full_url:
            sent.append(json.loads(req.data.decode("utf-8")))
        return _FakeResp(b'{"ok":true}')

    # Attacker tries to confirm owner's expense -> rejected!
    forged_ev = {
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_SECRET},
        "body": json.dumps({
            "update_id": 70001,
            "callback_query": {"id": "cb1", "data": "c:ok:exp-1", "message": {"chat": {"id": 302}}},
        }),
    }
    tg_webhook.lambda_handler(forged_ev, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=fake_urlopen)
    assert "not found" in sent[-1]["text"].lower()
    assert ddb.Table("tg-expenses").get_item(Key={"userId": "owner-u", "expenseId": "exp-1"})["Item"]["status"] == "NEEDS_REVIEW"

    # Owner taps Confirm -> CONFIRMED
    ok_ev = {
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_SECRET},
        "body": json.dumps({
            "update_id": 70002,
            "callback_query": {"id": "cb2", "data": "c:ok:exp-1", "message": {"chat": {"id": 301}}},
        }),
    }
    tg_webhook.lambda_handler(ok_ev, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=fake_urlopen)
    assert ddb.Table("tg-expenses").get_item(Key={"userId": "owner-u", "expenseId": "exp-1"})["Item"]["status"] == "CONFIRMED"

    # Owner taps Details -> line items sent
    det_ev = {
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_SECRET},
        "body": json.dumps({
            "update_id": 70003,
            "callback_query": {"id": "cb3", "data": "c:det:exp-1", "message": {"chat": {"id": 301}}},
        }),
    }
    tg_webhook.lambda_handler(det_ev, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=fake_urlopen)
    assert "Tea" in sent[-1]["text"]

    # Owner taps Edit total then replies "650.50"
    tot_ev = {
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_SECRET},
        "body": json.dumps({
            "update_id": 70004,
            "callback_query": {"id": "cb4", "data": "c:tot:exp-1", "message": {"chat": {"id": 301}}},
        }),
    }
    tg_webhook.lambda_handler(tot_ev, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=fake_urlopen)
    reply_ev = {
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_SECRET},
        "body": json.dumps({
            "update_id": 70005,
            "message": {"chat": {"id": 301}, "text": "650.50"},
        }),
    }
    tg_webhook.lambda_handler(reply_ev, None, ssm_client=ssm, ddb_resource=ddb, s3_client=s3, urlopen_fn=fake_urlopen)
    assert ddb.Table("tg-expenses").get_item(Key={"userId": "owner-u", "expenseId": "exp-1"})["Item"]["total"] == Decimal("650.50")
