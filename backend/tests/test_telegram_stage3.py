"""Stage 3 tests for proactive digests, Snooze/Mute, smart follow-ups, group opt-in, /status, and error retry."""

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

from telegram_cards import format_bill_card  # noqa: E402
from telegram_proactive import (  # noqa: E402
    build_monthly_ca_pack_message,
    build_proactive_digest_message,
    build_subscription_renewal_message,
    build_warranty_reminder_message,
    is_proactive_allowed,
    is_quiet_hours,
)


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


tg_app = _load("tg_webhook_s3", WEBHOOK_PATH)
TEST_TOKEN = "123456:STAGE3_TOKEN"
TEST_SECRET = "stage3-secret-xyz"
_SEQ = itertools.count(5000)


class _FakeResp:
    status = 200

    def __init__(self, body: bytes = b'{"ok":true,"result":{"message_id":321}}') -> None:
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
    monkeypatch.setenv("TELEGRAM_LINKS_TABLE", "s3-links")
    monkeypatch.setenv("TELEGRAM_LINK_CODES_TABLE", "s3-codes")
    monkeypatch.setenv("EXPENSES_TABLE", "s3-expenses")
    monkeypatch.setenv("USER_PREFS_TABLE", "s3-prefs")

    ssm = boto3.client("ssm", region_name="us-east-1")
    ssm.put_parameter(Name="/receipt-agent/dev/telegram-bot-token", Value=TEST_TOKEN, Type="SecureString")
    ssm.put_parameter(Name="/receipt-agent/dev/telegram-webhook-secret", Value=TEST_SECRET, Type="SecureString")

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    for name, pk, sk in [
        ("s3-links", "chatId", None),
        ("s3-codes", "code", None),
        ("s3-prefs", "userId", None),
        ("s3-expenses", "userId", "expenseId"),
    ]:
        attrs = [{"AttributeName": pk, "AttributeType": "S"}]
        keys = [{"AttributeName": pk, "KeyType": "HASH"}]
        if sk:
            attrs.append({"AttributeName": sk, "AttributeType": "S"})
            keys.append({"AttributeName": sk, "KeyType": "RANGE"})
        ddb.create_table(TableName=name, BillingMode="PAY_PER_REQUEST", AttributeDefinitions=attrs, KeySchema=keys)
    return ssm, ddb


def _ev(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "headers": {"X-Telegram-Bot-Api-Secret-Token": TEST_SECRET},
        "body": json.dumps({"update_id": next(_SEQ), **payload}),
    }


def test_proactive_quiet_hours_idempotency_and_formatters():
    assert is_quiet_hours({}, 23) is True
    assert is_quiet_hours({}, 9) is False
    assert is_proactive_allowed({"channels": ["IN_APP"]}, "digest", "2026-12-20", hour_ist=9) is False
    assert is_proactive_allowed({"channels": ["TELEGRAM"], "mutedReminders": ["digest"]}, "digest", "2026-12-20", hour_ist=9) is False
    assert is_proactive_allowed({"channels": ["TELEGRAM"], "snoozedReminders": {"digest": "2026-12-21"}}, "digest", "2026-12-20", hour_ist=9) is False
    assert is_proactive_allowed({"channels": ["TELEGRAM"], "lastProactiveSent": {"digest": "2026-12-20"}}, "digest", "2026-12-20", hour_ist=9) is False
    assert is_proactive_allowed({"channels": ["TELEGRAM"]}, "digest", "2026-12-20", hour_ist=9) is True

    # Empty digest returns None
    assert build_proactive_digest_message() is None

    # Non-empty digest, warranty, subscription, CA pack include Snooze & Mute buttons
    d_txt, d_mk = build_proactive_digest_message(due_count=2, overdue_count=1, needs_review_count=1, language="hinglish") or ("", {})
    assert "Subah ka update" in d_txt
    d_cbs = [b["callback_data"] for r in d_mk["inline_keyboard"] for b in r]
    assert "p:snz:digest" in d_cbs and "p:mute:digest" in d_cbs

    w_txt, w_mk = build_warranty_reminder_message({"itemName": "POS Printer", "expiresOn": "2026-12-27"}, 7)
    assert "Expiring in 7 days" in w_txt
    assert "p:mute:warranty" in [b["callback_data"] for r in w_mk["inline_keyboard"] for b in r]

    s_txt, _ = build_subscription_renewal_message({"vendorName": "Zoho", "amount": Decimal("999")})
    assert "Renewal tomorrow" in s_txt

    p_txt, _ = build_monthly_ca_pack_message("2026-12")
    assert "CA GST pack" in p_txt


@mock_aws
def test_smart_followups_snooze_mute_group_optin_and_status(monkeypatch: pytest.MonkeyPatch):
    ssm, ddb = _setup_aws(monkeypatch)
    ddb.Table("s3-links").put_item(Item={"chatId": "401", "userId": "u4"})
    ddb.Table("s3-links").put_item(Item={"chatId": "-100999", "userId": "u4"})
    ddb.Table("s3-prefs").put_item(Item={"userId": "u4", "allowTelegramGroup": False})
    ddb.Table("s3-expenses").put_item(
        Item={
            "userId": "u4",
            "expenseId": "e-held",
            "vendorName": "ABC Traders",
            "total": Decimal("1200.00"),
            "status": "NEEDS_REVIEW",
            "gstinWarning": "Checksum mismatch",
            "refundMatchCandidates": [{"expenseId": "orig-99"}],
        }
    )

    # Held card has Fix now & Link refund buttons
    _card_txt, card_mk = format_bill_card(ddb.Table("s3-expenses").get_item(Key={"userId": "u4", "expenseId": "e-held"})["Item"])
    cbs = [b["callback_data"] for r in card_mk["inline_keyboard"] for b in r if "callback_data" in b]
    assert "c:fix:e-held" in cbs
    assert "c:ref:e-held" in cbs

    sent: list[dict[str, Any]] = []

    def fake_urlopen(req, timeout=8):
        if "/sendMessage" in req.full_url:
            sent.append(json.loads(req.data.decode("utf-8")))
        return _FakeResp()

    # 1. Group message ignored when allowTelegramGroup=False
    res_grp_off = tg_app.lambda_handler(
        _ev({"message": {"chat": {"id": -100999, "type": "supergroup"}, "text": "/summary"}}),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    assert json.loads(res_grp_off["body"]).get("ignored") == "group_not_opted_in"
    assert len(sent) == 0

    # 2. Opt in to group -> /status works
    ddb.Table("s3-prefs").update_item(
        Key={"userId": "u4"},
        UpdateExpression="SET allowTelegramGroup = :t",
        ExpressionAttributeValues={":t": True},
    )
    tg_app.lambda_handler(
        _ev({"message": {"chat": {"id": -100999, "type": "supergroup"}, "text": "/status"}}),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    assert "Bot status: OK" in sent[-1]["text"]

    # 3. Fix now -> Mark as verified -> Link refund
    for cb in ("c:fix:e-held", "c:fv:e-held", "c:ref:e-held"):
        tg_app.lambda_handler(
            _ev({"callback_query": {"id": "cb", "data": cb, "message": {"chat": {"id": 401}}}}),
            None,
            ssm_client=ssm,
            ddb_resource=ddb,
            urlopen_fn=fake_urlopen,
        )
    exp = ddb.Table("s3-expenses").get_item(Key={"userId": "u4", "expenseId": "e-held"})["Item"]
    assert exp["status"] == "CONFIRMED"
    assert exp["gstinVerified"] is True
    assert exp["refundLinked"] is True

    # 4. Snooze & Mute callbacks persist to UserPrefs
    tg_app.lambda_handler(
        _ev({"callback_query": {"id": "cbs", "data": "p:snz:digest", "message": {"chat": {"id": 401}}}}),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    tg_app.lambda_handler(
        _ev({"callback_query": {"id": "cbm", "data": "p:mute:warranty", "message": {"chat": {"id": 401}}}}),
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_urlopen,
    )
    pref = ddb.Table("s3-prefs").get_item(Key={"userId": "u4"})["Item"]
    assert "digest" in (pref.get("snoozedReminders") or {})
    assert "warranty" in (pref.get("mutedReminders") or [])
