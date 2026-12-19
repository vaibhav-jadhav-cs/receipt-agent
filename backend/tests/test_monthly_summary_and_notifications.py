"""Tests for Feature 7: Monthly Summary reconciliation, AI narrative validation, digest & SES IAM."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import boto3
import pytest
import yaml
from botocore.exceptions import ClientError
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
EXPORT_DIR = ROOT_DIR / "backend" / "functions" / "export"
MONTHLY_APP_PATH = ROOT_DIR / "backend" / "functions" / "monthly_summary" / "app.py"
DAILY_REM_PATH = ROOT_DIR / "backend" / "functions" / "daily_reminders" / "app.py"
USER_PREFS_PATH = ROOT_DIR / "backend" / "functions" / "user_prefs" / "app.py"
TEMPLATE_PATH = ROOT_DIR / "template.yaml"

for p in (str(LAYER_PYTHON_DIR), str(EXPORT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from analytics import compute_analytics_summary, fmt_indian_currency, fmt_indian_number  # noqa: E402
from db import upsert_insight_preserving_dismissed  # noqa: E402
from exports_builder import build_export_preview  # noqa: E402
from monthly_reports import (  # noqa: E402
    compute_monthly_summary_report,
    generate_narrative,
    validate_narrative_numbers,
)
from notify import render_monthly_summary_email, send_daily_alert_digest_for_user  # noqa: E402


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


monthly_app = _load("monthly_summary_app_f7", MONTHLY_APP_PATH)
daily_rem_app = _load("daily_reminders_app_f7", DAILY_REM_PATH)
user_prefs_app = _load("user_prefs_app_f7", USER_PREFS_PATH)

EXPENSES_TABLE = "test-f7-expenses"
SUMMARIES_TABLE = "test-f7-monthly-summaries"
USER_PREFS_TABLE = "test-f7-user-prefs"
COUNTERS_TABLE = "test-f7-counters"
INSIGHTS_TABLE = "test-f7-insights"
BUDGETS_TABLE = "test-f7-budgets"
WARRANTY_TABLE = "test-f7-warranties"
PRICE_ITEMS_TABLE = "test-f7-price-items"
PRICE_OBS_TABLE = "test-f7-price-obs"


def _api_event(
    method: str,
    path: str,
    user_id: str,
    *,
    email: str | None = None,
    query: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    claims: dict[str, Any] = {"sub": user_id}
    if email:
        claims["email"] = email
    return {
        "requestContext": {
            "requestId": "req-f7",
            "http": {"method": method, "path": path},
            "authorizer": {"jwt": {"claims": claims}},
        },
        "rawPath": path,
        "queryStringParameters": query or {},
        "body": json.dumps(body) if body is not None else None,
    }


def _setup_aws(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("EXPENSES_TABLE", EXPENSES_TABLE)
    monkeypatch.setenv("MONTHLY_SUMMARIES_TABLE", SUMMARIES_TABLE)
    monkeypatch.setenv("USER_PREFS_TABLE", USER_PREFS_TABLE)
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", COUNTERS_TABLE)
    monkeypatch.setenv("INSIGHTS_TABLE", INSIGHTS_TABLE)
    monkeypatch.setenv("BUDGETS_TABLE", BUDGETS_TABLE)
    monkeypatch.setenv("WARRANTY_ITEMS_TABLE", WARRANTY_TABLE)
    monkeypatch.setenv("PRICE_ITEMS_TABLE", PRICE_ITEMS_TABLE)
    monkeypatch.setenv("PRICE_OBSERVATIONS_TABLE", PRICE_OBS_TABLE)
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://app.example.com")
    monkeypatch.setenv("SES_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("SENDER_EMAIL", "noreply@example.com")

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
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
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    ddb.create_table(
        TableName=SUMMARIES_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "month", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "month", "KeyType": "RANGE"},
        ],
    )
    ddb.create_table(
        TableName=USER_PREFS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
    )
    ddb.create_table(
        TableName=COUNTERS_TABLE,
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
    ddb.create_table(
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
    ddb.create_table(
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
    ddb.create_table(
        TableName=WARRANTY_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "warrantyId", "AttributeType": "S"},
            {"AttributeName": "status", "AttributeType": "S"},
            {"AttributeName": "expiresOn", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "warrantyId", "KeyType": "RANGE"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByExpiry",
                "KeySchema": [{"AttributeName": "status", "KeyType": "HASH"}, {"AttributeName": "expiresOn", "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    ddb.create_table(
        TableName=PRICE_ITEMS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "itemKey", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "itemKey", "KeyType": "RANGE"},
        ],
    )
    ddb.create_table(
        TableName=PRICE_OBS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "obsKey", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "obsKey", "KeyType": "RANGE"},
        ],
    )
    return ddb


def test_indian_currency_formatter() -> None:
    assert fmt_indian_number(Decimal("123456.50")) == "1,23,456.50"
    assert fmt_indian_number(Decimal("10000000")) == "1,00,00,000.00"
    assert fmt_indian_number(Decimal("-999.5")) == "-999.50"
    assert fmt_indian_currency(Decimal("123456.50"), "INR") == "INR 1,23,456.50"
    assert fmt_indian_currency(Decimal("1234.50"), "USD") == "USD 1,234.50"


def test_monthly_summary_reconciles_with_analytics_and_excel_export_and_html_escape() -> None:
    expenses = [
        {
            "userId": "u1",
            "expenseId": "e1",
            "invoiceDate": "2026-11-05",
            "vendorName": '<script>alert(1)</script>',
            "category": "Groceries",
            "currency": "INR",
            "subtotal": Decimal("1000.00"),
            "tax": Decimal("180.00"),
            "total": Decimal("1180.00"),
            "taxableValue": Decimal("1000.00"),
            "cgst": Decimal("90.00"),
            "sgst": Decimal("90.00"),
            "documentType": "INVOICE",
            "status": "CONFIRMED",
        },
        {
            "userId": "u1",
            "expenseId": "cn1",
            "invoiceDate": "2026-11-12",
            "vendorName": '=HYPERLINK("http://evil","x")',
            "category": "Groceries",
            "currency": "INR",
            "subtotal": Decimal("200.00"),
            "tax": Decimal("36.00"),
            "total": Decimal("236.00"),
            "documentType": "CREDIT_NOTE",
            "status": "CONFIRMED",
        },
    ]

    report = compute_monthly_summary_report(
        "u1",
        "2026-11",
        raw_expenses=expenses,
        reference_date=date(2026, 12, 1),
        use_ai_narrative=False,
    )
    dash = compute_analytics_summary(
        expenses,
        [],
        from_date="2026-11-01",
        to_date="2026-11-30",
        prev_from="2026-10-01",
        prev_to="2026-10-31",
    )
    exp_prev = build_export_preview(
        expenses,
        from_date="2026-11-01",
        to_date="2026-11-30",
        status_filter="ALL",
        excluded_needs_review_count=0,
        excluded_not_confirmed_count=0,
    )

    # Exact reconciliation across report, analytics dashboard, and export preview
    assert report["currencies"][0]["netSpend"] == dash["currencies"][0]["netSpend"] == exp_prev["currencies"][0]["totalSpend"] == "944.00"
    assert report["currencies"][0]["totalTax"] == dash["currencies"][0]["totalTax"] == exp_prev["currencies"][0]["totalTax"] == "144.00"
    assert report["currencies"][0]["grossSpend"] == "1180.00"
    assert report["currencies"][0]["creditNotesTotal"] == "236.00"

    # Subject has no digits from spend amounts; HTML escapes <script> and =HYPERLINK cleanly
    subj, txt, body_html = render_monthly_summary_email(report)
    assert subj == "Your Receipt Agent summary for November 2026"
    assert "944" not in subj and "1180" not in subj
    assert "<script>alert(1)</script>" not in body_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body_html
    assert "=HYPERLINK(&quot;http://evil&quot;,&quot;x&quot;)" in body_html


def test_narrative_validator_blocks_hallucinated_numbers_and_provider_failures() -> None:
    report = {
        "month": "2026-11",
        "expenseCount": 2,
        "includedExpenseCount": 2,
        "reviewBacklogCount": 1,
        "uncategorisedCount": 0,
        "missingTaxBreakupCount": 0,
        "currencies": [
            {
                "currency": "INR",
                "expenseCount": 2,
                "grossSpend": "1234.50",
                "creditNotesTotal": "0.00",
                "netSpend": "1234.50",
                "totalTax": "123.45",
            }
        ],
        "topCategories": [{"category": "Groceries", "currency": "INR", "total": "1234.50", "count": 2}],
        "topVendors": [],
    }
    assert validate_narrative_numbers("You spent INR 1,234.50 across 2 bills in 2026 (1 bill pending review).", report) is True
    assert validate_narrative_numbers("Rounded total was INR 1,235 with 123 tax.", report) is True
    assert validate_narrative_numbers("You spent INR 9,999.00 in November.", report) is False

    # Valid AI narrative -> AI source
    with (
        patch("monthly_reports.is_role_configured", return_value=(True, "gemini", "gemini-3.5-flash-lite")),
        patch("monthly_reports.invoke_structured_text_tool", return_value=("gemini", "gemini-3.5-flash-lite", {"toolInput": {"narrative": "Your November 2026 verified spend was INR 1,234.50 across 2 bills."}})),
    ):
        text, src = generate_narrative(report)
        assert src == "AI"

    # Hallucinated number -> falls back to TEMPLATE
    with (
        patch("monthly_reports.is_role_configured", return_value=(True, "gemini", "gemini-3.5-flash-lite")),
        patch("monthly_reports.invoke_structured_text_tool", return_value=("gemini", "gemini-3.5-flash-lite", {"toolInput": {"narrative": "You spent INR 88,888 across 50 bills."}})),
    ):
        text, src = generate_narrative(report)
        assert src == "TEMPLATE"

    # Provider failure -> falls back cleanly to TEMPLATE
    with (
        patch("monthly_reports.is_role_configured", return_value=(True, "gemini", "gemini-3.5-flash-lite")),
        patch("monthly_reports.invoke_structured_text_tool", side_effect=RuntimeError("down")),
    ):
        text, src = generate_narrative(report)
        assert src == "TEMPLATE"


@mock_aws
def test_scheduler_idempotency_isolation_opt_out_and_ses_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    ddb = _setup_aws(monkeypatch)
    exp_tbl = ddb.Table(EXPENSES_TABLE)
    prefs_tbl = ddb.Table(USER_PREFS_TABLE)

    prefs_tbl.put_item(Item={"userId": "u1", "email": "u1@example.com", "monthlySummaryOptIn": True})
    prefs_tbl.put_item(Item={"userId": "u2-optout", "email": "u2@example.com", "monthlySummaryOptIn": False})
    prefs_tbl.put_item(Item={"userId": "u3-empty", "email": "u3@example.com", "monthlySummaryOptIn": True})
    prefs_tbl.put_item(Item={"userId": "u4-ok", "email": "u4@example.com", "monthlySummaryOptIn": True})

    exp_tbl.put_item(Item={"userId": "u1", "expenseId": "e1", "invoiceDate": "2026-11-10", "vendorName": "Mart", "total": Decimal("500.00"), "status": "CONFIRMED", "currency": "INR"})
    exp_tbl.put_item(Item={"userId": "u2-optout", "expenseId": "e2", "invoiceDate": "2026-11-10", "vendorName": "Mart", "total": Decimal("500.00"), "status": "CONFIRMED", "currency": "INR"})
    exp_tbl.put_item(Item={"userId": "u4-ok", "expenseId": "e4", "invoiceDate": "2026-11-10", "vendorName": "Shop", "total": Decimal("750.00"), "status": "CONFIRMED", "currency": "INR"})

    sent_calls: list[dict[str, Any]] = []

    class _MockSes:
        def send_email(self, **kwargs: Any) -> None:
            sent_calls.append(kwargs)
            dest = kwargs["Destination"]["ToAddresses"][0]
            if dest == "u4@example.com":
                raise ClientError({"Error": {"Code": "Throttling", "Message": "Rate exceeded"}}, "SendEmail")

    monkeypatch.setenv("LLM_PROVIDER", "bedrock")

    # Run 1 + immediate duplicate Run 2 -> sends at most 1 email per eligible user; u2 opted out, u3 empty, u4 throttled isolated
    r1 = monthly_app.run_scheduled_monthly_summaries(month="2026-11", ses_client=_MockSes())
    r2 = monthly_app.run_scheduled_monthly_summaries(month="2026-11", ses_client=_MockSes())
    assert r1["emailed"] == 1
    assert r1["skippedOptedOut"] == 1
    assert r1["skippedEmpty"] == 1
    assert len(sent_calls) == 2  # u1 (sent) + u4 (throttled attempt) on r1, ZERO on r2!
    assert r2["skippedAlreadySent"] == 2
    assert prefs_tbl.get_item(Key={"userId": "u4-ok"})["Item"]["lastEmailStatus"] == "SES_THROTTLED"


@mock_aws
def test_digest_batching_notified_at_daily_cap_and_empty_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    ddb = _setup_aws(monkeypatch)
    user_prefs_app.lambda_handler(_api_event("GET", "/me/prefs", "u1", email="u1@example.com"), None)

    now = "2026-11-20T03:30:00Z"
    # Active insights: 1 urgent warranty (4 days), 1 non-urgent warranty (12 days - excluded), 1 price increase >= 10, 1 price increase < 10 (excluded), 1 budget exceeded
    upsert_insight_preserving_dismissed(INSIGHTS_TABLE, "u1", "W-SOON", insight_type="WARRANTY_EXPIRING", severity="WARNING", data={"title": "TV Warranty", "message": "4d left", "daysLeft": 4}, created_at=now)
    upsert_insight_preserving_dismissed(INSIGHTS_TABLE, "u1", "W-LATER", insight_type="WARRANTY_EXPIRING", severity="INFO", data={"title": "AC Warranty", "message": "12d left", "daysLeft": 12}, created_at=now)
    upsert_insight_preserving_dismissed(INSIGHTS_TABLE, "u1", "P-BIG", insight_type="PRICE_INCREASE", severity="WARNING", data={"title": "Oil up", "message": "+20", "rupeeImpact": "20.00"}, created_at=now)
    upsert_insight_preserving_dismissed(INSIGHTS_TABLE, "u1", "P-SMALL", insight_type="PRICE_INCREASE", severity="WARNING", data={"title": "Salt up", "message": "+2", "rupeeImpact": "2.00"}, created_at=now)
    upsert_insight_preserving_dismissed(INSIGHTS_TABLE, "u1", "B-OVR", insight_type="BUDGET_EXCEEDED", severity="WARNING", data={"title": "Budget exceeded", "message": "110%"}, created_at=now)

    sent_digests: list[str] = []

    class _MockSes:
        def send_email(self, **kwargs: Any) -> None:
            sent_digests.append(kwargs["Message"]["Body"]["Text"]["Data"])

    # Empty check for user u2 with zero insights -> skipped cleanly without SES call or counter
    user_prefs_app.lambda_handler(_api_event("GET", "/me/prefs", "u2", email="u2@example.com"), None)
    empty_res = send_daily_alert_digest_for_user("u2", now_iso=now, insights_table=INSIGHTS_TABLE, prefs_table=USER_PREFS_TABLE, usage_counters_table=COUNTERS_TABLE, ses_client=_MockSes())
    assert empty_res["status"] == "EMPTY_SKIPPED"

    # Digest 1 for u1 batches all 3 qualifying urgent alerts into ONE email and sets notifiedAt
    res1 = send_daily_alert_digest_for_user("u1", now_iso=now, insights_table=INSIGHTS_TABLE, prefs_table=USER_PREFS_TABLE, usage_counters_table=COUNTERS_TABLE, ses_client=_MockSes())
    assert res1["status"] == "SENT" and res1["insightCount"] == 3
    assert len(sent_digests) == 1
    assert "TV Warranty" in sent_digests[0] and "Oil up" in sent_digests[0] and "Budget exceeded" in sent_digests[0]
    assert "AC Warranty" not in sent_digests[0] and "Salt up" not in sent_digests[0]
    assert ddb.Table(INSIGHTS_TABLE).get_item(Key={"userId": "u1", "insightId": "W-SOON"})["Item"]["notifiedAt"] == now

    # Even if another urgent insight is added the SAME IST day, daily cap = 1 blocks a second digest
    upsert_insight_preserving_dismissed(INSIGHTS_TABLE, "u1", "DUP-1", insight_type="POSSIBLE_DUPLICATE_PAYMENT", severity="WARNING", data={"title": "Dup", "message": "dup"}, created_at=now)
    res2 = send_daily_alert_digest_for_user("u1", now_iso=now, insights_table=INSIGHTS_TABLE, prefs_table=USER_PREFS_TABLE, usage_counters_table=COUNTERS_TABLE, ses_client=_MockSes())
    assert res2["status"] == "ALREADY_SENT_TODAY"
    assert len(sent_digests) == 1


@mock_aws
def test_api_isolation_recipient_block_rate_limits_and_template_iam(monkeypatch: pytest.MonkeyPatch) -> None:
    ddb = _setup_aws(monkeypatch)
    ddb.Table(EXPENSES_TABLE).put_item(Item={"userId": "u1", "expenseId": "e1", "invoiceDate": "2026-11-10", "vendorName": "Mart", "total": Decimal("500.00"), "status": "CONFIRMED", "currency": "INR"})

    # Reject attempting to supply recipient email in PUT /me/prefs
    bad_put = user_prefs_app.lambda_handler(
        _api_event("PUT", "/me/prefs", "u1", email="u1@example.com", body={"email": "attacker@evil.com", "monthlySummaryOptIn": False}),
        None,
    )
    assert bad_put["statusCode"] == 400

    # Test email strictly targets JWT email and enforces 3/day limit
    sent_to: list[str] = []

    class _CapSes:
        def send_email(self, **kwargs: Any) -> None:
            sent_to.extend(kwargs["Destination"]["ToAddresses"])

    for _ in range(3):
        r = user_prefs_app.lambda_handler(_api_event("POST", "/me/prefs/test-email", "u1", email="u1@example.com"), None, ses_client=_CapSes())
        assert r["statusCode"] == 200
    assert sent_to == ["u1@example.com", "u1@example.com", "u1@example.com"]
    assert user_prefs_app.lambda_handler(_api_event("POST", "/me/prefs/test-email", "u1", email="u1@example.com"), None, ses_client=_CapSes())["statusCode"] == 429

    # On-demand POST /reports/monthly/send generates if missing, enforces 3/day limit, and isolates u2 with 404
    for _ in range(3):
        rs = monthly_app.lambda_handler(_api_event("POST", "/reports/monthly/send", "u1", email="u1@example.com", query={"month": "2026-11"}), None, ses_client=_CapSes())
        assert rs["statusCode"] == 200
    assert monthly_app.lambda_handler(_api_event("POST", "/reports/monthly/send", "u1", email="u1@example.com", query={"month": "2026-11"}), None, ses_client=_CapSes())["statusCode"] == 429
    assert monthly_app.lambda_handler(_api_event("GET", "/reports/monthly", "u2", query={"month": "2026-11"}), None)["statusCode"] == 404

    # IAM checks: SES statements never use wildcard '*' and require identity ARN + ses:FromAddress Condition
    class _CfnLoader(yaml.SafeLoader):
        pass

    for tag in ("!Ref", "!GetAtt", "!Sub"):
        _CfnLoader.add_constructor(tag, lambda loader, node: loader.construct_scalar(node))
    for tag in ("!If", "!Not", "!Equals"):
        _CfnLoader.add_constructor(
            tag,
            lambda loader, node: loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else loader.construct_scalar(node),
        )

    tpl = yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnLoader)
    for fn_name in ("UserPrefsFunction", "DailyRemindersFunction", "MonthlySummaryFunction", "MonthlySummaryApiFunction"):
        stmts = tpl["Resources"][fn_name]["Properties"]["Policies"][0]["Statement"]
        ses_stmts = [s for s in stmts if isinstance(s, dict) and any("ses:" in a for a in s.get("Action", []))]
        if not ses_stmts:
            # !If wraps the dict cleanly inside second element when yaml loader flattens sequence
            ses_stmts = [s[1] for s in stmts if isinstance(s, list) and len(s) > 1 and isinstance(s[1], dict) and any("ses:" in a for a in s[1].get("Action", []))]
        assert ses_stmts, f"Expected scoped SES policy on {fn_name}"
        for ses_stmt in ses_stmts:
            assert ses_stmt["Resource"] != "*"
            assert ":identity/" in str(ses_stmt["Resource"])
            assert ses_stmt["Condition"]["StringEquals"]["ses:FromAddress"] == "SenderEmail"
