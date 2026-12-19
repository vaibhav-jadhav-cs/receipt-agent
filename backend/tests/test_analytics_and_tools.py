"""Unit & integration tests for analytics API, ByDate pagination (>1 MB), GST, and chat tools."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
ANALYTICS_APP_PATH = ROOT_DIR / "backend" / "functions" / "analytics_api" / "app.py"
CHAT_APP_PATH = ROOT_DIR / "backend" / "functions" / "chat_agent" / "app.py"
SCRIPTS_DIR = ROOT_DIR / "scripts"
TEMPLATE_PATH = ROOT_DIR / "template.yaml"

for p in (str(LAYER_PYTHON_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from analytics import (  # noqa: E402
    financial_year_range,
    month_range,
    previous_period_range,
    resolve_relative_period,
)
from db import sanitize_for_dynamodb  # noqa: E402
from delete_demo_data import delete_demo_expenses_for_user  # noqa: E402
from seed_demo_data import build_synthetic_demo_expenses  # noqa: E402

_an_spec = importlib.util.spec_from_file_location("analytics_api_app", ANALYTICS_APP_PATH)
assert _an_spec and _an_spec.loader
analytics_app = importlib.util.module_from_spec(_an_spec)
_an_spec.loader.exec_module(analytics_app)

_chat_spec = importlib.util.spec_from_file_location("chat_agent_app", CHAT_APP_PATH)
assert _chat_spec and _chat_spec.loader
chat_app = importlib.util.module_from_spec(_chat_spec)
_chat_spec.loader.exec_module(chat_app)

TEST_EXPENSES_TABLE = "test-step5-expenses"


@pytest.fixture(autouse=True)
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("EXPENSES_TABLE", TEST_EXPENSES_TABLE)


def _create_expenses_table() -> Any:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    table = ddb.create_table(
        TableName=TEST_EXPENSES_TABLE,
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
                "Projection": {
                    "ProjectionType": "INCLUDE",
                    "NonKeyAttributes": [
                        "receiptId",
                        "status",
                        "vendorName",
                        "vendorKey",
                        "category",
                        "categorySource",
                        "currency",
                        "subtotal",
                        "tax",
                        "total",
                        "gstin",
                        "createdAt",
                        "invoiceNumber",
                        "isDemo",
                    ],
                },
            }
        ],
    )
    table.wait_until_exists()
    return table


def _jwt_event(user_id: str, path: str, *, method: str = "GET", params: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "requestContext": {
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"sub": user_id}}},
        },
        "rawPath": path,
        "queryStringParameters": params or {},
    }


def _seed_expense(
    table: Any,
    user_id: str,
    expense_id: str,
    *,
    vendor: str,
    vendor_key: str,
    invoice_date: str | None,
    category: str | None,
    total: str,
    tax: str = "0.00",
    currency: str = "INR",
    status: str = "CONFIRMED",
    gstin: str | None = None,
    extra_pad: str | None = None,
    is_demo: bool = False,
) -> None:
    item: dict[str, Any] = {
        "userId": user_id,
        "expenseId": expense_id,
        "receiptId": f"rec-{expense_id}",
        "status": status,
        "vendorName": vendor,
        "vendorKey": vendor_key,
        "category": category,
        "currency": currency,
        "total": Decimal(total),
        "tax": Decimal(tax),
        "gstin": gstin,
        "isDemo": is_demo,
        "createdAt": "2026-12-18T10:00:00Z",
    }
    if invoice_date:
        item["invoiceDate"] = invoice_date
    if extra_pad:
        item["invoiceNumber"] = extra_pad
    table.put_item(Item=sanitize_for_dynamodb(item))


def test_period_helpers_ist_and_indian_fy() -> None:
    assert financial_year_range(2026) == ("2026-04-01", "2027-03-31")
    assert month_range("2024-02") == ("2024-02-01", "2024-02-29")  # Leap year
    assert previous_period_range("2026-12-01", "2026-12-10") == ("2026-11-21", "2026-11-30")

    ref = date(2026, 4, 15)
    assert resolve_relative_period("this month", ref)["from"] == "2026-04-01"
    assert resolve_relative_period("this month", ref)["to"] == "2026-04-30"
    assert resolve_relative_period("last month", ref)["from"] == "2026-03-01"
    assert resolve_relative_period("last month", ref)["to"] == "2026-03-31"
    assert resolve_relative_period("this financial year", ref) == {
        "from": "2026-04-01",
        "to": "2027-03-31",
        "label": "FY 2026-27",
    }
    assert resolve_relative_period("last financial year", ref) == {
        "from": "2025-04-01",
        "to": "2026-03-31",
        "label": "FY 2025-26",
    }
    assert resolve_relative_period("last 30 days", ref) == {
        "from": "2026-03-17",
        "to": "2026-04-15",
        "label": "last 30 days",
    }


@mock_aws
def test_analytics_decimal_precision_boundaries_currencies_and_review_exclusion() -> None:
    table = _create_expenses_table()

    # Exact inclusive boundary dates: 2026-12-01 and 2026-12-31 included; 2026-11-30 in previous period
    _seed_expense(table, "u1", "e1", vendor="BigBasket", vendor_key="bigbasket", invoice_date="2026-12-01", category="Groceries", total="0.10", tax="0.01", status="VALIDATED")
    _seed_expense(table, "u1", "e2", vendor="BigBasket", vendor_key="bigbasket", invoice_date="2026-12-31", category="Groceries", total="0.20", tax="0.02", status="CONFIRMED")
    # Distinct currency USD — must NEVER be added to INR
    _seed_expense(table, "u1", "e3", vendor="AWS", vendor_key="aws", invoice_date="2026-12-15", category="Software & Subscriptions", total="25.50", tax="0.00", currency="USD", status="CONFIRMED")
    # NEEDS_REVIEW items in range + 1 undated NEEDS_REVIEW backlog item
    _seed_expense(table, "u1", "e4", vendor="Swiggy", vendor_key="swiggy", invoice_date="2026-12-10", category="Food & Dining", total="999.00", status="NEEDS_REVIEW")
    _seed_expense(table, "u1", "e5", vendor="Zomato", vendor_key="zomato", invoice_date=None, category=None, total="500.00", status="NEEDS_REVIEW")
    # Previous period matching length (2026-10-31..2026-11-30 is 31 days)
    _seed_expense(table, "u1", "e-prev", vendor="DMart", vendor_key="dmart", invoice_date="2026-11-30", category="Groceries", total="0.15", status="CONFIRMED")
    # Another user's expense — must never leak into u1 analytics
    _seed_expense(table, "u2", "e-other", vendor="Secret Vendor", vendor_key="secret", invoice_date="2026-12-12", category="Travel", total="50000.00", status="CONFIRMED")

    res = analytics_app.lambda_handler(
        _jwt_event("u1", "/analytics/summary", params={"from": "2026-12-01", "to": "2026-12-31"}),
        None,
    )
    assert res["statusCode"] == 200
    body = json.loads(res["body"])

    assert body["excludedNeedsReviewCount"] == 1
    assert body["reviewBacklogCount"] == 2
    assert "1 item still needs review" in body["reviewNotice"]

    by_cur = {c["currency"]: c for c in body["currencies"]}
    assert by_cur["INR"]["totalSpend"] == "0.30"  # Exact Decimal 0.10 + 0.20, no float 0.30000000000000004!
    assert by_cur["INR"]["previousTotalSpend"] == "0.15"
    assert by_cur["INR"]["changeAmount"] == "0.15"
    assert by_cur["INR"]["changePercent"] == "100.00"
    assert by_cur["USD"]["totalSpend"] == "25.50"
    assert by_cur["USD"]["expenseCount"] == 1

    # includeUnreviewed=true includes e4 (999.00 INR)
    res_inc = analytics_app.lambda_handler(
        _jwt_event(
            "u1",
            "/analytics/summary",
            params={"from": "2026-12-01", "to": "2026-12-31", "includeUnreviewed": "true"},
        ),
        None,
    )
    body_inc = json.loads(res_inc["body"])
    assert body_inc["excludedNeedsReviewCount"] == 0
    by_cur_inc = {c["currency"]: c for c in body_inc["currencies"]}
    assert by_cur_inc["INR"]["totalSpend"] == "999.30"


@mock_aws
def test_gst_endpoint_fy_validation_and_missing_gstin() -> None:
    table = _create_expenses_table()
    _seed_expense(
        table,
        "u1",
        "g1",
        vendor="IndiGo",
        vendor_key="indigo",
        invoice_date="2026-04-01",
        category="Travel",
        total="5250.00",
        tax="250.00",
        gstin="07AAACI9876E1Z3",
    )
    _seed_expense(
        table,
        "u1",
        "g2",
        vendor="Local Print",
        vendor_key="local print",
        invoice_date="2027-03-31",
        category="Office Supplies",
        total="1180.00",
        tax="180.00",
        gstin=None,
    )
    # Outside FY 2026-27
    _seed_expense(
        table,
        "u1",
        "g-old",
        vendor="IndiGo",
        vendor_key="indigo",
        invoice_date="2026-03-31",
        category="Travel",
        total="3000.00",
        tax="150.00",
        gstin="07AAACI9876E1Z3",
    )

    res = analytics_app.lambda_handler(_jwt_event("u1", "/analytics/gst", params={"fy": "2026"}), None)
    assert res["statusCode"] == 200
    body = json.loads(res["body"])
    assert body["disclaimer"] == "Based on extracted tax amounts. Verify with your accountant."
    assert body["currencies"][0]["totalTax"] == "430.00"
    assert len(body["missingGstinExpenses"]) == 1
    assert body["missingGstinExpenses"][0]["expenseId"] == "g2"

    # Reject invalid / conflicting params with 400
    bad = analytics_app.lambda_handler(
        _jwt_event("u1", "/analytics/gst", params={"month": "2026-04", "fy": "2026"}), None
    )
    assert bad["statusCode"] == 400
    bad_summary = analytics_app.lambda_handler(
        _jwt_event("u1", "/analytics/summary", params={"from": "2026-12-31", "to": "2026-12-01"}), None
    )
    assert bad_summary["statusCode"] == 400


@mock_aws
def test_by_date_pagination_over_1_mb_of_data() -> None:
    """Verify paginated ByDate queries retrieve every item across > 1 MB of DynamoDB pages."""
    table = _create_expenses_table()
    # Write 450 items with ~3 KB padding each in projected `invoiceNumber` (~1.35 MB total > 1 MB DynamoDB page limit).
    pad = "X" * 3000
    with table.batch_writer() as batch:
        for idx in range(450):
            day = (idx % 28) + 1
            batch.put_item(
                Item=sanitize_for_dynamodb(
                    {
                        "userId": "heavy-user",
                        "expenseId": f"exp-{idx:04d}",
                        "receiptId": f"rec-{idx:04d}",
                        "status": "CONFIRMED",
                        "vendorName": "Heavy Mart",
                        "vendorKey": "heavy mart",
                        "category": "Office Supplies",
                        "invoiceDate": f"2026-11-{day:02d}",
                        "currency": "INR",
                        "total": Decimal("100.00"),
                        "tax": Decimal("18.00"),
                        "invoiceNumber": pad,
                        "createdAt": "2026-11-15T10:00:00Z",
                    }
                )
            )

    res = analytics_app.lambda_handler(
        _jwt_event("heavy-user", "/analytics/summary", params={"from": "2026-11-01", "to": "2026-11-30"}),
        None,
    )
    assert res["statusCode"] == 200
    body = json.loads(res["body"])
    assert body["expenseCount"] == 450
    assert body["currencies"][0]["totalSpend"] == "45000.00"


@mock_aws
def test_all_chat_tools_produce_accurate_totals_and_artifacts() -> None:
    table = _create_expenses_table()
    _seed_expense(table, "u1", "c1", vendor="IndiGo Airlines", vendor_key="indigo airlines", invoice_date="2026-11-10", category="Travel", total="4500.00", tax="225.00", gstin="07AAACI9876E1Z3")
    _seed_expense(table, "u1", "c2", vendor="Uber India", vendor_key="uber india", invoice_date="2026-11-12", category="Travel", total="350.00", tax="17.50", gstin="29AAACU1234C1Z4")
    _seed_expense(table, "u1", "c3", vendor="DMart", vendor_key="dmart", invoice_date="2026-10-08", category="Groceries", total="1200.00", tax="60.00")
    _seed_expense(table, "u1", "c4", vendor="Swiggy", vendor_key="swiggy", invoice_date="2026-11-15", category="Food & Dining", total="900.00", status="NEEDS_REVIEW")
    _seed_expense(table, "other", "cx", vendor="Other Co", vendor_key="other", invoice_date="2026-11-10", category="Travel", total="99999.00")

    state: dict[str, Any] = {
        "toolCallCount": 0,
        "toolsCalled": [],
        "argKeysLog": [],
        "rowsRead": 0,
        "filtersUsed": {},
        "citations": [],
        "artifacts": [],
        "toolResults": [],
    }
    tools = {
        t.tool_name: t
        for t in chat_app.build_user_chat_tools(
            user_id="u1", expenses_table=TEST_EXPENSES_TABLE, state=state
        )
    }

    q_res = json.loads(tools["query_expenses"](from_date="2026-11-01", to_date="2026-11-30"))
    assert q_res["totalMatched"] == 2
    assert q_res["excludedNeedsReviewCount"] == 1
    assert q_res["totalsByCurrency"][0]["total"] == "4850.00"

    agg_res = json.loads(tools["aggregate"](group_by="category", metric="sum", from_date="2026-10-01", to_date="2026-11-30"))
    assert {g["group"]: g["sum"] for g in agg_res["groups"]} == {"Travel": "4850.00", "Groceries": "1200.00"}

    cmp_res = json.loads(tools["compare_periods"]("2026-11-01", "2026-11-30", "2026-10-01", "2026-10-31"))
    assert cmp_res["comparisons"][0]["periodATotal"] == "4850.00"
    assert cmp_res["comparisons"][0]["periodBTotal"] == "1200.00"
    assert cmp_res["comparisons"][0]["difference"] == "3650.00"

    tv_res = json.loads(tools["top_vendors"](from_date="2026-10-01", to_date="2026-11-30", n=5))
    assert tv_res["vendors"][0]["group"] == "IndiGo Airlines"

    find_res = json.loads(tools["find_receipt"](vendor="IndiGo", amount="4500.00"))
    assert find_res["matches"][0]["expenseId"] == "c1"
    assert find_res["matches"][0]["receiptId"] == "rec-c1"

    gst_res = json.loads(tools["gst_summary"](month="2026-11"))
    assert gst_res["currencies"][0]["totalTax"] == "242.50"
    assert len(state["artifacts"]) >= 3
    assert "c1" in state["citations"]


@mock_aws
def test_seed_and_delete_demo_data_only_touches_is_demo() -> None:
    table = _create_expenses_table()
    _seed_expense(table, "demo-user", "real-exp-1", vendor="Real Vendor", vendor_key="real", invoice_date="2026-12-01", category="Travel", total="500.00", is_demo=False)

    demo_items = build_synthetic_demo_expenses("demo-user", months=6, ref_date=date(2026, 12, 18))
    assert len(demo_items) > 25
    assert all(item["isDemo"] is True for item in demo_items)

    with table.batch_writer() as batch:
        for item in demo_items:
            batch.put_item(Item=item)

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    deleted = delete_demo_expenses_for_user(ddb, TEST_EXPENSES_TABLE, "demo-user")
    assert deleted == len(demo_items)

    remaining = table.query(KeyConditionExpression=boto3.dynamodb.conditions.Key("userId").eq("demo-user"))["Items"]
    assert len(remaining) == 1
    assert remaining[0]["expenseId"] == "real-exp-1"


def test_step5_template_schema_and_chat_readonly_iam() -> None:
    """Verify ByDate GSI, new Step 5 tables, and least-privilege read-only Expenses IAM on ChatAgentFunction."""
    class _CfnLoader(yaml.SafeLoader):
        pass

    for tag in ("!Ref", "!GetAtt", "!Sub"):
        _CfnLoader.add_constructor(tag, lambda loader, node: loader.construct_scalar(node))
    for tag in ("!If", "!Not", "!Equals"):
        _CfnLoader.add_constructor(
            tag,
            lambda loader, node: loader.construct_sequence(node)
            if isinstance(node, yaml.SequenceNode)
            else loader.construct_scalar(node),
        )

    template = yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnLoader)
    assert template["Parameters"]["LlmProvider"]["Default"] == "bedrock"
    assert "GeminiApiKeyParamName" in template["Parameters"]
    resources = template["Resources"]

    gsis = resources["ExpensesTable"]["Properties"]["GlobalSecondaryIndexes"]
    assert any(g["IndexName"] == "ByDate" for g in gsis)
    assert "ChatSessionsTable" in resources
    assert resources["ChatSessionsTable"]["Properties"]["TimeToLiveSpecification"]["AttributeName"] == "ttl"
    assert "InsightsTable" in resources
    assert "AnalyticsApiFunction" in resources
    assert "ChatAgentFunction" in resources
    assert "ComputeInsightsFunction" in resources

    # ChatAgentFunction must NEVER have DynamoDB write actions on ExpensesTable
    chat_stmts = resources["ChatAgentFunction"]["Properties"]["Policies"][0]["Statement"]
    expenses_stmt = next(s for s in chat_stmts if s["Sid"] == "AllowReadExpensesOnly")
    assert set(expenses_stmt["Action"]) == {"dynamodb:Query", "dynamodb:GetItem"}
    assert resources["ChatAgentFunction"]["Properties"]["Timeout"] == 25
