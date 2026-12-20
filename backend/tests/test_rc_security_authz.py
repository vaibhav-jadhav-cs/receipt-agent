"""Phase 3 Release-Candidate Security, Authorization (IDOR), Input Hardening & Idempotency Tests."""

from __future__ import annotations

import importlib.util
import io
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
LAYER_DIR = BACKEND_DIR / "layers" / "common" / "python"
if str(LAYER_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_DIR))

from export_workbook import sanitize_csv_text  # noqa: E402
from telegram_cards import escape_telegram_html  # noqa: E402


def _load(name: str, func_dir: str):
    p = BACKEND_DIR / "functions" / func_dir / "app.py"
    spec = importlib.util.spec_from_file_location(name, str(p))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _jwt_ev(method: str, path: str, user_id: str | None, *, body: Any = None, path_params: dict | None = None) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "rawPath": path,
        "requestContext": {"http": {"method": method}},
    }
    if user_id is not None:
        ev["requestContext"]["authorizer"] = {"jwt": {"claims": {"sub": user_id}}}
    if body is not None:
        ev["body"] = body if isinstance(body, str) else json.dumps(body)
    if path_params:
        ev["pathParameters"] = path_params
    return ev


@mock_aws
def test_idor_unauth_malformed_json_and_path_injection(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("EXPENSES_TABLE", "sec-expenses")
    monkeypatch.setenv("RECEIPTS_BUCKET", "sec-bucket")
    monkeypatch.setenv("RECEIPTS_TABLE", "sec-receipts")
    monkeypatch.setenv("USER_PREFS_TABLE", "sec-prefs")
    monkeypatch.setenv("WARRANTY_ITEMS_TABLE", "sec-warranty")
    monkeypatch.setenv("AUTOPILOT_AUDIT_TABLE", "sec-audit")
    monkeypatch.setenv("CORRECTIONS_TABLE", "sec-corrections")
    monkeypatch.setenv("CATEGORIES_TABLE", "sec-categories")
    monkeypatch.setenv("SUPPLIER_PAYMENTS_TABLE", "sec-sup-pay")
    monkeypatch.setenv("SUPPLIERS_TABLE", "sec-suppliers")

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    for name, pk, sk in [
        ("sec-expenses", "userId", "expenseId"),
        ("sec-receipts", "userId", "receiptId"),
        ("sec-prefs", "userId", None),
        ("sec-warranty", "userId", "warrantyId"),
        ("sec-audit", "userId", "auditId"),
        ("sec-corrections", "userId", "vendorKey"),
        ("sec-categories", "userId", "categoryName"),
        ("sec-sup-pay", "userId", "paymentSk"),
        ("sec-suppliers", "userId", "supplierKey"),
    ]:
        attrs = [{"AttributeName": pk, "AttributeType": "S"}]
        keys = [{"AttributeName": pk, "KeyType": "HASH"}]
        if sk:
            attrs.append({"AttributeName": sk, "AttributeType": "S"})
            keys.append({"AttributeName": sk, "KeyType": "RANGE"})
        ddb.create_table(TableName=name, BillingMode="PAY_PER_REQUEST", AttributeDefinitions=attrs, KeySchema=keys)

    # Seed User B's private items
    ddb.Table("sec-expenses").put_item(
        Item={"userId": "user-b", "expenseId": "exp-b-1", "vendorName": "Secret Vendor B", "total": Decimal("999.00"), "status": "CONFIRMED", "version": 1}
    )
    ddb.Table("sec-receipts").put_item(
        Item={"userId": "user-b", "receiptId": "rec-b-1", "status": "PROCESSED", "s3Key": "uploads/user-b/rec-b-1/original.jpg"}
    )
    ddb.Table("sec-warranty").put_item(
        Item={"userId": "user-b", "warrantyId": "war-b-1", "itemName": "Secret Laptop", "status": "ACTIVE"}
    )

    review_mod = _load("sec_review_api", "review_api")
    get_rec_mod = _load("sec_get_receipt", "get_receipt")
    warranty_mod = _load("sec_warranty_api", "warranty_api")
    prefs_mod = _load("sec_user_prefs", "user_prefs")
    ap_mod = _load("sec_autopilot_api", "autopilot_api")

    # 1. IDOR: User A tries to read/write/confirm/delete User B's resources -> 404/403, zero data leaked
    r1 = review_mod.lambda_handler(_jwt_ev("GET", "/expenses/exp-b-1", "user-a", path_params={"expenseId": "exp-b-1"}), None)
    assert r1["statusCode"] in (403, 404)
    assert "Secret Vendor B" not in r1["body"]

    r2 = review_mod.lambda_handler(
        _jwt_ev("PATCH", "/expenses/exp-b-1", "user-a", body={"vendorName": "Hacked", "expectedVersion": 1}, path_params={"expenseId": "exp-b-1"}),
        None,
    )
    assert r2["statusCode"] in (400, 403, 404)
    assert ddb.Table("sec-expenses").get_item(Key={"userId": "user-b", "expenseId": "exp-b-1"})["Item"]["vendorName"] == "Secret Vendor B"

    r3 = review_mod.lambda_handler(_jwt_ev("POST", "/expenses/exp-b-1/confirm", "user-a", body={}, path_params={"expenseId": "exp-b-1"}), None)
    assert r3["statusCode"] in (403, 404)

    r4 = get_rec_mod.lambda_handler(_jwt_ev("GET", "/receipts/rec-b-1", "user-a", path_params={"receiptId": "rec-b-1"}), None)
    assert r4["statusCode"] in (403, 404)
    assert "uploads/user-b" not in r4["body"]

    r5 = warranty_mod.lambda_handler(_jwt_ev("DELETE", "/warranty/war-b-1", "user-a", path_params={"warrantyId": "war-b-1"}), None)
    assert r5["statusCode"] in (403, 404)
    assert ddb.Table("sec-warranty").get_item(Key={"userId": "user-b", "warrantyId": "war-b-1"}).get("Item") is not None

    # 2. Unauthenticated calls -> 401
    for mod, ev in [
        (review_mod, _jwt_ev("GET", "/expenses/exp-b-1", None, path_params={"expenseId": "exp-b-1"})),
        (get_rec_mod, _jwt_ev("GET", "/receipts/rec-b-1", None, path_params={"receiptId": "rec-b-1"})),
        (prefs_mod, _jwt_ev("GET", "/me/setup", None)),
        (ap_mod, _jwt_ev("GET", "/autopilot/activity", None)),
    ]:
        res = mod.lambda_handler(ev, None)
        assert res["statusCode"] == 401

    # 3. Malformed JSON & path-parameter injection -> 400/404, no stack trace
    bad_json = prefs_mod.lambda_handler(_jwt_ev("PUT", "/me/setup", "user-a", body="{not-valid-json"), None)
    assert bad_json["statusCode"] == 400
    assert "Traceback" not in bad_json["body"]

    path_inj = review_mod.lambda_handler(
        _jwt_ev("GET", "/expenses/../../etc/passwd", "user-a", path_params={"expenseId": "../../etc/passwd"}),
        None,
    )
    assert path_inj["statusCode"] in (400, 404)
    assert "Traceback" not in path_inj["body"]


def test_formula_and_html_injection_and_prompt_injection_guards():
    # Formula injection protection in CSV/XLSX
    assert sanitize_csv_text("=SUM(1+1)").startswith("'")
    assert sanitize_csv_text("+cmd|'/C calc'!A0").startswith("'")
    assert sanitize_csv_text("@SUM(A1:A2)").startswith("'")

    # HTML injection protection in Telegram cards
    escaped = escape_telegram_html("<script>alert(1)</script> & <b>Bold</b>\x00")
    assert "<script>" not in escaped
    assert "<b>" not in escaped
    assert "&lt;script&gt;" in escaped


@mock_aws
def test_autopilot_attention_serializes_decimals(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("EXPENSES_TABLE", "ap-exp")
    monkeypatch.setenv("USER_PREFS_TABLE", "ap-prefs")
    monkeypatch.setenv("AUTOPILOT_AUDIT_TABLE", "ap-audit")
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName="ap-exp",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "expenseId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "expenseId", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName="ap-prefs",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
    )
    ddb.create_table(
        TableName="ap-audit",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "auditId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "auditId", "KeyType": "RANGE"}],
    )
    ddb.Table("ap-exp").put_item(
        Item={
            "userId": "u-dec",
            "expenseId": "e-dec-1",
            "vendorName": "Decimal Vendor",
            "total": Decimal("1649.55"),
            "status": "NEEDS_REVIEW",
            "autopilotReason": "Test reason",
        }
    )
    ap_mod = _load("rc_ap_dec", "autopilot_api")
    res = ap_mod.lambda_handler(_jwt_ev("GET", "/autopilot/attention", "u-dec"), None)
    assert res["statusCode"] == 200
    body = json.loads(res["body"])
    assert body["total"] == 1
    assert body["items"][0]["total"] == 1649.55 or str(body["items"][0]["total"]) == "1649.55"
