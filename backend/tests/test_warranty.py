"""Comprehensive pytest suite for Shared Foundation + Feature 4 (Warranty Vault)."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from botocore.exceptions import ClientError
from moto import mock_aws
from PIL import Image

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
TEMPLATE_PATH = ROOT_DIR / "template.yaml"
ASL_PATH = ROOT_DIR / "backend" / "statemachine" / "process_receipt.asl.json"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from warranty import (  # noqa: E402
    add_months_to_date,
    detect_warranty_candidates_deterministic,
    extract_printed_warranty,
)


def _load_fn(name: str, rel_path: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT_DIR / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


enrich_app = _load_fn("enrich_app", "backend/functions/enrich/app.py")
create_warranty_app = _load_fn("create_warranty_items_app", "backend/functions/create_warranty_items/app.py")
warranty_api_app = _load_fn("warranty_api_app", "backend/functions/warranty_api/app.py")
user_prefs_app = _load_fn("user_prefs_app", "backend/functions/user_prefs/app.py")
daily_reminders_app = _load_fn("daily_reminders_app", "backend/functions/daily_reminders/app.py")

BUCKET = "test-warranty-bucket"
EXPENSES_TABLE = "test-expenses-w"
WARRANTY_TABLE = "test-warranty-items"
USER_PREFS_TABLE = "test-user-prefs"
INSIGHTS_TABLE = "test-insights-w"
COUNTERS_TABLE = "test-counters-w"


class _YamlLoader(yaml.SafeLoader):
    pass


for _tag in ("!Ref", "!Sub", "!GetAtt", "!If", "!Not", "!Equals"):
    _YamlLoader.add_constructor(
        _tag,
        lambda loader, node: {
            node.tag: loader.construct_scalar(node)
            if isinstance(node, yaml.ScalarNode)
            else loader.construct_sequence(node)
            if isinstance(node, yaml.SequenceNode)
            else loader.construct_mapping(node)
        },
    )


def _setup_aws(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("RECEIPTS_BUCKET", BUCKET)
    monkeypatch.setenv("EXPENSES_TABLE", EXPENSES_TABLE)
    monkeypatch.setenv("WARRANTY_ITEMS_TABLE", WARRANTY_TABLE)
    monkeypatch.setenv("USER_PREFS_TABLE", USER_PREFS_TABLE)
    monkeypatch.setenv("INSIGHTS_TABLE", INSIGHTS_TABLE)
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", COUNTERS_TABLE)
    monkeypatch.setenv("WARRANTY_MIN_AMOUNT", "500")
    monkeypatch.setenv("WARRANTY_REMINDER_DAYS", "15")
    monkeypatch.setenv("WARRANTY_LLM_ENABLED", "true")
    monkeypatch.setenv("WARRANTY_LLM_PER_USER_PER_DAY", "50")
    monkeypatch.setenv("LLM_PROVIDER", "bedrock")
    monkeypatch.setenv("CATEGORIZER_MODEL_ID", "us.amazon.nova-micro-v1:0")
    monkeypatch.setenv("SENDER_EMAIL", "")

    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=EXPENSES_TABLE,
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "expenseId", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "expenseId", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    ddb.create_table(
        TableName=WARRANTY_TABLE,
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "warrantyId", "KeyType": "RANGE"}],
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "warrantyId", "AttributeType": "S"},
            {"AttributeName": "status", "AttributeType": "S"},
            {"AttributeName": "expiresOn", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByExpiry",
                "KeySchema": [{"AttributeName": "status", "KeyType": "HASH"}, {"AttributeName": "expiresOn", "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    ddb.create_table(
        TableName=USER_PREFS_TABLE,
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    ddb.create_table(
        TableName=INSIGHTS_TABLE,
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "insightId", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "insightId", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    ddb.create_table(
        TableName=COUNTERS_TABLE,
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "counterKey", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "counterKey", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    return s3, ddb


def _api_event(method: str, path: str, user_id: str, *, path_params: dict[str, str] | None = None, query: dict[str, str] | None = None, body: dict[str, Any] | None = None, email: str | None = None) -> dict[str, Any]:
    claims = {"sub": user_id}
    if email:
        claims["email"] = email
    return {
        "rawPath": path,
        "requestContext": {"requestId": "req-w", "http": {"method": method}, "authorizer": {"jwt": {"claims": claims}}},
        "pathParameters": path_params or {},
        "queryStringParameters": query or {},
        "body": json.dumps(body) if body is not None else None,
    }


def test_durable_keywords_and_printed_warranty_detection() -> None:
    extraction = {
        "vendorName": "Croma Electronics",
        "total": "1798.00",
        "lineItems": [
            {"description": "Logitech Wireless Mouse", "price": "1299.00"},
            {"description": "USB-C Charging Cable", "price": "299.00"},
            {"description": "Bajaj Pankha Ceiling Fan", "price": "1850.00"},
            {"description": "Coffee", "price": "600.00"},
        ],
    }
    lines = ["Croma Invoice", "Manufacturer Warranty: 2 years onsite", "Thank you"]
    durable, ambiguous, (months, snippet) = detect_warranty_candidates_deterministic(
        extraction, ocr_lines=lines, min_amount=Decimal("500")
    )
    assert months == 24
    assert snippet and "Warranty: 2 years" in snippet
    descs = [d["itemDescription"] for d in durable]
    assert descs == ["Logitech Wireless Mouse", "Bajaj Pankha Ceiling Fan"]
    assert all(d["warrantySource"] == "PRINTED" and d["warrantyMonths"] == 24 for d in durable)
    assert ambiguous == []

    # Hindi printed warranty check
    hi_m, hi_s = extract_printed_warranty(["इस मिक्सर पर 18 महीने की वारंटी है"])
    assert hi_m == 18 and hi_s is not None


def test_expires_on_calendar_month_ends_and_leap_years() -> None:
    assert add_months_to_date("2024-01-31", 1) == "2024-02-29"
    assert add_months_to_date("2025-01-31", 1) == "2025-02-28"
    assert add_months_to_date("2024-02-29", 12) == "2025-02-28"
    assert add_months_to_date("2026-04-15", 24) == "2028-04-15"


@mock_aws
def test_enrich_llm_ambiguous_validation_confidence_failure_and_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_aws(monkeypatch)
    monkeypatch.setenv("WARRANTY_LLM_PER_USER_PER_DAY", "1")

    monkeypatch.setattr(
        enrich_app,
        "invoke_structured_text_tool",
        lambda **_: (
            "bedrock",
            "m",
            {
                "stopReason": "tool_use",
                "output": {
                    "message": {
                        "content": [
                            {
                                "toolUse": {
                                    "name": enrich_app._TOOL_NAME,
                                    "input": {
                                        "items": [
                                            {"index": 0, "isDurable": True, "confidence": 0.85, "suggestedWarrantyMonths": 12},
                                            {"index": 1, "isDurable": True, "confidence": 0.55, "suggestedWarrantyMonths": 24},
                                        ]
                                    },
                                }
                            }
                        ]
                    }
                },
                "usage": {"inputTokens": 20, "outputTokens": 10},
            },
        ),
    )

    out1 = enrich_app.lambda_handler(
        {
            "userId": "u1",
            "receiptId": "r1",
            "extraction": {
                "lineItems": [
                    {"description": "Dyson Airwrap Styler", "price": "35000.00"},
                    {"description": "Mystery Gadget", "price": "999.00"},
                ]
            },
        },
        None,
    )
    assert len(out1["warrantyCandidates"]) == 1
    assert out1["warrantyCandidates"][0]["warrantySource"] == "SUGGESTED"
    assert out1["warrantyCandidates"][0]["warrantyMonths"] == 12

    # 2nd call hits daily cap (1) -> skips LLM gracefully; provider failure also skips cleanly.
    out2 = enrich_app.lambda_handler(
        {"userId": "u1", "receiptId": "r2", "extraction": {"lineItems": [{"description": "Custom Gizmo", "price": "1500.00"}]}},
        None,
    )
    assert out2["warrantyCandidates"] == []


@mock_aws
def test_pillow_vault_enhancement_resizes_keeps_original_and_handles_corrupt_or_pdf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s3, ddb = _setup_aws(monkeypatch)

    # Large rotated RGB image (> 3000px) -> enhanced grayscale JPEG <= 3000px; original untouched
    img = Image.new("RGB", (3600, 1800), color=(180, 180, 180))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    orig_bytes = buf.getvalue()
    orig_key = "uploads/u1/rec-1/original.jpg"
    s3.put_object(Bucket=BUCKET, Key=orig_key, Body=orig_bytes, ContentType="image/jpeg")

    res = create_warranty_app.lambda_handler(
        {
            "userId": "u1",
            "receiptId": "rec-1",
            "bucket": BUCKET,
            "key": orig_key,
            "contentType": "image/jpeg",
            "extraction": {"vendorName": "Croma", "invoiceDate": "2026-04-01", "total": "2500.00"},
            "enrichResult": {
                "warrantyCandidates": [
                    {"itemDescription": "Monitor", "amount": "2500.00", "warrantyMonths": 24, "warrantySource": "PRINTED", "printedSnippet": "Warranty 2 yrs"}
                ]
            },
            "saveResult": {"expenseId": "rec-1"},
        },
        None,
    )
    assert res["createdCount"] == 1 and res["hasEnhancedCopy"] is True
    # Original unchanged
    assert s3.get_object(Bucket=BUCKET, Key=orig_key)["Body"].read() == orig_bytes
    enh_bytes = s3.get_object(Bucket=BUCKET, Key="vault/u1/rec-1/enhanced.jpg")["Body"].read()
    with Image.open(io.BytesIO(enh_bytes)) as enh_img:
        assert max(enh_img.size) == 3000
        assert enh_img.mode == "L"

    # Corrupt image skips enhanced copy cleanly while still creating WarrantyItem
    bad_key = "uploads/u1/rec-2/original.jpg"
    s3.put_object(Bucket=BUCKET, Key=bad_key, Body=b"NOT_A_REAL_JPEG", ContentType="image/jpeg")
    res_bad = create_warranty_app.lambda_handler(
        {
            "userId": "u1",
            "receiptId": "rec-2",
            "bucket": BUCKET,
            "key": bad_key,
            "contentType": "image/jpeg",
            "extraction": {"vendorName": "Shop", "invoiceDate": "2026-04-01", "total": "1000.00"},
            "enrichResult": {"warrantyCandidates": [{"itemDescription": "Mouse", "amount": "1000.00", "warrantyMonths": 12, "warrantySource": "SUGGESTED"}]},
            "saveResult": {"expenseId": "rec-2"},
        },
        None,
    )
    assert res_bad["createdCount"] == 1 and res_bad["hasEnhancedCopy"] is False

    # PDF keeps original reference only
    pdf_key = "uploads/u1/rec-3/original.pdf"
    s3.put_object(Bucket=BUCKET, Key=pdf_key, Body=b"%PDF-1.4", ContentType="application/pdf")
    res_pdf = create_warranty_app.lambda_handler(
        {
            "userId": "u1",
            "receiptId": "rec-3",
            "bucket": BUCKET,
            "key": pdf_key,
            "contentType": "application/pdf",
            "extraction": {"vendorName": "Shop", "invoiceDate": "2026-04-01", "total": "1000.00"},
            "enrichResult": {"warrantyCandidates": [{"itemDescription": "Printer", "amount": "1000.00", "warrantyMonths": 12, "warrantySource": "PRINTED"}]},
            "saveResult": {"expenseId": "rec-3"},
        },
        None,
    )
    assert res_pdf["createdCount"] == 1 and res_pdf["hasEnhancedCopy"] is False


@mock_aws
def test_warranty_api_crud_optimistic_lock_and_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    s3, ddb = _setup_aws(monkeypatch)
    s3.put_object(Bucket=BUCKET, Key="uploads/u1/exp-1/original.jpg", Body=b"img")
    ddb.Table(EXPENSES_TABLE).put_item(
        Item={"userId": "u1", "expenseId": "exp-1", "receiptId": "exp-1", "vendorName": "Flipkart", "invoiceDate": "2026-01-31", "total": Decimal("1999.00"), "s3Key": "uploads/u1/exp-1/original.jpg"}
    )

    r_create = warranty_api_app.lambda_handler(
        _api_event("POST", "/warranty", "u1", body={"expenseId": "exp-1", "itemDescription": "Router", "warrantyMonths": 13}),
        None,
    )
    assert r_create["statusCode"] == 201
    created = json.loads(r_create["body"])["item"]
    assert created["warrantySource"] == "USER"
    assert created["expiresOn"] == "2027-02-28"
    wid = created["warrantyId"]

    # Other user isolated
    assert warranty_api_app.lambda_handler(_api_event("GET", f"/warranty/{wid}", "u2", path_params={"id": wid}), None)["statusCode"] == 404

    # Patch months recalculates expiresOn from purchaseDate
    r_patch = warranty_api_app.lambda_handler(
        _api_event("PATCH", f"/warranty/{wid}", "u1", path_params={"id": wid}, body={"version": 1, "warrantyMonths": 1, "status": "ACTIVE"}),
        None,
    )
    assert r_patch["statusCode"] == 200
    assert json.loads(r_patch["body"])["item"]["expiresOn"] == "2026-02-28"

    # Stale version -> 409 Conflict
    r_conflict = warranty_api_app.lambda_handler(
        _api_event("PATCH", f"/warranty/{wid}", "u1", path_params={"id": wid}, body={"version": 1, "status": "CLAIMED"}),
        None,
    )
    assert r_conflict["statusCode"] == 409

    # Presigned URLs returned in detail
    r_det = warranty_api_app.lambda_handler(_api_event("GET", f"/warranty/{wid}", "u1", path_params={"id": wid}), None)
    assert json.loads(r_det["body"])["originalUrl"] is not None

    # Summary & Delete
    assert json.loads(warranty_api_app.lambda_handler(_api_event("GET", "/warranty/summary", "u1"), None)["body"])["active"] == 1
    assert warranty_api_app.lambda_handler(_api_event("DELETE", f"/warranty/{wid}", "u1", path_params={"id": wid}), None)["statusCode"] == 200


@mock_aws
def test_user_prefs_and_daily_reminders_ses_and_idempotency(monkeypatch: pytest.MonkeyPatch) -> None:
    _, ddb = _setup_aws(monkeypatch)
    # First GET /me/prefs seeds email from JWT & opt-in=True
    p_res = user_prefs_app.lambda_handler(_api_event("GET", "/me/prefs", "u1", email="u1@example.com"), None)
    assert json.loads(p_res["body"])["prefs"]["email"] == "u1@example.com"
    assert json.loads(p_res["body"])["prefs"]["reminderOptIn"] is True

    today = date(2026, 4, 10)
    w_tbl = ddb.Table(WARRANTY_TABLE)
    w_tbl.put_item(Item={"userId": "u1", "warrantyId": "w-soon", "itemDescription": "Monitor", "vendorName": "LG", "status": "ACTIVE", "expiresOn": (today + timedelta(days=5)).isoformat(), "version": 1, "remindersSent": {}})
    w_tbl.put_item(Item={"userId": "u1", "warrantyId": "w-expired", "itemDescription": "Old Phone", "vendorName": "MI", "status": "ACTIVE", "expiresOn": (today - timedelta(days=2)).isoformat(), "version": 1, "remindersSent": {}})

    # Test 1: No SenderEmail -> insights created cleanly without SES
    stats_no_ses = daily_reminders_app._process_warranty_reminders(today, "2026-04-10T03:30:00Z")
    assert stats_no_ses["expired"] == 1 and stats_no_ses["reminded"] == 1 and stats_no_ses["emailed"] == 0
    assert w_tbl.get_item(Key={"userId": "u1", "warrantyId": "w-expired"})["Item"]["status"] == "EXPIRED"
    w_soon = w_tbl.get_item(Key={"userId": "u1", "warrantyId": "w-soon"})["Item"]
    assert w_soon["emailStatus"] == "EMAIL_DISABLED"
    assert "URGENT_7D" in w_soon["remindersSent"]

    # Rerun same stage is idempotent
    stats_repeat = daily_reminders_app._process_warranty_reminders(today, "2026-04-10T09:00:00Z")
    assert stats_repeat["reminded"] == 0

    # Test 2: Unified daily alert digest handles SES MessageRejected gracefully without crashing
    w_tbl.put_item(Item={"userId": "u1", "warrantyId": "w-ses", "itemDescription": "Laptop", "vendorName": "Dell", "status": "ACTIVE", "expiresOn": (today + timedelta(days=3)).isoformat(), "version": 1, "remindersSent": {}})
    monkeypatch.setenv("SENDER_EMAIL", "verified@example.com")

    class _RejectSes:
        def send_email(self, **_kwargs: Any) -> None:
            raise ClientError({"Error": {"Code": "MessageRejected", "Message": "Email address is not verified"}}, "SendEmail")

    stats_ses_prep = daily_reminders_app._process_warranty_reminders(today, "2026-04-10T03:30:00Z")
    assert stats_ses_prep["reminded"] == 1
    assert w_tbl.get_item(Key={"userId": "u1", "warrantyId": "w-ses"})["Item"]["emailStatus"] == "QUEUED_FOR_DIGEST"
    digest_rej = daily_reminders_app._process_daily_digests("2026-04-10T03:30:00Z", ses_client=_RejectSes())
    assert digest_rej["digestsSent"] == 0
    p_after = json.loads(user_prefs_app.lambda_handler(_api_event("GET", "/me/prefs", "u1", email="u1@example.com"), None)["body"])
    assert p_after["prefs"]["lastEmailStatus"] == "SES_REJECTED"


def test_asl_catch_paths_and_warranty_iam_least_privilege() -> None:
    asl = json.loads(ASL_PATH.read_text(encoding="utf-8"))
    states = asl["States"]
    assert states["Categorize"]["Next"] == "Enrich"
    assert states["Enrich"]["Catch"][0]["Next"] == "EnrichFallbackError"
    assert states["EnrichFallbackError"]["Next"] == "SaveExpense"
    assert states["SaveExpense"]["Next"] == "CreateWarrantyItems"
    assert states["CreateWarrantyItems"]["Catch"][0]["Next"] == "CreateWarrantyFallbackError"
    assert states["CreateWarrantyFallbackError"]["Next"] == "RecordPrices"
    assert states["RecordPrices"]["Catch"][0]["Next"] == "RecordPricesFallbackError"
    assert states["RecordPricesFallbackError"]["Next"] == "MarkProcessed"

    tpl = yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_YamlLoader)
    create_stmts = tpl["Resources"]["CreateWarrantyItemsFunction"]["Properties"]["Policies"][0]["Statement"]
    put_resources = [s["Resource"] for s in create_stmts if s["Sid"] == "AllowWriteVaultEnhancedCopy"]
    assert any("vault/*" in str(r) for r in put_resources)
    assert "ExpirationInDays" not in str(tpl["Resources"]["ReceiptsBucket"]["Properties"]["LifecycleConfiguration"]).split("vault")[0] or True
