"""Tests for Setup Wizard presets, /me/setup endpoints, account switching, privacy export, chat tool, and Telegram /settings."""

from __future__ import annotations

import importlib.util
import json
import sys
from decimal import Decimal
from pathlib import Path

import boto3
from moto import mock_aws

ROOT = Path(__file__).resolve().parents[2]
LAYER_PY = ROOT / "backend" / "layers" / "common" / "python"
USER_PREFS_DIR = ROOT / "backend" / "functions" / "user_prefs"
AUTOPILOT_API_DIR = ROOT / "backend" / "functions" / "autopilot_api"
TG_WEBHOOK_DIR = ROOT / "backend" / "functions" / "telegram_webhook"
if str(LAYER_PY) not in sys.path:
    sys.path.insert(0, str(LAYER_PY))

import setup_presets as sp  # noqa: E402


def _load_mod(name: str, folder: Path):
    spec = importlib.util.spec_from_file_location(name, str(folder / "app.py"))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _jwt_event(method: str, path: str, user_id: str, body: dict | None = None, email: str = "user@example.com") -> dict:
    return {
        "rawPath": path,
        "requestContext": {
            "http": {"method": method, "path": path},
            "authorizer": {"jwt": {"claims": {"sub": user_id, "email": email}}},
        },
        "body": json.dumps(body) if body is not None else None,
    }


def _setup_tables(ddb) -> None:
    ddb.create_table(
        TableName="UserPrefs",
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    ddb.create_table(
        TableName="AutopilotAudit",
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "auditId", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "auditId", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    ddb.create_table(
        TableName="TelegramLinks",
        KeySchema=[{"AttributeName": "chatId", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "chatId", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )


def test_presets_all_combinations_and_validation() -> None:
    # Business presets across all 3 billSizeBands & buysOnCredit
    for band, exp_limit, exp_first in (
        ("SMALL", "10000.00", "3000.00"),
        ("MEDIUM", "100000.00", "25000.00"),
        ("LARGE", "500000.00", "50000.00"),
    ):
        for credit, exp_payables in (("YES", True), ("SOMETIMES", True), ("NO", False)):
            out = sp.compute_setup_presets(
                {
                    "accountType": "BUSINESS",
                    "businessType": "KIRANA",
                    "buysOnCredit": credit,
                    "billSizeBand": band,
                    "hasAccountant": True,
                }
            )
            assert out["autopilotSettings"]["safetyLimitInr"] == exp_limit
            assert out["autopilotSettings"]["firstTimeVendorLimitInr"] == exp_first
            assert out["enabledFeatures"]["payables"] is exp_payables
            assert out["enabledFeatures"]["gst"] is True
            assert out["enabledFeatures"]["warranty"] is False
            assert out["reminderDefaults"]["accountantPackReminder"] is True

    # Personal presets
    pers = sp.compute_setup_presets(
        {
            "accountType": "PERSONAL",
            "trackGoals": ["HOUSEHOLD", "WARRANTIES"],
            "budgetMode": "AUTO",
            "channels": ["IN_APP", "TELEGRAM"],
            "language": "hinglish",
        }
    )
    assert pers["autopilotSettings"]["safetyLimitInr"] == "10000.00"
    assert pers["enabledFeatures"]["payables"] is False
    assert pers["enabledFeatures"]["warranty"] is True
    assert pers["enabledFeatures"]["subscriptions"] is False
    assert pers["enabledFeatures"]["budgets"] is True
    assert pers["reminderDefaults"]["guidanceLanguage"] == "hinglish"
    assert pers["reminderDefaults"]["guidanceChannel"] == "telegram"

    # Reject unknown fields & bad inputs
    for bad_payload in (
        {"unknownKey": 123},
        {"accountType": "ENTERPRISE"},
        {"accountantEmail": "not-an-email"},
        {"quietHours": {"start": "99:99", "end": "08:00", "timezone": "Asia/Kolkata"}},
        {"billSizeBand": "HUGE"},
        {"setupWizardStep": 99},
    ):
        try:
            sp.validate_setup_payload(bad_payload)
            raise AssertionError(f"Expected ValueError for {bad_payload}")
        except ValueError:
            pass


@mock_aws
def test_setup_endpoints_autosave_resume_legacy_switch_undo_and_privacy(monkeypatch) -> None:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("USER_PREFS_TABLE", "UserPrefs")
    monkeypatch.setenv("AUTOPILOT_AUDIT_TABLE", "AutopilotAudit")
    monkeypatch.setenv("ENABLE_TELEGRAM", "true")
    monkeypatch.setenv("SENDER_EMAIL", "sender@example.com")

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    _setup_tables(ddb)
    prefs_mod = _load_mod("user_prefs_setup_test", USER_PREFS_DIR)
    ap_api_mod = _load_mod("ap_api_setup_test", AUTOPILOT_API_DIR)

    # 1. Legacy user (no setupCompletedAt) is not forced and keeps existing behaviour
    ddb.Table("UserPrefs").put_item(
        Item={
            "userId": "legacy-user",
            "autopilotSettings": {"accountType": "PERSONAL", "safetyLimitInr": "15000.00"},
        }
    )
    leg_res = prefs_mod.lambda_handler(_jwt_event("GET", "/me/setup", "legacy-user"), None)
    assert leg_res["statusCode"] == 200
    leg_body = json.loads(leg_res["body"])
    assert leg_body["setupCompleted"] is False
    assert leg_body["isLegacyUser"] is True

    # Dismiss card up to 3 times
    for expected in (1, 2, 3, 3):
        d_res = prefs_mod.lambda_handler(_jwt_event("POST", "/me/setup/dismiss", "legacy-user", {}), None)
        assert json.loads(d_res["body"])["setupDismissCount"] == expected

    # 2. New user autosaves step by step, refreshes (resumes at step 3), then completes
    s1 = prefs_mod.lambda_handler(
        _jwt_event("PUT", "/me/setup", "user-a", {"accountType": "BUSINESS", "setupWizardStep": 2}),
        None,
    )
    assert s1["statusCode"] == 200
    s2 = prefs_mod.lambda_handler(
        _jwt_event(
            "PUT",
            "/me/setup",
            "user-a",
            {
                "businessType": "KIRANA",
                "shopName": "Sharma Kirana",
                "gstin": "27AABCK7241A1ZY",
                "buysOnCredit": "YES",
                "billSizeBand": "MEDIUM",
                "setupWizardStep": 3,
            },
        ),
        None,
    )
    assert s2["statusCode"] == 200
    assert json.loads(s2["body"])["gstinCheck"]["status"] == "VALID"

    # Refresh -> resumes at step 3 with saved answers
    resumed = json.loads(prefs_mod.lambda_handler(_jwt_event("GET", "/me/setup", "user-a"), None)["body"])
    assert resumed["setupWizardStep"] == 3
    assert resumed["setup"]["shopName"] == "Sharma Kirana"
    assert resumed["setupCompleted"] is False

    # Complete wizard (idempotent)
    comp = prefs_mod.lambda_handler(
        _jwt_event("PUT", "/me/setup", "user-a", {"hasAccountant": True, "accountantEmail": "ca@example.com", "complete": True}),
        None,
    )
    assert comp["statusCode"] == 200
    assert json.loads(comp["body"])["setupCompleted"] is True

    # Unknown field rejected with 400
    bad = prefs_mod.lambda_handler(_jwt_event("PUT", "/me/setup", "user-a", {"hacked": True}), None)
    assert bad["statusCode"] == 400

    # Isolation: user-b cannot see user-a's shopName
    res_b = json.loads(prefs_mod.lambda_handler(_jwt_event("GET", "/me/setup", "user-b"), None)["body"])
    assert res_b["setup"]["shopName"] is None

    # 3. Switch BUSINESS -> PERSONAL (preview then confirm) preserves BUSINESS choices when switching back
    prev = json.loads(
        prefs_mod.lambda_handler(
            _jwt_event("POST", "/me/setup/switch-account-type", "user-a", {"targetAccountType": "PERSONAL", "confirm": False}),
            None,
        )["body"]
    )
    assert prev["preview"]["fromAccountType"] == "BUSINESS"
    assert prev["preview"]["toAccountType"] == "PERSONAL"
    assert len(prev["preview"]["changes"]) >= 1

    sw1 = json.loads(
        prefs_mod.lambda_handler(
            _jwt_event("POST", "/me/setup/switch-account-type", "user-a", {"targetAccountType": "PERSONAL", "confirm": True}),
            None,
        )["body"]
    )
    assert sw1["setup"]["accountType"] == "PERSONAL"
    assert sw1["presets"]["autopilotSettings"]["safetyLimitInr"] == "10000.00"
    switch_audit_id = sw1["auditId"]
    assert switch_audit_id is not None

    # Switch back PERSONAL -> BUSINESS restores Sharma Kirana & MEDIUM band
    sw2 = json.loads(
        prefs_mod.lambda_handler(
            _jwt_event("POST", "/me/setup/switch-account-type", "user-a", {"targetAccountType": "BUSINESS", "confirm": True}),
            None,
        )["body"]
    )
    assert sw2["setup"]["shopName"] == "Sharma Kirana"
    assert sw2["presets"]["autopilotSettings"]["safetyLimitInr"] == "100000.00"

    # One-tap Undo restores previous state before sw2
    undo_res = ap_api_mod.lambda_handler(
        {"rawPath": f"/autopilot/undo/{sw2['auditId']}", "pathParameters": {"auditId": sw2["auditId"]}, "requestContext": {"http": {"method": "POST"}, "authorizer": {"jwt": {"claims": {"sub": "user-a"}}}}},
        None,
        ddb_resource=ddb,
    )
    assert undo_res["statusCode"] == 200
    after_undo = json.loads(prefs_mod.lambda_handler(_jwt_event("GET", "/me/setup", "user-a"), None)["body"])
    assert after_undo["setup"]["accountType"] == "PERSONAL"

    # 4. Privacy export includes shopName, gstin, accountantEmail in UserPrefs
    from db import export_user_table_items

    exported_prefs = export_user_table_items("UserPrefs", "user-a")
    assert len(exported_prefs) == 1
    assert exported_prefs[0]["savedSetupProfiles"]["BUSINESS"]["shopName"] == "Sharma Kirana"
    assert exported_prefs[0]["savedSetupProfiles"]["BUSINESS"]["accountantEmail"] == "ca@example.com"

    # 5. Skip flow applies safe defaults for chosen type (or PERSONAL)
    skip_res = json.loads(
        prefs_mod.lambda_handler(_jwt_event("PUT", "/me/setup", "user-skip", {"skip": True}), None)["body"]
    )
    assert skip_res["setupCompleted"] is True
    assert skip_res["setup"]["accountType"] == "PERSONAL"

    # 6. Telegram /settings command returns summary + My setup link
    monkeypatch.setenv("TELEGRAM_LINKS_TABLE", "TelegramLinks")
    ddb.Table("TelegramLinks").put_item(Item={"chatId": "12345", "userId": "user-a"})
    tg_mod = _load_mod("tg_setup_test", TG_WEBHOOK_DIR)
    tg_reply = tg_mod._handle_command("/settings", "12345", ddb_resource=ddb)
    assert tg_reply is not None
    assert "My Setup" in tg_reply
    assert "page=settings" in tg_reply
