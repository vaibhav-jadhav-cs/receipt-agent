"""Tests for Adaptive Guidance engine, verified messaging, API, digest, and Telegram."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"
LAYER_PYTHON_DIR = BACKEND_DIR / "layers" / "common" / "python"
SCRIPTS_DIR = ROOT_DIR / "scripts"

for p in (LAYER_PYTHON_DIR, SCRIPTS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import seed_demo_data  # noqa: E402
from db import sanitize_for_dynamodb  # noqa: E402
from guidance_engine import (  # noqa: E402
    compose_deterministic_message,
    compose_guidance_message,
    compute_guidance_facts,
    verify_guidance_message,
)


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


analytics_app = _load_mod("ag_analytics_api", BACKEND_DIR / "functions" / "analytics_api" / "app.py")
daily_app = _load_mod("ag_daily_reminders", BACKEND_DIR / "functions" / "daily_reminders" / "app.py")
tg_app = _load_mod("ag_telegram_webhook", BACKEND_DIR / "functions" / "telegram_webhook" / "app.py")

TODAY = date(2026, 12, 20)  # Sunday


def _exp(eid: str, d: date, cat: str, vendor: str, amt: str, doc_type: str = "INVOICE") -> dict[str, Any]:
    return {
        "expenseId": eid,
        "invoiceDate": d.isoformat(),
        "category": cat,
        "vendorName": vendor,
        "total": Decimal(amt),
        "status": "CONFIRMED",
        "documentType": doc_type,
    }


def test_cold_start_and_hinglish_rendering() -> None:
    few = [
        _exp("e1", TODAY - timedelta(days=1), "Groceries", "BigBasket", "500.00"),
        _exp("e2", TODAY - timedelta(days=8), "Food & Dining", "Swiggy", "400.00"),
    ]
    facts = compute_guidance_facts(few, TODAY)
    assert facts["headline_status"] == "LEARNING"
    assert facts["learning"] is True
    assert facts["bill_count"] == 2
    assert facts["week_count"] == 2

    en_msg = compose_deterministic_message(facts, language="en")
    hi_msg = compose_deterministic_message(facts, language="hinglish")
    assert "2 bills" in en_msg
    assert "2 bills" in hi_msg
    assert "seekh" in hi_msg.lower()


def test_stable_history_outlier_and_thin_week_exclusion() -> None:
    history: list[dict[str, Any]] = []
    # 6 prior weeks, 2 bills/week in Groceries (~1000/wk)
    for wk in range(1, 7):
        d = TODAY - timedelta(days=wk * 7)
        history.append(_exp(f"g-{wk}-a", d - timedelta(days=2), "Groceries", "BigBasket", "600.00"))
        history.append(_exp(f"g-{wk}-b", d - timedelta(days=1), "Groceries", "Mother Dairy", "400.00"))
    # 1 thin week (1 bill) that should be excluded from baseline
    history.append(_exp("thin-1", TODAY - timedelta(days=49), "Groceries", "Local", "100.00"))
    # Refunds should be ignored
    history.append(_exp("ref-1", TODAY - timedelta(days=1), "Groceries", "BigBasket", "5000.00", doc_type="CREDIT_NOTE"))

    # Current week: normal Groceries (1000) + one big ₹15,000 outlier from Apollo
    history.append(_exp("cur-1", TODAY - timedelta(days=1), "Groceries", "BigBasket", "600.00"))
    history.append(_exp("cur-2", TODAY, "Groceries", "Mother Dairy", "400.00"))
    history.append(_exp("cur-big", TODAY, "Healthcare", "Apollo Pharmacy", "15000.00"))

    facts = compute_guidance_facts(history, TODAY)
    assert facts["learning"] is False
    assert facts["headline_status"] == "UNUSUAL"
    assert len(facts["one_off_bills"]) == 1
    assert facts["one_off_bills"][0]["vendorName"] == "Apollo Pharmacy"
    msg = compose_deterministic_message(facts, language="en")
    assert "Apollo Pharmacy" in msg
    assert "₹15,000" in msg


def test_seed_demo_data_has_10_weeks_and_groceries_bump() -> None:
    items = seed_demo_data.build_synthetic_demo_expenses("demo-user", months=6, ref_date=TODAY)
    facts = compute_guidance_facts(items, TODAY)
    assert facts["learning"] is False
    assert any(it["category"] == "Groceries" and it["reason"] == "HIGH" for it in facts["items"])


def test_seasonality_only_when_12_plus_months() -> None:
    short_hist = [
        _exp(f"s-{i}", TODAY - timedelta(days=i * 7), "Groceries", "BigBasket", "1000.00")
        for i in range(1, 7)
    ] + [
        _exp(f"s2-{i}", TODAY - timedelta(days=i * 7 + 1), "Food & Dining", "Swiggy", "500.00")
        for i in range(1, 7)
    ]
    assert compute_guidance_facts(short_hist, TODAY)["seasonality"] is None

    long_hist = short_hist + [
        _exp("ly-1", TODAY - timedelta(days=366), "Groceries", "BigBasket", "2000.00"),
    ]
    assert compute_guidance_facts(long_hist, TODAY)["seasonality"] is not None


def test_llm_number_verification_fallback() -> None:
    facts = {
        "headline_status": "WATCH",
        "learning": False,
        "bill_count": 20,
        "week_count": 8,
        "items": [{"category": "Groceries", "delta_pct": 18, "delta_amount": "500", "reason": "HIGH"}],
        "one_off_bills": [],
        "why_bills": [],
        "month_projection": "24000",
        "month_projection_formatted": "₹24,000",
    }
    # Made-up number (47%) -> rejected -> deterministic fallback
    msg_bad, used_llm_bad = compose_guidance_message(
        facts,
        llm_rewrite_fn=lambda _f, _l: "Your Groceries jumped 47% this week!",
    )
    assert used_llm_bad is False
    assert "+18%" in msg_bad

    # Hallucinated URL -> rejected
    assert verify_guidance_message("Groceries +18% https://evil.example", facts) is False
    # Hallucinated @handle -> rejected
    assert verify_guidance_message("Ask @FakeBot about +18%", facts) is False

    # Valid rewrite with exact fact number -> accepted
    msg_ok, used_llm_ok = compose_guidance_message(
        facts,
        llm_rewrite_fn=lambda _f, _l: "Spending looks steady except Groceries (+18%). No action needed.",
    )
    assert used_llm_ok is True
    assert "+18%" in msg_ok


def _setup_guidance_aws(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("EXPENSES_TABLE", "ag-expenses")
    monkeypatch.setenv("USER_PREFS_TABLE", "ag-prefs")
    monkeypatch.setenv("INSIGHTS_TABLE", "ag-insights")
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", "ag-counters")
    monkeypatch.setenv("WARRANTY_ITEMS_TABLE", "ag-warranties")
    monkeypatch.setenv("TELEGRAM_LINKS_TABLE", "ag-tg-links")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN_PARAM", "/receipt-agent/dev/telegram-bot-token")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET_PARAM", "/receipt-agent/dev/telegram-webhook-secret")
    monkeypatch.setenv("ENABLE_TELEGRAM", "true")

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName="ag-expenses",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "invoiceDate", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "expenseId", "KeyType": "RANGE"}],
        GlobalSecondaryIndexes=[
            {"IndexName": "ByDate", "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "invoiceDate", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "ALL"}}
        ],
    )
    ddb.create_table(
        TableName="ag-prefs",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
    )
    ddb.create_table(
        TableName="ag-insights",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "insightId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "insightId", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName="ag-counters",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "counterKey", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "counterKey", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName="ag-tg-links",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "chatId", "AttributeType": "S"}, {"AttributeName": "userId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "chatId", "KeyType": "HASH"}],
        GlobalSecondaryIndexes=[
            {"IndexName": "ByUserId", "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}], "Projection": {"ProjectionType": "ALL"}}
        ],
    )
    ssm = boto3.client("ssm", region_name="us-east-1")
    ssm.put_parameter(Name="/receipt-agent/dev/telegram-bot-token", Value="123:FAKE_TOKEN", Type="SecureString")
    ssm.put_parameter(Name="/receipt-agent/dev/telegram-webhook-secret", Value="sec-123", Type="SecureString")
    return ddb, ssm


@mock_aws
def test_api_snooze_isolation_digest_and_telegram_insight(monkeypatch: pytest.MonkeyPatch) -> None:
    ddb, ssm = _setup_guidance_aws(monkeypatch)
    exp_tbl = ddb.Table("ag-expenses")
    for item in seed_demo_data.build_synthetic_demo_expenses("user-a", months=4, ref_date=date.today()):
        exp_tbl.put_item(Item=sanitize_for_dynamodb(item))

    # 1. GET /analytics/guidance for user-a vs user-b (isolation)
    res_a = analytics_app.lambda_handler(
        {"requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": {"claims": {"sub": "user-a"}}}}, "rawPath": "/analytics/guidance"},
        None,
    )
    assert res_a["statusCode"] == 200
    body_a = json.loads(res_a["body"])
    assert body_a["facts"]["learning"] is False

    res_b = analytics_app.lambda_handler(
        {"requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": {"claims": {"sub": "user-b"}}}}, "rawPath": "/analytics/guidance"},
        None,
    )
    assert res_b["statusCode"] == 200
    assert json.loads(res_b["body"])["facts"]["learning"] is True

    # 2. Snooze Groceries -> excluded on next GET
    snz = analytics_app.lambda_handler(
        {
            "requestContext": {"http": {"method": "POST"}, "authorizer": {"jwt": {"claims": {"sub": "user-a"}}}},
            "rawPath": "/analytics/guidance/snooze",
            "body": json.dumps({"category": "Groceries", "action": "snooze"}),
        },
        None,
    )
    assert snz["statusCode"] == 200
    res_a2 = analytics_app.lambda_handler(
        {"requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": {"claims": {"sub": "user-a"}}}}, "rawPath": "/analytics/guidance"},
        None,
    )
    assert not any(it["category"] == "Groceries" for it in json.loads(res_a2["body"])["facts"]["items"])

    # 3. Weekly digest idempotency
    ddb.Table("ag-prefs").put_item(Item={"userId": "user-a", "guidanceEnabled": True, "guidanceDay": "sun", "guidanceChannel": "in_app"})
    ddb.Table("ag-tg-links").put_item(Item={"chatId": "555111", "userId": "user-a"})
    d1 = daily_app._process_weekly_guidance_digests(TODAY, "2026-12-20T03:30:00Z", ddb_resource=ddb, ssm_client=ssm, force_run=True)
    assert d1["sent"] == 1
    d2 = daily_app._process_weekly_guidance_digests(TODAY, "2026-12-20T04:00:00Z", ddb_resource=ddb, ssm_client=ssm, force_run=True)
    assert d2["sent"] == 0

    # 4. Telegram /insight & Why? callback
    tg_app.reset_secret_cache()
    sent: list[dict[str, Any]] = []

    class _Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_open(req, timeout=8):
        sent.append(json.loads(req.data.decode("utf-8")))
        return _Resp()

    r_ins = tg_app.lambda_handler(
        {"headers": {"X-Telegram-Bot-Api-Secret-Token": "sec-123"}, "body": json.dumps({"update_id": 1, "message": {"chat": {"id": 555111}, "text": "/insight"}})},
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_open,
    )
    assert r_ins["statusCode"] == 200
    assert sent[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "guidance:why"

    r_why = tg_app.lambda_handler(
        {"headers": {"X-Telegram-Bot-Api-Secret-Token": "sec-123"}, "body": json.dumps({"update_id": 2, "callback_query": {"id": "cb1", "data": "guidance:why", "message": {"chat": {"id": 555111}}}})},
        None,
        ssm_client=ssm,
        ddb_resource=ddb,
        urlopen_fn=fake_open,
    )
    assert r_why["statusCode"] == 200
    assert "Top bills" in sent[1]["text"]
