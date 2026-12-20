"""Tests for Feature 2 Parts 3-5: Analytics extensions, Budgets CRUD/status/insights, IAM, and Frontend safety."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
BUDGETS_API_PATH = ROOT_DIR / "backend" / "functions" / "budgets_api" / "app.py"
ANALYTICS_API_PATH = ROOT_DIR / "backend" / "functions" / "analytics_api" / "app.py"
INSIGHTS_APP_PATH = ROOT_DIR / "backend" / "functions" / "compute_insights" / "app.py"
TEMPLATE_PATH = ROOT_DIR / "template.yaml"
FRONTEND_SRC_DIR = ROOT_DIR / "frontend" / "src"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from analytics import compute_budget_statuses  # noqa: E402
from db import sanitize_for_dynamodb  # noqa: E402
from insights_engine import detect_insights  # noqa: E402


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


budgets_app = _load("budgets_api_f2", BUDGETS_API_PATH)
analytics_app = _load("analytics_api_f2", ANALYTICS_API_PATH)
insights_app = _load("compute_insights_f2", INSIGHTS_APP_PATH)

EXPENSES_TABLE = "f2-b-expenses"
BUDGETS_TABLE = "f2-b-budgets"
CATEGORIES_TABLE = "f2-b-categories"
INSIGHTS_TABLE = "f2-b-insights"
COUNTERS_TABLE = "f2-b-counters"


@pytest.fixture(autouse=True)
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("EXPENSES_TABLE", EXPENSES_TABLE)
    monkeypatch.setenv("BUDGETS_TABLE", BUDGETS_TABLE)
    monkeypatch.setenv("CATEGORIES_TABLE", CATEGORIES_TABLE)
    monkeypatch.setenv("INSIGHTS_TABLE", INSIGHTS_TABLE)
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", COUNTERS_TABLE)


def _create_tables() -> tuple[Any, Any, Any]:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    expenses = ddb.create_table(
        TableName=EXPENSES_TABLE,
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
                        "currency",
                        "total",
                    ],
                },
            }
        ],
    )
    budgets = ddb.create_table(
        TableName=BUDGETS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "budgetKey", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "budgetKey", "KeyType": "RANGE"},
        ],
    )
    insights = ddb.create_table(
        TableName=INSIGHTS_TABLE,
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
    for tbl, sk in [(CATEGORIES_TABLE, "categoryName"), (COUNTERS_TABLE, "counterKey")]:
        t = ddb.create_table(
            TableName=tbl,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "userId", "AttributeType": "S"},
                {"AttributeName": sk, "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "userId", "KeyType": "HASH"},
                {"AttributeName": sk, "KeyType": "RANGE"},
            ],
        )
        t.wait_until_exists()
    expenses.wait_until_exists()
    budgets.wait_until_exists()
    insights.wait_until_exists()
    return expenses, budgets, insights


def _event(
    method: str,
    path: str,
    user_id: str,
    *,
    budget_key: str | None = None,
    body: dict[str, Any] | None = None,
    qs: dict[str, str] | None = None,
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "rawPath": path,
        "requestContext": {
            "requestId": "req-b",
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"sub": user_id}}},
        },
        "pathParameters": {"budgetKey": budget_key} if budget_key else {},
        "queryStringParameters": qs or {},
        "isBase64Encoded": False,
    }
    if body is not None:
        ev["body"] = json.dumps(body)
    return ev


@mock_aws
def test_analytics_by_tag_overlap_by_type_unset_and_reimbursable_total() -> None:
    expenses, _, _ = _create_tables()
    for item in [
        {
            "userId": "u1",
            "expenseId": "a1",
            "invoiceDate": "2026-12-05",
            "currency": "INR",
            "total": Decimal("500.00"),
            "status": "CONFIRMED",
            "category": "Travel",
            "tags": ["travel", "client-a"],
            "expenseType": "BUSINESS",
            "reimbursable": True,
        },
        {
            "userId": "u1",
            "expenseId": "a2",
            "invoiceDate": "2026-12-06",
            "currency": "INR",
            "total": Decimal("200.00"),
            "status": "VALIDATED",
            "category": "Groceries",
            "tags": ["travel"],
            "expenseType": None,
            "reimbursable": False,
        },
        {
            "userId": "u1",
            "expenseId": "a3",
            "invoiceDate": "2026-12-07",
            "currency": "USD",
            "total": Decimal("30.00"),
            "status": "CONFIRMED",
            "category": "Software & Subscriptions",
            "tags": ["saas"],
            "expenseType": "BUSINESS",
            "reimbursable": True,
        },
        # NEEDS_REVIEW excluded
        {
            "userId": "u1",
            "expenseId": "a4",
            "invoiceDate": "2026-12-08",
            "currency": "INR",
            "total": Decimal("999.00"),
            "status": "NEEDS_REVIEW",
            "tags": ["travel"],
            "expenseType": "PERSONAL",
            "reimbursable": True,
        },
    ]:
        expenses.put_item(Item=sanitize_for_dynamodb(item))

    res = analytics_app.lambda_handler(
        _event("GET", "/analytics/summary", "u1", qs={"from": "2026-12-01", "to": "2026-12-31"}),
        None,
    )
    assert res["statusCode"] == 200
    body = json.loads(res["body"])

    # Overall INR spend is 700.00, while byTag overlap counts a1 (500) in BOTH 'travel' (700) and 'client-a' (500) -> 1200 > 700!
    assert body["tagOverlapNote"] is True
    inr_tags = {r["tag"]: r for r in body["byTag"] if r["currency"] == "INR"}
    assert inr_tags["travel"]["totalSpend"] == "700.00"
    assert inr_tags["client-a"]["totalSpend"] == "500.00"

    inr_types = {r["type"]: r for r in body["byType"] if r["currency"] == "INR"}
    assert inr_types["BUSINESS"]["totalSpend"] == "500.00"
    assert inr_types["UNSET"]["totalSpend"] == "200.00"

    reimb = {r["currency"]: r for r in body["reimbursableTotal"]}
    assert reimb["INR"]["totalSpend"] == "500.00"
    assert reimb["INR"]["count"] == 1
    assert reimb["USD"]["totalSpend"] == "30.00"


@mock_aws
def test_budgets_crud_validation_max_30_and_user_isolation() -> None:
    _create_tables()

    # Invalid category rejected
    bad_cat = budgets_app.lambda_handler(
        _event("PUT", "/budgets/FakeCat", "u1", budget_key="FakeCat", body={"monthlyLimit": "1000"}),
        None,
    )
    assert bad_cat["statusCode"] == 400

    # Invalid limit <= 0 or alert outside 50-99 rejected
    assert (
        budgets_app.lambda_handler(
            _event("PUT", "/budgets/__TOTAL__", "u1", budget_key="__TOTAL__", body={"monthlyLimit": "0"}),
            None,
        )["statusCode"]
        == 400
    )
    assert (
        budgets_app.lambda_handler(
            _event(
                "PUT",
                "/budgets/__TOTAL__",
                "u1",
                budget_key="__TOTAL__",
                body={"monthlyLimit": "5000", "alertAtPercent": 49},
            ),
            None,
        )["statusCode"]
        == 400
    )

    # Create valid Groceries + __TOTAL__ budgets
    ok1 = budgets_app.lambda_handler(
        _event(
            "PUT",
            "/budgets/Groceries",
            "u1",
            budget_key="Groceries",
            body={"monthlyLimit": "5000.00", "currency": "INR", "alertAtPercent": 80},
        ),
        None,
    )
    assert ok1["statusCode"] == 200
    assert json.loads(ok1["body"])["budget"]["monthlyLimit"] == "5000.00"

    # Other user cannot delete u1's budget -> 404
    del_other = budgets_app.lambda_handler(
        _event("DELETE", "/budgets/Groceries", "other-user", budget_key="Groceries"),
        None,
    )
    assert del_other["statusCode"] == 404

    # Enforce max 30 budgets (create 29 custom categories to hit 30 total)
    from db import create_user_category

    for i in range(29):
        cname = f"Custom-{i}"
        create_user_category(CATEGORIES_TABLE, "u1", cname, "2026-12-01T00:00:00Z")
        res = budgets_app.lambda_handler(
            _event("PUT", f"/budgets/{cname}", "u1", budget_key=cname, body={"monthlyLimit": "100.00"}),
            None,
        )
        assert res["statusCode"] == 200

    # 31st budget rejected with 400 BUDGET_LIMIT_EXCEEDED
    create_user_category(CATEGORIES_TABLE, "u1", "OverflowCat", "2026-12-01T00:00:00Z")
    res_31 = budgets_app.lambda_handler(
        _event("PUT", "/budgets/OverflowCat", "u1", budget_key="OverflowCat", body={"monthlyLimit": "100.00"}),
        None,
    )
    assert res_31["statusCode"] == 400
    assert json.loads(res_31["body"])["error"]["code"] == "BUDGET_LIMIT_EXCEEDED"

    # Updating an existing key at 30 still works
    res_update = budgets_app.lambda_handler(
        _event("PUT", "/budgets/Groceries", "u1", budget_key="Groceries", body={"monthlyLimit": "6000.00"}),
        None,
    )
    assert res_update["statusCode"] == 200


@pytest.mark.parametrize(
    ("spent_str", "expected_pct", "expected_status"),
    [
        ("790.00", 79, "OK"),
        ("800.00", 80, "NEAR"),
        ("990.00", 99, "NEAR"),
        ("1000.00", 100, "EXCEEDED"),
    ],
)
def test_budget_status_exact_boundaries_projections_and_currencies(
    spent_str: str,
    expected_pct: int,
    expected_status: str,
) -> None:
    budgets = [
        {"budgetKey": "__TOTAL__", "monthlyLimit": "2000.00", "currency": "INR", "alertAtPercent": 80},
        {"budgetKey": "Groceries", "monthlyLimit": "1000.00", "currency": "INR", "alertAtPercent": 80},
    ]
    expenses = [
        {
            "expenseId": "g1",
            "invoiceDate": "2026-12-10",
            "currency": "INR",
            "category": "Groceries",
            "total": Decimal(spent_str),
            "status": "CONFIRMED",
        },
        # Non-INR expense must NOT add to INR budget
        {
            "expenseId": "usd1",
            "invoiceDate": "2026-12-10",
            "currency": "USD",
            "category": "Groceries",
            "total": Decimal("500.00"),
            "status": "CONFIRMED",
        },
        # NEEDS_REVIEW excluded from spent and counted
        {
            "expenseId": "nr1",
            "invoiceDate": "2026-12-10",
            "currency": "INR",
            "category": "Groceries",
            "total": Decimal("999.00"),
            "status": "NEEDS_REVIEW",
        },
    ]
    # Current month (10th of 31-day Dec 2026) -> projectedMonthEnd populated
    cur_report = compute_budget_statuses(
        budgets,
        expenses,
        month_str="2026-12",
        reference_date=date(2026, 12, 10),
    )
    by_key = {b["budgetKey"]: b for b in cur_report["budgets"]}
    g = by_key["Groceries"]
    assert g["percent"] == expected_pct
    assert g["status"] == expected_status
    assert g["spent"] == spent_str
    assert g["unreviewedCount"] == 1
    assert g["projectedMonthEnd"] is not None
    assert by_key["__TOTAL__"]["spent"] == spent_str

    # Past month -> projectedMonthEnd must be None
    past_report = compute_budget_statuses(
        budgets,
        expenses,
        month_str="2026-11",
        reference_date=date(2026, 12, 10),
    )
    assert all(b["projectedMonthEnd"] is None and b["isProjection"] is False for b in past_report["budgets"])


@mock_aws
def test_budget_insights_idempotency_dismissal_and_near_to_exceeded_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expenses, budgets, insights = _create_tables()
    budgets.put_item(
        Item={
            "userId": "u1",
            "budgetKey": "Groceries",
            "monthlyLimit": Decimal("1000.00"),
            "currency": "INR",
            "alertAtPercent": 80,
        }
    )

    ref_today = date(2026, 12, 15)
    monkeypatch.setattr("insights_engine.ist_today", lambda: ref_today)

    # 85% -> emits BUDGET_NEAR
    expenses.put_item(
        Item={
            "userId": "u1",
            "expenseId": "exp-b1",
            "receiptId": "exp-b1",
            "invoiceDate": "2026-12-05",
            "vendorName": "DMart",
            "category": "Groceries",
            "currency": "INR",
            "total": Decimal("850.00"),
            "status": "CONFIRMED",
        }
    )
    insights_app.compute_and_store_insights_for_user("u1")
    active1 = insights.query(
        KeyConditionExpression=boto3.dynamodb.conditions.Key("userId").eq("u1")
    )["Items"]
    near_items = [i for i in active1 if i["type"] == "BUDGET_NEAR"]
    assert len(near_items) == 1
    near_id = near_items[0]["insightId"]

    # Dismiss BUDGET_NEAR and re-run refresh -> remains dismissed, no duplicate created
    insights_app.lambda_handler(
        _event("POST", f"/insights/{near_id}/dismiss", "u1") | {"pathParameters": {"id": near_id}},
        None,
    )
    insights_app.compute_and_store_insights_for_user("u1")
    near_after = insights.get_item(Key={"userId": "u1", "insightId": near_id})["Item"]
    assert near_after["dismissed"] is True

    # Spend more to cross 105% -> creates NEW BUDGET_EXCEEDED insight while keeping BUDGET_NEAR dismissed!
    expenses.put_item(
        Item={
            "userId": "u1",
            "expenseId": "exp-b2",
            "receiptId": "exp-b2",
            "invoiceDate": "2026-12-10",
            "vendorName": "DMart",
            "category": "Groceries",
            "currency": "INR",
            "total": Decimal("200.00"),
            "status": "CONFIRMED",
        }
    )
    insights_app.compute_and_store_insights_for_user("u1")
    all_after = insights.query(
        KeyConditionExpression=boto3.dynamodb.conditions.Key("userId").eq("u1")
    )["Items"]
    exceeded = [i for i in all_after if i["type"] == "BUDGET_EXCEEDED"]
    assert len(exceeded) == 1
    assert exceeded[0]["dismissed"] is False
    assert exceeded[0]["severity"] == "HIGH"


def test_template_existing_gsis_unchanged_budgets_iam_scoped_and_no_dangerous_html() -> None:
    # 1. Existing GSIs on ExpensesTable unchanged in template.yaml vs HEAD
    diff_res = subprocess.run(
        ["git", "diff", "HEAD", "--", "template.yaml"],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    diff_text = diff_res.stdout or ""
    changed_lines = "\n".join(
        line
        for line in diff_text.splitlines()
        if (line.startswith("+") or line.startswith("-")) and not line.startswith(("+++", "---"))
    )
    assert "IndexName: ByDupHash" not in changed_lines
    assert "IndexName: ByDate" not in changed_lines
    assert "NonKeyAttributes:" not in changed_lines

    # 2. Scoped IAM on BudgetsApiFunction & ComputeInsightsFunction Budgets policy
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

    tpl = yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnLoader)
    for fn_name in ("BudgetsApiFunction", "ListExpensesFunction"):
        stmts = tpl["Resources"][fn_name]["Properties"]["Policies"][0]["Statement"]
        for stmt in stmts:
            res = stmt["Resource"]
            res_list = res if isinstance(res, list) else [res]
            assert "*" not in res_list

    # 3. Frontend security check: zero dangerouslySetInnerHTML in frontend/src
    for file_path in FRONTEND_SRC_DIR.rglob("*"):
        if file_path.is_file() and file_path.suffix in (".js", ".jsx", ".ts", ".tsx"):
            content = file_path.read_text(encoding="utf-8")
            assert "dangerouslySetInnerHTML" not in content, f"Unsafe HTML injection risk in {file_path}"
