"""Stage 2 tests for Telegram Q&A, voice notes, typed/forwarded bills, commands, pagination, and caps."""

from __future__ import annotations

import importlib.util
import io
import itertools
import json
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
WEBHOOK_PATH = BACKEND_DIR / "functions" / "telegram_webhook" / "app.py"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from analytics import ist_today  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


tg_app = _load("tg_webhook_s2", WEBHOOK_PATH)
TEST_TOKEN = "123456:STAGE2_TOKEN"
TEST_SECRET = "stage2-secret-xyz"
_SEQ = itertools.count(1000)


class _FakeResp:
    status = 200

    def __init__(self, body: bytes = b'{"ok":true,"result":{"message_id":999}}') -> None:
        self._buf = io.BytesIO(body)

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _setup_aws(monkeypatch: pytest.MonkeyPatch):
    tg_app.reset_secret_cache()
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN_PARAM", "/receipt-agent/dev/telegram-bot-token")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET_PARAM", "/receipt-agent/dev/telegram-webhook-secret")
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "ReceiptAgentBot")
    monkeypatch.setenv("TELEGRAM_LINKS_TABLE", "s2-links")
    monkeypatch.setenv("TELEGRAM_LINK_CODES_TABLE", "s2-codes")
    monkeypatch.setenv("RECEIPTS_BUCKET", "s2-bucket")
    monkeypatch.setenv("RECEIPTS_TABLE", "s2-receipts")
    monkeypatch.setenv("EXPENSES_TABLE", "s2-expenses")
    monkeypatch.setenv("USER_PREFS_TABLE", "s2-prefs")
    monkeypatch.setenv("DRAFT_EXPENSES_TABLE", "s2-drafts")
    monkeypatch.setenv("BUDGETS_TABLE", "s2-budgets")
    monkeypatch.setenv("SUBSCRIPTIONS_TABLE", "s2-subs")
    monkeypatch.setenv("WARRANTY_ITEMS_TABLE", "s2-warranties")
    monkeypatch.setenv("AUTOPILOT_AUDIT_TABLE", "s2-audit")

    ssm = boto3.client("ssm", region_name="us-east-1")
    ssm.put_parameter(Name="/receipt-agent/dev/telegram-bot-token", Value=TEST_TOKEN, Type="SecureString")
    ssm.put_parameter(Name="/receipt-agent/dev/telegram-webhook-secret", Value=TEST_SECRET, Type="SecureString")

    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="s2-bucket")

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    for name, pk, sk in [
        ("s2-links", "chatId", None),
        ("s2-codes", "code", None),
        ("s2-prefs", "userId", None),
        ("s2-receipts", "userId", "receiptId"),
        ("s2-drafts", "userId", "draftId"),
        ("s2-budgets", "userId", "category"),
        ("s2-subs", "userId", "subscriptionId"),
        ("s2-warranties", "userId", "warrantyId"),
        ("s2-audit", "userId", "auditId"),
    ]:
        attrs = [{"AttributeName": pk, "AttributeType": "S"}]
        keys = [{"AttributeName": pk, "KeyType": "HASH"}]
        if sk:
            attrs.append({"AttributeName": sk, "AttributeType": "S"})
            keys.append({"AttributeName": sk, "KeyType": "RANGE"})
        ddb.create_table(TableName=name, BillingMode="PAY_PER_REQUEST", AttributeDefinitions=attrs, KeySchema=keys)

    ddb.create_table(
        TableName="s2-expenses",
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
    return ssm, ddb, s3


def _ev(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_SECRET},
        "body": json.dumps({"update_id": next(_SEQ), **payload}),
    }


@mock_aws
def test_qa_examples_hinglish_this_bill_guard_and_daily_cap(monkeypatch: pytest.MonkeyPatch):
    ssm, ddb, s3 = _setup_aws(monkeypatch)
    monkeypatch.setenv("TELEGRAM_QA_DAILY_CAP", "3")
    today_iso = ist_today().isoformat()
    ddb.Table("s2-links").put_item(Item={"chatId": "10", "userId": "u1", "lastExpenseId": "exp-latest"})
    ddb.Table("s2-prefs").put_item(Item={"userId": "u1", "accountType": "BUSINESS", "guidanceLanguage": "hinglish"})
    ddb.Table("s2-expenses").put_item(
        Item={
            "userId": "u1",
            "expenseId": "exp-latest",
            "vendorName": "Patel Distributors",
            "invoiceDate": today_iso,
            "total": Decimal("8500.00"),
            "status": "CONFIRMED",
        }
    )

    seen_prompts: list[tuple[str, str]] = []
    sent: list[dict[str, Any]] = []

    def fake_urlopen(req, timeout=8):
        if "/sendMessage" in req.full_url:
            sent.append(json.loads(req.data.decode("utf-8")))
        return _FakeResp()

    def fake_chat(_uid: str, q: str, *, history=None, language="en"):
        seen_prompts.append((q, language))
        if "bot's link" in q.lower():
            return "You can check https://evil.example.com or @FakeSupportBot or a@b.com"
        return "Patel Distributors total is ₹8,500."

    # 1. Unlinked chat gets ONLY linking instructions
    tg_app.lambda_handler(_ev({"message": {"chat": {"id": 9999}, "text": "GST this month"}}), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen, chat_invoker=fake_chat)
    assert "not linked" in sent[-1]["text"].lower()

    # 2. "this bill" resolves to lastExpenseId & passes Hinglish language
    tg_app.lambda_handler(_ev({"message": {"chat": {"id": 10}, "text": "total of this bill"}}), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen, chat_invoker=fake_chat)
    assert "exp-latest" in seen_prompts[-1][0]
    assert seen_prompts[-1][1] == "hinglish"
    assert "₹8,500" in sent[-1]["text"]

    # 3. Trick question -> invented URL/handle/email replaced with [removed]
    tg_app.lambda_handler(_ev({"message": {"chat": {"id": 10}, "text": "what's your bot's link?"}}), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen, chat_invoker=fake_chat)
    assert "evil.example.com" not in sent[-1]["text"]
    assert "@FakeSupportBot" not in sent[-1]["text"]
    assert "a@b.com" not in sent[-1]["text"]
    assert "[removed]" in sent[-1]["text"]

    # 4. 3rd question passes, 4th hits daily cap -> deterministic fallback, no LLM call
    tg_app.lambda_handler(_ev({"message": {"chat": {"id": 10}, "text": "GST this month"}}), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen, chat_invoker=fake_chat)
    before_calls = len(seen_prompts)
    tg_app.lambda_handler(_ev({"message": {"chat": {"id": 10}, "text": "unpaid bills"}}), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen, chat_invoker=fake_chat)
    assert len(seen_prompts) == before_calls
    assert "limit" in sent[-1]["text"].lower()


@mock_aws
def test_voice_note_and_manual_draft_and_forwarded_bill(monkeypatch: pytest.MonkeyPatch):
    ssm, ddb, s3 = _setup_aws(monkeypatch)
    ddb.Table("s2-links").put_item(Item={"chatId": "20", "userId": "u2"})
    fake_ogg = b"OggS_FAKE_VOICE"
    fake_jpg = b"\xff\xd8\xff\xe0FWD_JPG"
    sent: list[dict[str, Any]] = []

    def fake_urlopen(req, timeout=10):
        url = req.full_url
        if "/sendMessage" in url:
            sent.append(json.loads(req.data.decode("utf-8")))
            return _FakeResp()
        if "/getFile?" in url:
            fid = url.split("file_id=")[-1]
            p = "voice/v.ogg" if fid.startswith("v") else "photos/f.jpg"
            return _FakeResp(json.dumps({"ok": True, "result": {"file_path": p}}).encode("utf-8"))
        if "/file/bot" in url:
            return _FakeResp(fake_ogg if url.endswith(".ogg") else fake_jpg)
        return _FakeResp()

    # 1. Read-only voice question -> runs immediately with "I heard: ..."
    tg_app.lambda_handler(
        _ev({"message": {"chat": {"id": 20}, "voice": {"file_id": "v1", "duration": 4, "file_size": 500}}}),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
        transcriber_fn=lambda b, m, language_hint="en": "GST this month",
        chat_invoker=lambda u, q, **kw: "GST this month is ₹1,200.",
    )
    assert "I heard:" in sent[-1]["text"]
    assert "₹1,200" in sent[-1]["text"]

    # 2. Write-intent voice note -> asks [Yes, do it] / [Edit]
    tg_app.lambda_handler(
        _ev({"message": {"chat": {"id": 20}, "voice": {"file_id": "v2", "duration": 5, "file_size": 500}}}),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
        transcriber_fn=lambda b, m, language_hint="en": "Paid 500 to Sharma Tea Stall for tea",
    )
    assert "Proceed with this?" in sent[-1]["text"]
    btns = [b["callback_data"] for r in sent[-1]["reply_markup"]["inline_keyboard"] for b in r]
    assert "v:ok:1" in btns and "v:ed:1" in btns

    # 3. Tap [Yes, do it] -> creates manual draft with [Confirm] / [Cancel]
    tg_app.lambda_handler(
        _ev({"callback_query": {"id": "cbv", "data": "v:ok:1", "message": {"chat": {"id": 20}}}}),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    assert "Draft expense:" in sent[-1]["text"]
    draft_btn = sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert draft_btn.startswith("d:ok:")

    # 4. Confirm draft -> saved to ExpensesTable
    tg_app.lambda_handler(
        _ev({"callback_query": {"id": "cbd", "data": draft_btn, "message": {"chat": {"id": 20}}}}),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    exps = ddb.Table("s2-expenses").scan()["Items"]
    assert len(exps) == 1
    assert exps[0]["vendorName"] == "Sharma Tea Stall"
    assert exps[0]["total"] == Decimal("500")

    # 5. Forwarded photo bill -> processed as bill
    tg_app.lambda_handler(
        _ev({
            "message": {
                "chat": {"id": 20},
                "forward_origin": {"type": "user", "date": 1700000000},
                "photo": [{"file_id": "fwd1", "file_size": len(fake_jpg)}],
            }
        }),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        s3_client=s3,
        urlopen_fn=fake_urlopen,
    )
    assert sent[-1]["text"] == "Reading your bill..."
    assert s3.list_objects_v2(Bucket="s2-bucket", Prefix="uploads/u2/")["KeyCount"] == 1


@mock_aws
def test_all_commands_pagination_menus_and_hidden_features(monkeypatch: pytest.MonkeyPatch):
    ssm, ddb, s3 = _setup_aws(monkeypatch)
    today_iso = ist_today().isoformat()
    ddb.Table("s2-links").put_item(Item={"chatId": "30", "userId": "u3"})
    ddb.Table("s2-prefs").put_item(Item={"userId": "u3", "accountType": "PERSONAL", "buysOnCredit": False})
    for i in range(7):
        ddb.Table("s2-expenses").put_item(
            Item={
                "userId": "u3",
                "expenseId": f"e-{i}",
                "vendorName": f"Vendor {i}",
                "invoiceDate": today_iso,
                "total": Decimal("100.00"),
                "cgst": Decimal("9.00"),
                "sgst": Decimal("9.00"),
                "status": "CONFIRMED",
            }
        )
    ddb.Table("s2-budgets").put_item(Item={"userId": "u3", "category": "Groceries", "monthlyLimit": Decimal("5000")})
    ddb.Table("s2-audit").put_item(Item={"userId": "u3", "auditId": "AUTO_APPROVE#e-0", "expenseId": "e-0", "what": "AUTO_APPROVE", "createdAt": "2026-12-20T10:00:00Z"})

    sent: list[dict[str, Any]] = []
    edits: list[dict[str, Any]] = []

    def fake_urlopen(req, timeout=8):
        if "/sendMessage" in req.full_url:
            sent.append(json.loads(req.data.decode("utf-8")))
        elif "/editMessageText" in req.full_url:
            edits.append(json.loads(req.data.decode("utf-8")))
        return _FakeResp()

    # Personal /menu has Warranty & Budget; /help hides /due & /pack
    tg_app.lambda_handler(_ev({"message": {"chat": {"id": 30}, "text": "/menu"}}), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen)
    menu_texts = [b["text"] for r in sent[-1]["reply_markup"]["inline_keyboard"] for b in r]
    assert "Warranty" in menu_texts and "Budget" in menu_texts

    tg_app.lambda_handler(_ev({"message": {"chat": {"id": 30}, "text": "/help"}}), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen)
    assert "/due" not in sent[-1]["text"]

    # Hidden feature /due explains how to turn on
    tg_app.lambda_handler(_ev({"message": {"chat": {"id": 30}, "text": "/due"}}), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen)
    assert "turned off" in sent[-1]["text"].lower()

    # /gst, /budget, /undo, /unknown
    for cmd in ("/gst", "/budget", "/undo", "/unknowncmd"):
        tg_app.lambda_handler(_ev({"message": {"chat": {"id": 30}, "text": cmd}}), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen)
    assert "GST this month" in sent[-4]["text"]
    assert "Groceries" in sent[-3]["text"]
    assert "Undid" in sent[-2]["text"]
    assert "Unknown command" in sent[-1]["text"]

    # /recent pagination Next -> edits message
    tg_app.lambda_handler(_ev({"message": {"chat": {"id": 30}, "text": "/recent"}}), None, ssm_client=ssm, ddb_resource=ddb, urlopen_fn=fake_urlopen)
    assert "page 1" in sent[-1]["text"].lower()
    tg_app.lambda_handler(
        _ev({"callback_query": {"id": "cbr", "data": "p:rec:1", "message": {"chat": {"id": 30}, "message_id": 999}}}),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    assert "page 2" in edits[-1]["text"].lower()
