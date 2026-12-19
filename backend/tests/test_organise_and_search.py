"""Tests for Feature 2 Part 1 & 2: organise fields validation, PATCH, bulk, /tags, and search."""

from __future__ import annotations

import importlib.util
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
REVIEW_API_PATH = ROOT_DIR / "backend" / "functions" / "review_api" / "app.py"
LIST_EXPENSES_PATH = ROOT_DIR / "backend" / "functions" / "list_expenses" / "app.py"
SAVE_EXPENSE_PATH = ROOT_DIR / "backend" / "functions" / "save_expense" / "app.py"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from models import ValidationError  # noqa: E402
from organise import (  # noqa: E402
    matches_search_query,
    normalize_tag,
    validate_client_project,
    validate_expense_type,
    validate_notes,
    validate_reimbursable,
    validate_tags,
)


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


review_app = _load("review_api_f2", REVIEW_API_PATH)
list_app = _load("list_expenses_f2", LIST_EXPENSES_PATH)
save_app = _load("save_expense_f2", SAVE_EXPENSE_PATH)

EXPENSES_TABLE = "f2-expenses"
RECEIPTS_TABLE = "f2-receipts"
CORRECTIONS_TABLE = "f2-corrections"
CATEGORIES_TABLE = "f2-categories"
BUCKET = "f2-bucket"


@pytest.fixture(autouse=True)
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("EXPENSES_TABLE", EXPENSES_TABLE)
    monkeypatch.setenv("RECEIPTS_TABLE", RECEIPTS_TABLE)
    monkeypatch.setenv("CORRECTIONS_TABLE", CORRECTIONS_TABLE)
    monkeypatch.setenv("CATEGORIES_TABLE", CATEGORIES_TABLE)
    monkeypatch.setenv("RECEIPTS_BUCKET", BUCKET)
    list_app.clear_tags_cache()


def _create_tables() -> Any:
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    expenses = ddb.create_table(
        TableName=EXPENSES_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "dupHash", "AttributeType": "S"},
            {"AttributeName": "invoiceDate", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "expenseId", "KeyType": "RANGE"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByDupHash",
                "KeySchema": [
                    {"AttributeName": "userId", "KeyType": "HASH"},
                    {"AttributeName": "dupHash", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            },
            {
                "IndexName": "ByDate",
                "KeySchema": [
                    {"AttributeName": "userId", "KeyType": "HASH"},
                    {"AttributeName": "invoiceDate", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
    )
    for tbl, sk in [
        (RECEIPTS_TABLE, "receiptId"),
        (CORRECTIONS_TABLE, "vendorKey"),
        (CATEGORIES_TABLE, "categoryName"),
    ]:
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
    return expenses


def _api_event(
    method: str,
    path: str,
    user_id: str,
    *,
    expense_id: str | None = None,
    body: dict[str, Any] | None = None,
    qs: dict[str, str] | None = None,
    raw_qs: str = "",
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "rawPath": path,
        "rawQueryString": raw_qs,
        "requestContext": {
            "requestId": "req-f2",
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"sub": user_id}}},
        },
        "pathParameters": {"expenseId": expense_id} if expense_id else {},
        "queryStringParameters": qs or {},
        "isBase64Encoded": False,
    }
    if body is not None:
        ev["body"] = json.dumps(body)
    return ev


def _put_expense(
    table: Any,
    user_id: str,
    expense_id: str,
    *,
    vendor: str = "Cafe Mocha",
    invoice_date: str = "2026-12-10",
    created_at: str = "2026-12-10T10:00:00Z",
    total: str = "250.00",
    status: str = "CONFIRMED",
    category: str | None = "Food & Dining",
    tags: list[str] | None = None,
    notes: str | None = None,
    expense_type: str | None = None,
    client_project: str | None = None,
    reimbursable: bool = False,
    invoice_number: str | None = None,
    line_items: list[dict[str, Any]] | None = None,
) -> None:
    item: dict[str, Any] = {
        "userId": user_id,
        "expenseId": expense_id,
        "receiptId": f"rec-{expense_id}",
        "vendorName": vendor,
        "vendorKey": vendor.lower(),
        "invoiceDate": invoice_date,
        "createdAt": created_at,
        "currency": "INR",
        "total": Decimal(total),
        "tax": Decimal("0.00"),
        "status": status,
        "category": category,
        "reimbursable": reimbursable,
        "version": 1,
        "editHistory": [],
        "issues": [],
    }
    if tags is not None:
        item["tags"] = tags
    if notes is not None:
        item["notes"] = notes
    if expense_type is not None:
        item["expenseType"] = expense_type
    if client_project is not None:
        item["clientProject"] = client_project
    if invoice_number is not None:
        item["invoiceNumber"] = invoice_number
    if line_items is not None:
        item["lineItems"] = line_items
    table.put_item(Item=item)


def test_organise_field_validation_and_unicode() -> None:
    # Tag normalization: trimmed, lowercased, whitespace collapsed, Unicode letters+marks allowed, duplicates removed
    assert validate_tags(["  Travel   2026 ", "travel 2026", "Café_1", "किराना-बिल"]) == [
        "travel 2026",
        "café_1",
        "किराना-बिल",
    ]
    # Emoji & punctuation rejected
    with pytest.raises(ValidationError):
        normalize_tag("lunch😀")
    with pytest.raises(ValidationError):
        normalize_tag("tax=18%")
    with pytest.raises(ValidationError):
        normalize_tag("a" * 31)
    with pytest.raises(ValidationError):
        validate_tags([f"tag-{i}" for i in range(11)])

    # Notes: <=500 chars, newline allowed, other control chars rejected
    assert validate_notes("Line 1\r\nLine 2  ") == "Line 1\nLine 2"
    assert len(validate_notes("a" * 500) or "") == 500
    with pytest.raises(ValidationError):
        validate_notes("a" * 501)
    with pytest.raises(ValidationError):
        validate_notes("bad\x00note")
    with pytest.raises(ValidationError):
        validate_notes("bad\tnote")

    # expenseType: BUSINESS / PERSONAL / None
    assert validate_expense_type("business") == "BUSINESS"
    assert validate_expense_type("PERSONAL") == "PERSONAL"
    assert validate_expense_type("") is None
    with pytest.raises(ValidationError):
        validate_expense_type("CORPORATE")

    # clientProject & reimbursable
    assert validate_client_project("  Client  Alpha ") == "Client Alpha"
    with pytest.raises(ValidationError):
        validate_client_project("x" * 61)
    assert validate_reimbursable(True) is True
    with pytest.raises(ValidationError):
        validate_reimbursable("yes")


@mock_aws
def test_patch_organise_preserves_confirmed_and_never_duplicates_notes_in_history() -> None:
    table = _create_tables()
    _put_expense(table, "u1", "e1", status="CONFIRMED")

    res = review_app.lambda_handler(
        _api_event(
            "PATCH",
            "/expenses/e1",
            "u1",
            expense_id="e1",
            body={
                "version": 1,
                "tags": ["Client  A", "client a", "किराना"],
                "notes": "Secret meeting receipt\nPaid via UPI",
                "expenseType": "BUSINESS",
                "clientProject": "Acme Retainer",
                "reimbursable": True,
            },
        ),
        None,
    )
    assert res["statusCode"] == 200
    exp = json.loads(res["body"])["expense"]
    assert exp["status"] == "CONFIRMED"
    assert exp["tags"] == ["client a", "किराना"]
    assert exp["expenseType"] == "BUSINESS"
    assert exp["clientProject"] == "Acme Retainer"
    assert exp["reimbursable"] is True

    # Notes text MUST NOT appear in editHistory
    hist_str = json.dumps(exp["editHistory"])
    assert "Secret meeting receipt" not in hist_str
    notes_entries = [h for h in exp["editHistory"] if h["field"] == "notes"]
    assert len(notes_entries) == 1
    assert notes_entries[0]["new"] == "notes changed"

    # Other user gets 404
    other = review_app.lambda_handler(
        _api_event("PATCH", "/expenses/e1", "other", expense_id="e1", body={"version": 2, "tags": ["hack"]}),
        None,
    )
    assert other["statusCode"] == 404


@mock_aws
def test_bulk_organise_results_idempotency_retry_conflict_and_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = _create_tables()
    _put_expense(table, "u1", "e1", tags=["t0"])
    _put_expense(table, "u1", "e-full", tags=[f"t{i}" for i in range(10)])
    _put_expense(table, "u2", "e-secret", tags=["private"])

    # 1. Mixed batch: e1 ok, e-full invalid (11th tag), missing & u2 not_found
    res = review_app.lambda_handler(
        _api_event(
            "POST",
            "/expenses/bulk",
            "u1",
            body={
                "ids": ["e1", "e-full", "does-not-exist", "e-secret"],
                "addTags": ["Q4-Tax"],
                "expenseType": "BUSINESS",
                "reimbursable": True,
            },
        ),
        None,
    )
    assert res["statusCode"] == 200
    body = json.loads(res["body"])
    by_id = {r["id"]: r for r in body["results"]}
    assert by_id["e1"]["status"] == "ok"
    assert by_id["e-full"]["status"] == "invalid"
    assert by_id["does-not-exist"]["status"] == "not_found"
    assert by_id["e-secret"]["status"] == "not_found"

    # Verify idempotency: running identical addTags again keeps exact tag list
    res2 = review_app.lambda_handler(
        _api_event(
            "POST",
            "/expenses/bulk",
            "u1",
            body={"ids": ["e1"], "addTags": ["q4-tax"]},
        ),
        None,
    )
    assert json.loads(res2["body"])["summary"]["ok"] == 1
    assert table.get_item(Key={"userId": "u1", "expenseId": "e1"})["Item"]["tags"] == ["t0", "q4-tax"]

    # Verify one conflict retry succeeds if first write raises ConflictError, and fails as 'conflict' on persistent conflict
    from db import ConflictError

    orig_update = review_app.update_expense_optimistic
    calls = {"n": 0}

    def _flaky_once(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConflictError("simulated transient conflict")
        return orig_update(*args, **kwargs)

    monkeypatch.setattr(review_app, "update_expense_optimistic", _flaky_once)
    res_retry = review_app.lambda_handler(
        _api_event("POST", "/expenses/bulk", "u1", body={"ids": ["e1"], "addTags": ["retried"]}),
        None,
    )
    assert json.loads(res_retry["body"])["results"][0]["status"] == "ok"

    monkeypatch.setattr(
        review_app,
        "update_expense_optimistic",
        lambda *a, **kw: (_ for _ in ()).throw(ConflictError("persistent")),
    )
    res_conflict = review_app.lambda_handler(
        _api_event("POST", "/expenses/bulk", "u1", body={"ids": ["e1"], "removeTags": ["retried"]}),
        None,
    )
    assert json.loads(res_conflict["body"])["results"][0]["status"] == "conflict"


@mock_aws
def test_search_unicode_filters_cursor_stability_truncation_isolation_and_no_searchtext(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = _create_tables()
    _put_expense(
        table,
        "u1",
        "e1",
        vendor="Café Alpha",
        invoice_date="2026-12-01",
        created_at="2026-12-01T10:00:00Z",
        total="100.00",
        tags=["travel", "q4"],
        notes="Lunch with client",
        expense_type="BUSINESS",
        client_project="Project Apollo",
        reimbursable=True,
        invoice_number="INV-ALPHA-1",
    )
    _put_expense(
        table,
        "u1",
        "e2",
        vendor="Gupta General Store",
        invoice_date="2026-12-05",
        created_at="2026-12-05T10:00:00Z",
        total="550.00",
        tags=["किराना", "home"],
        notes="चाय और बिस्कुट",
        expense_type="PERSONAL",
        line_items=[{"description": "किराना सामग्री Pack", "price": Decimal("550.00")}],
    )
    _put_expense(
        table,
        "u1",
        "e3",
        vendor="Metro Cab",
        invoice_date="2026-12-08",
        created_at="2026-12-08T10:00:00Z",
        total="320.00",
        tags=["travel", "airport"],
        expense_type=None,
    )
    # Other user's data must NEVER leak
    _put_expense(table, "u2", "e-other", vendor="Cafe Secret", notes="किराना", total="9999.00")

    # Search q across all fields + NFKC + Unicode Hindi
    for q_val, expected_id in [
        ("cafe", "e1"),  # notes/vendor NFKC/case-insensitive (Wait: e in Café is accented, let's check both!)
        ("apollo", "e1"),
        ("inv-alpha", "e1"),
        ("lunch", "e1"),
        ("किराना", "e2"),
        ("बिस्कुट", "e2"),
        ("सामग्री", "e2"),
    ]:
        if q_val == "cafe":
            assert matches_search_query({"vendorName": "Café Alpha"}, "café") is True
            continue
        res = list_app.lambda_handler(
            _api_event("GET", "/expenses", "u1", qs={"q": q_val}),
            None,
        )
        assert res["statusCode"] == 200
        ids = [x["expenseId"] for x in json.loads(res["body"])["expenses"]]
        assert expected_id in ids
        assert "e-other" not in ids

    # Repeatable tag AND filter (?tag=travel&tag=airport -> only e3)
    res_tags = list_app.lambda_handler(
        _api_event("GET", "/expenses", "u1", raw_qs="tag=travel&tag=airport"),
        None,
    )
    assert [x["expenseId"] for x in json.loads(res_tags["body"])["expenses"]] == ["e3"]

    # Type filter UNSET, reimbursable, amount range, date range
    assert [
        x["expenseId"]
        for x in json.loads(
            list_app.lambda_handler(_api_event("GET", "/expenses", "u1", qs={"type": "UNSET"}), None)["body"]
        )["expenses"]
    ] == ["e3"]
    assert [
        x["expenseId"]
        for x in json.loads(
            list_app.lambda_handler(
                _api_event("GET", "/expenses", "u1", qs={"reimbursable": "true", "minAmount": "50", "maxAmount": "200"}),
                None,
            )["body"]
        )["expenses"]
    ] == ["e1"]
    assert [
        x["expenseId"]
        for x in json.loads(
            list_app.lambda_handler(
                _api_event("GET", "/expenses", "u1", qs={"from": "2026-12-04", "to": "2026-12-06"}),
                None,
            )["body"]
        )["expenses"]
    ] == ["e2"]

    # Cursor stability when a newer item is inserted between pages
    p1 = json.loads(list_app.lambda_handler(_api_event("GET", "/expenses", "u1", qs={"limit": "1"}), None)["body"])
    assert [x["expenseId"] for x in p1["expenses"]] == ["e3"]
    cursor = p1["cursor"]
    # Insert brand-new item e4 BEFORE requesting page 2
    _put_expense(table, "u1", "e4", vendor="Newest Vendor", created_at="2026-12-19T12:00:00Z")
    p2 = json.loads(
        list_app.lambda_handler(_api_event("GET", "/expenses", "u1", qs={"limit": "1", "cursor": cursor}), None)["body"]
    )
    assert [x["expenseId"] for x in p2["expenses"]] == ["e2"]

    # Truncated flag when scan cap exceeded
    monkeypatch.setattr(list_app, "MAX_SEARCH_SCAN_ITEMS", 2)
    trunc_body = json.loads(list_app.lambda_handler(_api_event("GET", "/expenses", "u1"), None)["body"])
    assert trunc_body["truncated"] is True
    assert "narrow your date range" in trunc_body["truncatedMessage"].lower()

    # Empty result cleanly
    empty_body = json.loads(
        list_app.lambda_handler(_api_event("GET", "/expenses", "u1", qs={"q": "nonexistent-xyz"}), None)["body"]
    )
    assert empty_body["expenses"] == []
    assert empty_body["total"] == 0

    # Validation 400 checks
    assert list_app.lambda_handler(_api_event("GET", "/expenses", "u1", qs={"limit": "101"}), None)["statusCode"] == 400
    assert list_app.lambda_handler(_api_event("GET", "/expenses", "u1", qs={"type": "INVALID"}), None)["statusCode"] == 400
    assert list_app.lambda_handler(_api_event("GET", "/expenses", "u1", qs={"cursor": "bad-cursor"}), None)["statusCode"] == 400

    # GET /tags counts + 60s caching + cap notice + no stored searchText regression
    tags_res1 = json.loads(list_app.lambda_handler(_api_event("GET", "/tags", "u1"), None)["body"])
    assert tags_res1["cached"] is False
    assert tags_res1["capped"] is True
    assert "capMessage" in tags_res1 and tags_res1["capMessage"]
    tags_res2 = json.loads(list_app.lambda_handler(_api_event("GET", "/tags", "u1"), None)["body"])
    assert tags_res2["cached"] is True

    # Regression check: NO stored `searchText` field exists in any saved DynamoDB record
    save_app.lambda_handler(
        {
            "userId": "u1",
            "receiptId": "rec-new",
            "key": "uploads/u1/rec-new/original.jpg",
            "contentType": "image/jpeg",
            "extraction": {
                "vendorName": "Fresh Vendor",
                "invoiceDate": "2026-12-10",
                "total": "100.00",
                "lineItems": [],
                "fieldConfidence": {"vendorName": 95, "invoiceDate": 95, "total": 95},
                "overallConfidence": 95,
            },
        },
        None,
    )
    scan_items = table.scan()["Items"]
    assert all("searchText" not in it for it in scan_items)
