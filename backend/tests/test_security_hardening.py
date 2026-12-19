"""Security hardening tests for Feature 10 Part D."""

from __future__ import annotations

import ast
import base64
import importlib.util
import io
import json
import logging
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"
LAYER_PYTHON_DIR = BACKEND_DIR / "layers" / "common" / "python"
FUNCTIONS_DIR = BACKEND_DIR / "functions"
SCRIPTS_DIR = ROOT_DIR / "scripts"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import iam_audit  # noqa: E402
import secret_scan  # noqa: E402
from db import sanitize_for_dynamodb  # noqa: E402
from utils import (  # noqa: E402
    JsonFormatter,
    decode_user_cursor,
    encode_user_cursor,
    safe_log,
)


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


list_expenses_app = _load_mod("f10d_list_expenses", FUNCTIONS_DIR / "list_expenses" / "app.py")
prices_api_app = _load_mod("f10d_prices_api", FUNCTIONS_DIR / "prices_api" / "app.py")
presign_app = _load_mod("f10d_presign_upload", FUNCTIONS_DIR / "presign_upload" / "app.py")
review_app = _load_mod("f10d_review_api", FUNCTIONS_DIR / "review_api" / "app.py")
voice_edit_app = _load_mod("f10d_voice_edit", FUNCTIONS_DIR / "voice_edit" / "app.py")
user_prefs_app = _load_mod("f10d_user_prefs", FUNCTIONS_DIR / "user_prefs" / "app.py")


class _CfnYamlLoader(yaml.SafeLoader):
    pass


for _tag in ("!Ref", "!GetAtt", "!Sub", "!If", "!Equals", "!Not", "!And", "!Or", "!Select", "!Split", "!Join"):
    _CfnYamlLoader.add_constructor(
        _tag,
        lambda loader, node, t=_tag: (
            f"{t}:{loader.construct_scalar(node)}"
            if isinstance(node, yaml.ScalarNode)
            else f"{t}:{json.dumps(loader.construct_sequence(node))}"
            if isinstance(node, yaml.SequenceNode)
            else f"{t}:{json.dumps(loader.construct_mapping(node))}"
        ),
    )


def _load_template() -> dict[str, Any]:
    return yaml.load((ROOT_DIR / "template.yaml").read_text(encoding="utf-8"), Loader=_CfnYamlLoader)


def _http_event(
    user_id: str,
    path: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    query: dict[str, str] | None = None,
    path_params: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "requestContext": {
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"sub": user_id, "email": f"{user_id}@example.com"}}},
        },
        "rawPath": path,
        "queryStringParameters": query or {},
        "pathParameters": path_params or {},
        "body": json.dumps(body) if body is not None else "",
    }


def test_all_http_routes_require_jwt_unless_explicitly_public() -> None:
    """Every HttpApi route in template.yaml must use CognitoAuthorizer unless in public_routes.json."""
    tpl = _load_template()
    pub_cfg = json.loads((BACKEND_DIR / "config" / "public_routes.json").read_text(encoding="utf-8"))
    public_routes = set(pub_cfg.get("publicRoutes") or [])

    api_auth = tpl["Resources"]["ReceiptApi"]["Properties"]["Auth"]
    assert api_auth["DefaultAuthorizer"] == "CognitoAuthorizer"
    assert "CognitoAuthorizer" in api_auth["Authorizers"]

    route_count = 0
    for res_name, res in tpl["Resources"].items():
        if res.get("Type") != "AWS::Serverless::Function":
            continue
        events = (res.get("Properties") or {}).get("Events") or {}
        for evt_name, evt in events.items():
            if not isinstance(evt, dict) or evt.get("Type") != "HttpApi":
                continue
            route_count += 1
            props = evt.get("Properties") or {}
            method = str(props.get("Method") or "").upper()
            path = str(props.get("Path") or "")
            route_sig = f"{method} {path}"
            auth = props.get("Auth") or {}
            authorizer = auth.get("Authorizer")
            if authorizer == "NONE":
                assert route_sig in public_routes, (
                    f"{res_name}.{evt_name} ({route_sig}) disables auth without being listed in public_routes.json"
                )
    assert route_count >= 30


def test_template_cors_tls_cognito_and_deletion_protection_hardening() -> None:
    tpl = _load_template()
    resources = tpl["Resources"]

    # Explicit CORS origins (no wildcard '*')
    api_cors = resources["ReceiptApi"]["Properties"]["CorsConfiguration"]
    assert "*" not in str(api_cors["AllowOrigins"])
    assert "*" not in str(api_cors["AllowHeaders"])

    bucket_props = resources["ReceiptsBucket"]["Properties"]
    assert bucket_props["OwnershipControls"]["Rules"][0]["ObjectOwnership"] == "BucketOwnerEnforced"
    pab = bucket_props["PublicAccessBlockConfiguration"]
    assert all(bool(pab[k]) for k in ("BlockPublicAcls", "BlockPublicPolicy", "IgnorePublicAcls", "RestrictPublicBuckets"))
    for rule in bucket_props["CorsConfiguration"]["CorsRules"]:
        assert "*" not in str(rule["AllowedOrigins"])
        assert "*" not in str(rule["AllowedHeaders"])

    # TLS-only bucket policy
    bpol_stmts = resources["ReceiptsBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    assert any(
        s.get("Effect") == "Deny"
        and (s.get("Condition") or {}).get("Bool", {}).get("aws:SecureTransport") in (False, "false")
        for s in bpol_stmts
    )

    # Cognito client & MFA & token lifetimes
    pool_props = resources["CognitoUserPool"]["Properties"]
    assert "MfaConfiguration" in pool_props
    client_props = resources["CognitoUserPoolClient"]["Properties"]
    assert client_props["GenerateSecret"] is False
    assert client_props["PreventUserExistenceErrors"] == "ENABLED"
    assert client_props["AccessTokenValidity"] == 60
    assert client_props["IdTokenValidity"] == 60
    assert client_props["RefreshTokenValidity"] == 30

    # All DynamoDB tables support DeletionProtection toggle
    for res_name, res in resources.items():
        if res.get("Type") == "AWS::DynamoDB::Table":
            assert "DeletionProtectionEnabled" in res["Properties"], f"{res_name} missing DeletionProtectionEnabled"


@mock_aws
def test_pagination_cursors_bound_to_user_and_reject_tampering(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("EXPENSES_TABLE", "sec-expenses")
    monkeypatch.setenv("PRICE_ITEMS_TABLE", "sec-price-items")
    monkeypatch.setenv("PRICE_OBSERVATIONS_TABLE", "sec-price-obs")

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    exp_tbl = ddb.create_table(
        TableName="sec-expenses",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "invoiceDate", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "expenseId", "KeyType": "RANGE"}],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByDate",
                "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "invoiceDate", "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    pi_tbl = ddb.create_table(
        TableName="sec-price-items",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "itemKey", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "itemKey", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName="sec-price-obs",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "obsKey", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "obsKey", "KeyType": "RANGE"}],
    )

    for i in range(4):
        exp_tbl.put_item(
            Item=sanitize_for_dynamodb(
                {
                    "userId": "user-a",
                    "expenseId": f"e-{i}",
                    "vendorName": f"Shop {i}",
                    "invoiceDate": f"2026-05-0{i + 1}",
                    "createdAt": f"2026-05-0{i + 1}T10:00:00Z",
                    "total": Decimal("100.00"),
                    "currency": "INR",
                    "status": "CONFIRMED",
                }
            )
        )
        pi_tbl.put_item(
            Item=sanitize_for_dynamodb(
                {"userId": "user-a", "itemKey": f"milk-{i}", "displayName": f"Milk {i}", "lastDate": "2026-05-01"}
            )
        )

    # Low-level helper rejects cross-user & tampered cursors
    c = encode_user_cursor({"offset": 2}, "user-a")
    assert decode_user_cursor(c, "user-a")["offset"] == 2
    with pytest.raises(ValueError):
        decode_user_cursor(c, "user-b")
    unsigned = base64.urlsafe_b64encode(b'{"offset":2,"uid":"user-a"}').decode("ascii")
    with pytest.raises(ValueError):
        decode_user_cursor(unsigned, "user-a")

    # GET /expenses returns cursor for user-a, succeeds for user-a, returns 400 for user-b or tamper
    res_a = list_expenses_app.lambda_handler(_http_event("user-a", "/expenses", query={"limit": "2"}), None)
    assert res_a["statusCode"] == 200
    cursor_a = json.loads(res_a["body"])["cursor"]
    assert cursor_a

    ok_page2 = list_expenses_app.lambda_handler(
        _http_event("user-a", "/expenses", query={"limit": "2", "cursor": cursor_a}),
        None,
    )
    assert ok_page2["statusCode"] == 200

    cross_exp = list_expenses_app.lambda_handler(
        _http_event("user-b", "/expenses", query={"limit": "2", "cursor": cursor_a}),
        None,
    )
    assert cross_exp["statusCode"] == 400

    tampered_exp = list_expenses_app.lambda_handler(
        _http_event("user-a", "/expenses", query={"limit": "2", "cursor": cursor_a[:-4] + "ZZZZ"}),
        None,
    )
    assert tampered_exp["statusCode"] == 400

    # GET /prices/items returns cursor for user-a, rejects user-b or tampered cursor with 400
    pres_a = prices_api_app.lambda_handler(_http_event("user-a", "/prices/items", query={"limit": "2"}), None)
    assert pres_a["statusCode"] == 200
    pcursor_a = json.loads(pres_a["body"])["nextCursor"]
    assert pcursor_a

    cross_price = prices_api_app.lambda_handler(
        _http_event("user-b", "/prices/items", query={"limit": "2", "cursor": pcursor_a}),
        None,
    )
    assert cross_price["statusCode"] == 400


@mock_aws
def test_pii_sentinels_never_logged_across_handlers_and_static_hygiene(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Assert PII sentinel strings never reach logs, and backend code has no print() calls or raw PII log keys."""
    # 1. Static AST audit across backend/functions & backend/layers
    forbidden_extra_keys = {"vendorname", "notes", "transcript", "tags", "email", "lineitems", "rawtext", "event", "body"}
    for py_path in list((BACKEND_DIR / "functions").rglob("*.py")) + list((BACKEND_DIR / "layers" / "common").rglob("*.py")):
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
                pytest.fail(f"Forbidden print() call in {py_path.relative_to(ROOT_DIR)}:{node.lineno}")
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "extra" and isinstance(kw.value, ast.Dict):
                        for key_node in kw.value.keys:
                            if isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
                                assert key_node.value.lower() not in forbidden_extra_keys, (
                                    f"Forbidden PII extra key '{key_node.value}' in {py_path.relative_to(ROOT_DIR)}:{node.lineno}"
                                )

    # 2. Runtime sentinel test on JsonFormatter + safe_log + API handlers
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(JsonFormatter())
    root_log = logging.getLogger("sentinel_test")
    root_log.handlers = [handler]
    root_log.setLevel(logging.INFO)

    sentinels = [
        "SENTINEL_VENDOR_XYZ",
        "SENTINEL_NOTE_987",
        "SENTINEL_TRANSCRIPT_654",
        "SENTINEL_TAG_555",
        "sentinel_email_789@example.com",
        "SENTINEL_FILENAME_321.pdf",
    ]
    safe_log(
        root_log,
        "info",
        "Action with ?key=AIzaSyFakeSecretKey1234567890ABCDEF",  # secret-scan:allow
        extra={
            "userId": "u1",
            "vendorName": "SENTINEL_VENDOR_XYZ",
            "notes": "SENTINEL_NOTE_987",
            "transcript": "SENTINEL_TRANSCRIPT_654",
            "tags": ["SENTINEL_TAG_555"],
            "email": "sentinel_email_789@example.com",
            "fileName": "SENTINEL_FILENAME_321.pdf",
            "safeCount": 3,
        },
    )
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    for tbl_name, pk, sk in [
        ("sec2-receipts", "userId", "receiptId"),
        ("sec2-cats", "userId", "categoryName"),
        ("sec2-corr", "userId", "vendorKey"),
        ("sec2-cnt", "userId", "counterKey"),
        ("sec2-hashes", "userId", "sha256"),
    ]:
        ddb.create_table(
            TableName=tbl_name,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": pk, "AttributeType": "S"},
                {"AttributeName": sk, "AttributeType": "S"},
            ],
            KeySchema=[{"AttributeName": pk, "KeyType": "HASH"}, {"AttributeName": sk, "KeyType": "RANGE"}],
        )
    ddb.create_table(
        TableName="sec2-expenses",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "dupHash", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "expenseId", "KeyType": "RANGE"}],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByDupHash",
                "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "dupHash", "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ],
    )
    ddb.create_table(
        TableName="sec2-prefs",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
    )
    ddb.Table("sec2-expenses").put_item(
        Item=sanitize_for_dynamodb(
            {
                "userId": "u1",
                "expenseId": "exp-1",
                "vendorName": "SENTINEL_VENDOR_XYZ",
                "notes": "SENTINEL_NOTE_987",
                "tags": ["SENTINEL_TAG_555"],
                "total": Decimal("100.00"),
                "invoiceDate": "2026-05-01",
                "createdAt": "2026-05-01T10:00:00Z",
                "status": "NEEDS_REVIEW",
                "version": 1,
            }
        )
    )
    monkeypatch.setenv("RECEIPTS_BUCKET", "sec2-bucket")
    monkeypatch.setenv("RECEIPTS_TABLE", "sec2-receipts")
    monkeypatch.setenv("EXPENSES_TABLE", "sec2-expenses")
    monkeypatch.setenv("CATEGORIES_TABLE", "sec2-cats")
    monkeypatch.setenv("CORRECTIONS_TABLE", "sec2-corr")
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", "sec2-cnt")
    monkeypatch.setenv("RECEIPT_HASHES_TABLE", "sec2-hashes")
    monkeypatch.setenv("USER_PREFS_TABLE", "sec2-prefs")
    monkeypatch.setenv("MAX_UPLOADS_PER_USER_PER_DAY", "200")
    monkeypatch.setenv("PRESIGN_RATE_PER_MINUTE", "30")
    monkeypatch.setenv("LLM_PROVIDER", "bedrock")

    # Attach capture handler to each Lambda logger
    for mod in (presign_app, review_app, list_expenses_app, voice_edit_app, user_prefs_app):
        mod.logger.addHandler(handler)

    presign_app.lambda_handler(
        _http_event(
            "u1",
            "/receipts/presign",
            method="POST",
            body={
                "fileName": "SENTINEL_FILENAME_321.pdf",
                "contentType": "application/pdf",
                "fileSize": 1024,
            },
        ),
        None,
    )
    review_app.lambda_handler(
        _http_event(
            "u1",
            "/expenses/exp-1",
            method="PATCH",
            path_params={"expenseId": "exp-1"},
            body={
                "version": 1,
                "vendorName": "SENTINEL_VENDOR_XYZ",
                "notes": "SENTINEL_NOTE_987",
                "tags": ["SENTINEL_TAG_555"],
            },
        ),
        None,
    )
    voice_edit_app.lambda_handler(
        _http_event(
            "u1",
            "/expenses/exp-1/voice-edit",
            method="POST",
            path_params={"expenseId": "exp-1"},
            body={"transcript": "SENTINEL_TRANSCRIPT_654 total is 150", "locale": "en-IN"},
        ),
        None,
    )
    user_prefs_app.lambda_handler(
        {
            "requestContext": {
                "http": {"method": "GET"},
                "authorizer": {"jwt": {"claims": {"sub": "u1", "email": "sentinel_email_789@example.com"}}},
            },
            "rawPath": "/me/prefs",
        },
        None,
    )

    emitted = buf.getvalue() + "\n" + caplog.text
    for token in sentinels:
        assert token not in emitted, f"PII sentinel '{token}' leaked into logs:\n{emitted}"
    assert "AIzaSyFakeSecretKey1234567890ABCDEF" not in emitted  # secret-scan:allow


def test_iam_audit_secret_scan_and_pinned_requirements() -> None:
    rows, violations = iam_audit.audit_template(ROOT_DIR / "template.yaml")
    assert len(rows) >= 120
    assert violations == [], f"IAM violations found: {violations}"

    findings = secret_scan.run_scan(include_history=False)
    assert findings == [], f"Secret scan findings: {findings}"

    unpinned_re = re.compile(r"^[A-Za-z0-9_.-]+\s*(?:>=|<=|~=|>|<|!=)?\s*(?!==)")
    for req_file in (BACKEND_DIR / "functions").rglob("requirements.txt"):
        for raw_line in req_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            assert "==" in line, f"Unpinned requirement '{line}' in {req_file.relative_to(ROOT_DIR)}"
            assert not any(op in line for op in (">=", "<=", "~=")), (
                f"Loose version range '{line}' in {req_file.relative_to(ROOT_DIR)}"
            )
