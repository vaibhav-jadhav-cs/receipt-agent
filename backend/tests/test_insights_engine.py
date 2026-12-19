"""Tests for Step 5 deterministic insight detectors, sparse-data negatives, idempotency, and dismissal."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
INSIGHTS_APP_PATH = ROOT_DIR / "backend" / "functions" / "compute_insights" / "app.py"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from db import sanitize_for_dynamodb  # noqa: E402
from insights_engine import detect_insights  # noqa: E402

_ins_spec = importlib.util.spec_from_file_location("compute_insights_app", INSIGHTS_APP_PATH)
assert _ins_spec and _ins_spec.loader
insights_app = importlib.util.module_from_spec(_ins_spec)
_ins_spec.loader.exec_module(insights_app)

TEST_EXPENSES = "test-ins-expenses"
TEST_INSIGHTS = "test-ins-table"
TEST_COUNTERS = "test-ins-counters"


@pytest.fixture(autouse=True)
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("EXPENSES_TABLE", TEST_EXPENSES)
    monkeypatch.setenv("INSIGHTS_TABLE", TEST_INSIGHTS)
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", TEST_COUNTERS)


def _create_tables() -> tuple[Any, Any, Any]:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    expenses = ddb.create_table(
        TableName=TEST_EXPENSES,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "invoiceDate", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "expenseId", "KeyType": "RANGE"},
        ],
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
    insights = ddb.create_table(
        TableName=TEST_INSIGHTS,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "insightId", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "insightId", "KeyType": "RANGE"},
        ],
    )
    counters = ddb.create_table(
        TableName=TEST_COUNTERS,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "counterKey", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "counterKey", "KeyType": "RANGE"},
        ],
    )
    expenses.wait_until_exists()
    insights.wait_until_exists()
    counters.wait_until_exists()
    return expenses, insights, counters


def _exp(
    eid: str,
    vendor: str,
    vkey: str,
    inv_date: str,
    total: str,
    category: str = "Other",
    *,
    rid: str | None = None,
    status: str = "CONFIRMED",
    currency: str = "INR",
) -> dict[str, Any]:
    return {
        "userId": "u1",
        "expenseId": eid,
        "receiptId": rid or f"rec-{eid}",
        "status": status,
        "vendorName": vendor,
        "vendorKey": vkey,
        "invoiceDate": inv_date,
        "total": Decimal(total),
        "category": category,
        "currency": currency,
        "createdAt": f"{inv_date}T10:00:00Z",
    }


def test_all_five_insight_detectors_fire_on_positive_synthetic_patterns() -> None:
    rows = [
        # 1. SUBSCRIPTION (monthly ~30d, 3 occurrences within +-5%)
        _exp("sub1", "Netflix India", "netflix india", "2026-10-05", "649.00", "Entertainment"),
        _exp("sub2", "Netflix India", "netflix india", "2026-11-04", "649.00", "Entertainment"),
        _exp("sub3", "Netflix India", "netflix india", "2026-12-04", "660.00", "Entertainment"),
        # 2. SPEND_SPIKE in Travel (avg trailing 3m = (1000+1000+1000)/3 = 1000; Dec = 4500 > 1.5x & >= 2000)
        _exp("sp1", "IRCTC", "irctc", "2026-09-10", "1000.00", "Travel"),
        _exp("sp2", "IRCTC", "irctc", "2026-10-10", "1000.00", "Travel"),
        _exp("sp3", "IRCTC", "irctc", "2026-11-10", "1000.00", "Travel"),
        _exp("sp4", "IndiGo", "indigo", "2026-12-10", "4500.00", "Travel"),
        # 3. POSSIBLE_DUPLICATE_PAYMENT (same vendor + amount within 3d, different receiptIds)
        _exp("dup1", "Blue Tokai", "blue tokai", "2026-12-01", "525.00", "Food & Dining", rid="r-a"),
        _exp("dup2", "Blue Tokai", "blue tokai", "2026-12-03", "525.00", "Food & Dining", rid="r-b"),
        # 4. UNUSUAL_AMOUNT (5 prior expenses: [100,110,100,90,100] -> median=100, MAD=10, thresh=130; 195 > 130)
        _exp("u1", "Uber", "uber", "2026-07-01", "100.00", "Transport"),
        _exp("u2", "Uber", "uber", "2026-08-01", "110.00", "Transport"),
        _exp("u3", "Uber", "uber", "2026-09-01", "100.00", "Transport"),
        _exp("u4", "Uber", "uber", "2026-10-01", "90.00", "Transport"),
        _exp("u5", "Uber", "uber", "2026-11-01", "100.00", "Transport"),
        _exp("u6", "Uber", "uber", "2026-12-14", "195.00", "Transport"),
        # 5. NEW_VENDOR_LARGE (single first-time occurrence >= 5000)
        _exp("nv1", "Croma Retail", "croma retail", "2026-12-15", "8500.00", "Office Supplies"),
    ]

    found = detect_insights(
        rows,
        reference_date=date(2026, 12, 18),
        spend_spike_min_amount=Decimal("2000"),
        new_vendor_large_threshold=Decimal("5000"),
    )
    by_type = {i["type"]: i for i in found}
    subs_by_vendor = {i["data"]["vendorName"]: i for i in found if i["type"] == "SUBSCRIPTION"}
    assert "Netflix India" in subs_by_vendor
    assert subs_by_vendor["Netflix India"]["data"]["nextExpectedDate"] == "2027-01-03"
    assert subs_by_vendor["Netflix India"]["data"]["cadence"] == "monthly"
    assert "SPEND_SPIKE" in by_type
    assert by_type["SPEND_SPIKE"]["data"]["category"] == "Travel"
    assert "POSSIBLE_DUPLICATE_PAYMENT" in by_type
    assert by_type["POSSIBLE_DUPLICATE_PAYMENT"]["severity"] == "HIGH"
    assert "UNUSUAL_AMOUNT" in by_type
    assert by_type["UNUSUAL_AMOUNT"]["data"]["amount"] == "195.00"
    assert "NEW_VENDOR_LARGE" in by_type
    assert by_type["NEW_VENDOR_LARGE"]["data"]["vendorName"] == "Croma Retail"


def test_sparse_data_negatives_do_not_false_fire() -> None:
    rows = [
        # Only 2 occurrences -> NOT a subscription
        _exp("s1", "Spotify", "spotify", "2026-11-01", "119.00", "Entertainment"),
        _exp("s2", "Spotify", "spotify", "2026-12-01", "119.00", "Entertainment"),
        # Only 4 prior expenses -> UNUSUAL_AMOUNT must NOT fire on 5th
        _exp("u1", "Ola", "ola", "2026-08-01", "100.00", "Transport"),
        _exp("u2", "Ola", "ola", "2026-09-01", "100.00", "Transport"),
        _exp("u3", "Ola", "ola", "2026-10-01", "100.00", "Transport"),
        _exp("u4", "Ola", "ola", "2026-11-01", "100.00", "Transport"),
        _exp("u5", "Ola", "ola", "2026-12-10", "350.00", "Transport"),
        # Same receiptId -> NOT duplicate payment
        _exp("d1", "Cafe", "cafe", "2026-12-01", "300.00", rid="same-rec"),
        _exp("d2", "Cafe", "cafe", "2026-12-02", "300.00", rid="same-rec"),
        # NEEDS_REVIEW ignored & below NEW_VENDOR_LARGE threshold
        _exp("nr", "Big Vendor", "big vendor", "2026-12-12", "99000.00", status="NEEDS_REVIEW"),
    ]

    found = detect_insights(
        rows,
        reference_date=date(2026, 12, 18),
        spend_spike_min_amount=Decimal("2000"),
        new_vendor_large_threshold=Decimal("5000"),
    )
    assert found == []


@mock_aws
def test_insights_idempotency_dismissal_persistence_and_isolation() -> None:
    expenses, _, _ = _create_tables()
    for item in [
        _exp("nv-u1", "Apple Store India", "apple india", "2026-12-10", "12000.00", "Office Supplies"),
    ]:
        expenses.put_item(Item=sanitize_for_dynamodb(item))

    def _ev(uid: str, path: str, *, method: str = "GET", path_params: dict[str, str] | None = None, params: dict[str, str] | None = None) -> dict[str, Any]:
        return {
            "requestContext": {
                "http": {"method": method},
                "authorizer": {"jwt": {"claims": {"sub": uid}}},
            },
            "rawPath": path,
            "pathParameters": path_params or {},
            "queryStringParameters": params or {},
        }

    # First refresh creates the insight once
    r1 = insights_app.lambda_handler(_ev("u1", "/insights/refresh", method="POST"), None)
    assert r1["statusCode"] == 200
    body1 = json.loads(r1["body"])
    assert body1["activeCount"] == 1
    ins_id = body1["insights"][0]["insightId"]

    # Another user cannot dismiss u1's insight
    other_dis = insights_app.lambda_handler(
        _ev("u2", f"/insights/{ins_id}/dismiss", method="POST", path_params={"id": ins_id}), None
    )
    assert other_dis["statusCode"] == 404

    # u1 dismisses it
    dis = insights_app.lambda_handler(
        _ev("u1", f"/insights/{ins_id}/dismiss", method="POST", path_params={"id": ins_id}), None
    )
    assert dis["statusCode"] == 200
    assert json.loads(dis["body"])["insight"]["dismissed"] is True

    # Re-running scheduled EventBridge compute or refresh keeps dismissed=True (does not resurrect or duplicate!)
    sched_res = insights_app.lambda_handler({"source": "aws.events", "detail-type": "Scheduled Event"}, None)
    assert sched_res["usersProcessed"] == 1

    r2 = insights_app.lambda_handler(_ev("u1", "/insights"), None)
    assert json.loads(r2["body"])["activeCount"] == 0

    r_all = insights_app.lambda_handler(_ev("u1", "/insights", params={"includeDismissed": "true"}), None)
    all_items = json.loads(r_all["body"])["insights"]
    assert len(all_items) == 1
    assert all_items[0]["dismissed"] is True
