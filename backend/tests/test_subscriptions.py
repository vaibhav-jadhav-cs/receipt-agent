"""Tests for Feature 10 Part B: Subscription Manager detection, grace boundaries, manual subs, Decimal math, API & notify digest."""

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
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
SUBS_API_DIR = ROOT_DIR / "backend" / "functions" / "subscriptions_api"
INSIGHTS_DIR = ROOT_DIR / "backend" / "functions" / "compute_insights"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from analytics import ist_today  # noqa: E402
from db import sanitize_for_dynamodb  # noqa: E402
from notify import filter_digest_eligible_insights  # noqa: E402
from subscriptions import (  # noqa: E402
    compute_subscriptions_summary,
    compute_yearly_cost,
    reconcile_user_subscriptions,
)


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


subs_app = _load_mod("f10_subs_api", SUBS_API_DIR / "app.py")
insights_app = _load_mod("f10_compute_insights", INSIGHTS_DIR / "app.py")


def _http_event(
    user_id: str,
    path: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    path_params: dict[str, str] | None = None,
    query_params: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "requestContext": {
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"sub": user_id}}},
        },
        "rawPath": path,
        "pathParameters": path_params or {},
        "queryStringParameters": query_params or {},
        "body": json.dumps(body) if body is not None else "",
    }


def _exp(eid: str, vendor: str, d: str, amt: str, *, cat: str = "Software & Subscriptions", doc_type: str = "INVOICE") -> dict[str, Any]:
    return {
        "expenseId": eid,
        "vendorName": vendor,
        "invoiceDate": d,
        "total": Decimal(amt),
        "currency": "INR",
        "category": cat,
        "status": "CONFIRMED",
        "documentType": doc_type,
    }


def test_cadence_month_end_min_occurrences_groceries_credit_and_decimal_yearly() -> None:
    """Test WEEKLY/MONTHLY(month-end)/QUARTERLY/YEARLY(2+ occ), credit notes ignored, variable groceries ignored, Decimal yearlyCost."""
    # Check exact Decimal yearlyCost for all 4 cadences
    assert compute_yearly_cost(Decimal("100.00"), "WEEKLY") == Decimal("5200.00")
    assert compute_yearly_cost(Decimal("499.00"), "MONTHLY") == Decimal("5988.00")
    assert compute_yearly_cost(Decimal("1500.00"), "QUARTERLY") == Decimal("6000.00")
    assert compute_yearly_cost(Decimal("1200.00"), "YEARLY") == Decimal("1200.00")

    expenses = [
        # Monthly with month-end shifts (Jan 31 -> Feb 28 -> Mar 31) + price hike 15% on latest
        _exp("m1", "Netflix", "2026-01-31", "499.00"),
        _exp("m2", "Netflix", "2026-02-28", "499.00"),
        _exp("m3", "Netflix", "2026-03-31", "575.00"),
        # Credit note on Netflix must be ignored
        _exp("m-cn", "Netflix", "2026-04-02", "575.00", doc_type="CREDIT_NOTE"),
        # Weekly (7d intervals, 3 occ)
        _exp("w1", "WashCar Co", "2026-03-01", "200.00"),
        _exp("w2", "WashCar Co", "2026-03-08", "205.00"),
        _exp("w3", "WashCar Co", "2026-03-15", "200.00"),
        # Quarterly (90d intervals, 3 occ)
        _exp("q1", "CloudBackup", "2026-01-01", "900.00"),
        _exp("q2", "CloudBackup", "2026-04-01", "900.00"),
        _exp("q3", "CloudBackup", "2026-06-30", "900.00"),
        # Yearly (only 2 occurrences needed, 365d apart)
        _exp("y1", "Namecheap", "2025-05-01", "1100.00"),
        _exp("y2", "Namecheap", "2026-05-01", "1150.00"),
        # Variable groceries weekly -> MUST NOT be flagged as a subscription
        _exp("g1", "BigBasket", "2026-03-01", "450.00", cat="Groceries"),
        _exp("g2", "BigBasket", "2026-03-08", "1280.00", cat="Groceries"),
        _exp("g3", "BigBasket", "2026-03-15", "690.00", cat="Groceries"),
    ]

    subs, ins = reconcile_user_subscriptions(
        raw_expenses=expenses,
        existing_subscriptions=[],
        now_iso="2026-05-05T00:00:00Z",
        cancel_grace_days=5,
    )
    by_vendor = {s["vendorKey"]: s for s in subs}
    assert "netflix" in by_vendor and by_vendor["netflix"]["cadence"] == "MONTHLY"
    assert by_vendor["netflix"]["priceChangePct"] == Decimal("15.23")
    assert by_vendor["netflix"]["nextExpectedDate"] == "2026-04-30"  # month-end preserved!
    assert by_vendor["washcar"]["cadence"] == "WEEKLY"
    assert by_vendor["cloudbackup"]["cadence"] == "QUARTERLY"
    assert by_vendor["namecheap"]["cadence"] == "YEARLY"
    assert "bigbasket" not in by_vendor

    # Netflix >5% jump produces idempotent SUBSCRIPTION_PRICE_CHANGE insight (digest-eligible)
    price_alerts = [i for i in ins if i["type"] == "SUBSCRIPTION_PRICE_CHANGE"]
    assert len(price_alerts) == 1
    assert filter_digest_eligible_insights(price_alerts, {"alertTypes": {}})


def test_cancelled_grace_boundary_preserves_user_edits_and_manual_auto_advance() -> None:
    """Test grace boundary day (<= grace no alert; grace+1 triggers SUBSCRIPTION_STILL_CHARGING) and manual auto-advance."""
    existing = [
        {
            "subscriptionId": "sub-cancel-1",
            "vendorKey": "zoho",
            "displayName": "Zoho Workspace",
            "cadence": "MONTHLY",
            "typicalAmount": Decimal("800.00"),
            "currency": "INR",
            "status": "CANCELLED",
            "cancelledOn": "2026-12-01",
            "source": "DETECTED",
            "userEdited": True,
            "version": 2,
        },
        {
            "subscriptionId": "sub-manual-1",
            "vendorKey": "cloudflare",
            "displayName": "Cloudflare Domain",
            "cadence": "YEARLY",
            "typicalAmount": Decimal("950.00"),
            "currency": "INR",
            "status": "ACTIVE",
            "source": "USER",
            "userEdited": True,
            "lastChargeDate": "2025-12-10",
            "nextExpectedDate": "2026-12-10",
            "occurrences": 1,
            "lastExpenseIds": [],
            "version": 1,
        },
    ]

    # Boundary: cancelledOn = 2026-12-01 + 5d grace = 2026-12-06 -> charge ON 2026-12-06 is NOT flagged
    expenses_on_boundary = [
        _exp("z1", "Zoho", "2026-10-01", "800.00"),
        _exp("z2", "Zoho", "2026-11-01", "800.00"),
        _exp("z3", "Zoho", "2026-12-06", "800.00"),
        # Manual subscription matching charge on 2026-12-11 (within 10%) advances nextExpectedDate to 2027-12-11
        _exp("c1", "Cloudflare", "2026-12-11", "980.00"),
    ]
    subs1, ins1 = reconcile_user_subscriptions(
        raw_expenses=expenses_on_boundary,
        existing_subscriptions=existing,
        now_iso="2026-12-12T00:00:00Z",
        cancel_grace_days=5,
    )
    assert not any(i["type"] == "SUBSCRIPTION_STILL_CHARGING" for i in ins1)
    by_id1 = {s["subscriptionId"]: s for s in subs1}
    assert by_id1["sub-manual-1"]["lastChargeDate"] == "2026-12-11"
    assert by_id1["sub-manual-1"]["nextExpectedDate"] == "2027-12-11"

    # Day AFTER grace boundary (2026-12-07 > 2026-12-06) triggers SUBSCRIPTION_STILL_CHARGING and keeps CANCELLED status
    expenses_after_grace = [
        _exp("z1", "Zoho", "2026-10-01", "800.00"),
        _exp("z2", "Zoho", "2026-11-01", "800.00"),
        _exp("z3", "Zoho", "2026-12-07", "800.00"),
    ]
    _, ins2 = reconcile_user_subscriptions(
        raw_expenses=expenses_after_grace,
        existing_subscriptions=existing,
        now_iso="2026-12-12T00:00:00Z",
        cancel_grace_days=5,
    )
    still = [i for i in ins2 if i["type"] == "SUBSCRIPTION_STILL_CHARGING"]
    assert len(still) == 1
    assert "800.00" in still[0]["data"]["message"]
    assert filter_digest_eligible_insights(still, {"alertTypes": {}})


@mock_aws
def test_subscriptions_api_crud_isolation_optimistic_lock_and_refresh_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test GET/POST/PATCH/DELETE/summary/refresh, user decision preservation, 404/409, and 429 rate limit."""
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    subs_tbl = ddb.create_table(
        TableName="s-subs",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "subscriptionId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "subscriptionId", "KeyType": "RANGE"}],
    )
    exp_tbl = ddb.create_table(
        TableName="s-expenses",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "expenseId", "AttributeType": "S"}, {"AttributeName": "invoiceDate", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "expenseId", "KeyType": "RANGE"}],
        GlobalSecondaryIndexes=[{"IndexName": "ByDate", "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "invoiceDate", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "ALL"}}],
    )
    ins_tbl = ddb.create_table(
        TableName="s-insights",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "insightId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "insightId", "KeyType": "RANGE"}],
    )
    cnt_tbl = ddb.create_table(
        TableName="s-counters",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "counterKey", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "counterKey", "KeyType": "RANGE"}],
    )

    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("SUBSCRIPTIONS_TABLE", "s-subs")
    monkeypatch.setenv("EXPENSES_TABLE", "s-expenses")
    monkeypatch.setenv("INSIGHTS_TABLE", "s-insights")
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", "s-counters")
    monkeypatch.setenv("SUBSCRIPTION_CANCEL_GRACE_DAYS", "5")

    today = ist_today()
    for i, d_off in enumerate((70, 40, 10)):
        exp_tbl.put_item(
            Item=sanitize_for_dynamodb(
                {
                    "userId": "u1",
                    "expenseId": f"s-{i}",
                    "vendorName": "Notion Labs",
                    "invoiceDate": (today - timedelta(days=d_off)).isoformat(),
                    "total": Decimal("800.00"),
                    "currency": "INR",
                    "status": "CONFIRMED",
                    "documentType": "INVOICE",
                }
            )
        )

    # Refresh detects Notion subscription
    ref_res = subs_app.lambda_handler(_http_event("u1", "/subscriptions/refresh", method="POST"), None)
    assert ref_res["statusCode"] == 200
    detected = json.loads(ref_res["body"])["subscriptions"]
    assert len(detected) == 1
    sub_id = detected[0]["subscriptionId"]

    # Manual add + summary
    next_soon = (today + timedelta(days=4)).isoformat()
    man_res = subs_app.lambda_handler(
        _http_event(
            "u1",
            "/subscriptions",
            method="POST",
            body={"displayName": "DNS Registrar", "typicalAmount": "1200.00", "cadence": "YEARLY", "nextExpectedDate": next_soon},
        ),
        None,
    )
    assert man_res["statusCode"] == 201

    sum_res = subs_app.lambda_handler(_http_event("u1", "/subscriptions/summary", method="GET"), None)
    assert sum_res["statusCode"] == 200
    sum_body = json.loads(sum_res["body"])
    assert sum_body["activeCount"] == 2
    assert sum_body["currencies"][0]["monthlyCommittedTotal"] == "900.00"  # 800 + 1200/12
    assert sum_body["upcoming7DaysCount"] >= 1  # manual renewal due in 4d (UI only, not digest)

    # Cancel Notion -> compute_insights rerun MUST preserve CANCELLED status!
    patch_res = subs_app.lambda_handler(
        _http_event(
            "u1",
            f"/subscriptions/{sub_id}",
            method="PATCH",
            path_params={"id": sub_id},
            body={"status": "CANCELLED", "cancelledOn": today.isoformat(), "version": 1},
        ),
        None,
    )
    assert patch_res["statusCode"] == 200

    # Stale version 1 -> 409 VERSION_CONFLICT
    conflict_res = subs_app.lambda_handler(
        _http_event(
            "u1",
            f"/subscriptions/{sub_id}",
            method="PATCH",
            path_params={"id": sub_id},
            body={"status": "ACTIVE", "version": 1},
        ),
        None,
    )
    assert conflict_res["statusCode"] == 409

    # Cross-user 404 isolation
    assert (
        subs_app.lambda_handler(
            _http_event("attacker", f"/subscriptions/{sub_id}", method="DELETE", path_params={"id": sub_id}),
            None,
        )["statusCode"]
        == 404
    )

    # Run compute_insights -> still CANCELLED!
    insights_app.compute_and_store_insights_for_user("u1")
    kept = json.loads(subs_app.lambda_handler(_http_event("u1", "/subscriptions", query_params={"status": "CANCELLED"}), None)["body"])["subscriptions"]
    assert len(kept) == 1 and kept[0]["subscriptionId"] == sub_id

    # Rate limit after 10/hr refreshes
    for _ in range(9):
        ok = subs_app.lambda_handler(_http_event("u1", "/subscriptions/refresh", method="POST"), None)
        assert ok["statusCode"] == 200
    limited = subs_app.lambda_handler(_http_event("u1", "/subscriptions/refresh", method="POST"), None)
    assert limited["statusCode"] == 429

    # Delete manual sub
    man_id = json.loads(man_res["body"])["subscription"]["subscriptionId"]
    assert subs_app.lambda_handler(_http_event("u1", f"/subscriptions/{man_id}", method="DELETE", path_params={"id": man_id}), None)["statusCode"] == 200
