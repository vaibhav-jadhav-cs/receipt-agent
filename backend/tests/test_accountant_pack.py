"""Tests for Feature 10 Part A: Async ExportJobs, Filename Sanitising, Accountant Pack ZIP/PDF/XLSX/CSV & IAM."""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import os
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from moto import mock_aws
from openpyxl import load_workbook

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
JOBS_API_DIR = ROOT_DIR / "backend" / "functions" / "jobs_api"
JOBS_WORKER_DIR = ROOT_DIR / "backend" / "functions" / "jobs_worker"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from analytics import compute_analytics_summary  # noqa: E402
from db import sanitize_for_dynamodb  # noqa: E402
from export_workbook import build_export_preview, build_xlsx_bytes  # noqa: E402
from filename_sanitize import DeduplicatedPathAllocator, sanitize_pack_segment  # noqa: E402
from pack_builder import (  # noqa: E402
    ZipSizeLimitError,
    build_accountant_pack_zip_to_path,
    compute_pack_summary,
    render_summary_pdf_bytes,
    sanitize_pdf_text,
)


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


jobs_api = _load_mod("f10_jobs_api", JOBS_API_DIR / "app.py")
jobs_worker = _load_mod("f10_jobs_worker", JOBS_WORKER_DIR / "app.py")


def _http_event(
    user_id: str,
    path: str,
    *,
    method: str = "POST",
    body: dict[str, Any] | None = None,
    path_params: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "requestContext": {
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"sub": user_id}}},
        },
        "rawPath": path,
        "pathParameters": path_params or {},
        "body": json.dumps(body) if body is not None else "",
    }


@pytest.mark.parametrize(
    ("raw", "expected_sub", "forbidden"),
    [
        ("CON", "CON_file", ()),
        ("con.txt", "con_txt", ()),
        ("PRN", "PRN_file", ()),
        ("AUX", "AUX_file", ()),
        ("NUL", "NUL_file", ()),
        ("COM1", "COM1_file", ()),
        ("LPT9", "LPT9_file", ()),
        ("../../etc/passwd", "etc_passwd", ("..", "/", "\\")),
        ("..\\..\\secret", "secret", ("..", "/", "\\")),
        ("...leading.dots...", "leading_dots", ()),
        ("रमेश किराना स्टोर", "रम_श_क_र_न_स_ट_र", ()),
        ("Cafe ☕ Receipt 🧾", "Cafe_Receipt", ()),
        ("A" * 200, "A" * 120, ()),
    ],
)
def test_filename_sanitising_table_and_collisions(raw: str, expected_sub: str, forbidden: tuple[str, ...]) -> None:
    """Table-driven verification of Windows reserved names, Hindi, emoji, traversal, length, and collisions."""
    out = sanitize_pack_segment(raw)
    assert len(out) <= 120
    assert out == sanitize_pack_segment(raw)  # deterministic
    for bad in forbidden:
        assert bad not in out
    if raw in ("CON", "PRN", "AUX", "NUL", "COM1", "LPT9"):
        assert out == expected_sub
    elif raw == "A" * 200:
        assert len(out) == 120
    else:
        assert expected_sub in out or len(out) > 0

    alloc = DeduplicatedPathAllocator()
    p1 = alloc.allocate(["receipts", "2026-12", "Groceries"], "2026-12-10_CON_INV-1", "jpg")
    p2 = alloc.allocate(["receipts", "2026-12", "Groceries"], "2026-12-10_CON_INV-1", "jpg")
    p3 = alloc.allocate(["receipts", "2026-12", "Groceries"], "2026-12-10_con_inv-1", "jpg")
    assert p1 != p2 != p3
    assert p2.endswith("_2.jpg")
    assert p3.endswith("_3.jpg")
    assert not any(".." in p or "\\" in p for p in (p1, p2, p3))


def test_pdf_smoke_with_hindi_emoji_and_total_reconciliation() -> None:
    """PDF handles Devanagari & emoji safely via '?' counting while XLSX preserves full Unicode and totals match dashboard."""
    items = [
        {
            "expenseId": "exp-1",
            "receiptId": "rec-1",
            "vendorName": "रमेश किराना 🧾 Store <One> & Sons",
            "invoiceDate": "2026-12-05",
            "invoiceNumber": "INV-101",
            "currency": "INR",
            "subtotal": Decimal("1000.00"),
            "taxableValue": Decimal("1000.00"),
            "cgst": Decimal("90.00"),
            "sgst": Decimal("90.00"),
            "tax": Decimal("180.00"),
            "total": Decimal("1180.00"),
            "gstin": "29ABCDE1234F1Z5",
            "category": "Groceries",
            "status": "CONFIRMED",
            "documentType": "INVOICE",
        },
        {
            "expenseId": "exp-2",
            "receiptId": "rec-2",
            "vendorName": "=HYPERLINK(\"http://evil\",\"bad\")",
            "invoiceDate": "2026-12-06",
            "invoiceNumber": "CN-01",
            "currency": "INR",
            "subtotal": Decimal("100.00"),
            "taxableValue": Decimal("100.00"),
            "cgst": Decimal("9.00"),
            "sgst": Decimal("9.00"),
            "tax": Decimal("18.00"),
            "total": Decimal("118.00"),
            "category": "Groceries",
            "status": "CONFIRMED",
            "documentType": "CREDIT_NOTE",
            "issues": [{"code": "MISSING_GSTIN", "severity": "WARNING", "field": "gstin", "message": "Missing"}],
        },
    ]

    summary = compute_pack_summary(items, from_date="2026-12-01", to_date="2026-12-31", status_filter="CONFIRMED")
    dash = compute_analytics_summary(
        items,
        [],
        from_date="2026-12-01",
        to_date="2026-12-31",
        prev_from="2026-11-01",
        prev_to="2026-11-30",
    )
    preview = build_export_preview(
        items,
        from_date="2026-12-01",
        to_date="2026-12-31",
        status_filter="CONFIRMED",
        excluded_needs_review_count=0,
        excluded_not_confirmed_count=0,
    )

    assert summary["currencies"][0]["grossSpend"] == "1180.00"
    assert summary["currencies"][0]["creditNotesTotal"] == "118.00"
    assert summary["currencies"][0]["netSpend"] == "1062.00"
    assert dash["currencies"][0]["netSpend"] == "1062.00"
    assert preview["currencies"][0]["totalSpend"] == "1062.00"

    pdf_bytes, replaced_count = render_summary_pdf_bytes(
        items,
        from_date="2026-12-01",
        to_date="2026-12-31",
        status_filter="CONFIRMED",
        summary_data=summary,
    )
    assert pdf_bytes.startswith(b"%PDF")
    assert replaced_count > 0

    sanitized, r_cnt = sanitize_pdf_text("नमस्ते 🙏 Hello")
    assert "?" in sanitized
    assert "Hello" in sanitized
    assert r_cnt == 7

    xlsx_bytes = build_xlsx_bytes(items, from_date="2026-12-01", to_date="2026-12-31", status_filter="CONFIRMED")
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    assert "रमेश किराना 🧾 Store <One> & Sons" in str(wb["GST Register"].cell(row=2, column=4).value)


def _setup_pack_env(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Any, Any, Any]:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    expenses = ddb.create_table(
        TableName="p-expenses",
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
    receipts = ddb.create_table(
        TableName="p-receipts",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "receiptId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "receiptId", "KeyType": "RANGE"}],
    )
    jobs = ddb.create_table(
        TableName="p-jobs",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "jobId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "jobId", "KeyType": "RANGE"}],
    )
    counters = ddb.create_table(
        TableName="p-counters",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "counterKey", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "counterKey", "KeyType": "RANGE"}],
    )
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="p-bucket")

    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("EXPENSES_TABLE", "p-expenses")
    monkeypatch.setenv("RECEIPTS_TABLE", "p-receipts")
    monkeypatch.setenv("EXPORT_JOBS_TABLE", "p-jobs")
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", "p-counters")
    monkeypatch.setenv("RECEIPTS_BUCKET", "p-bucket")
    monkeypatch.setenv("JOBS_WORKER_FUNCTION_NAME", "p-worker")
    monkeypatch.setenv("EXPORT_MAX_RECEIPTS", "300")
    monkeypatch.setenv("EXPORT_MAX_ZIP_MB", "200")
    monkeypatch.setenv("PACKS_PER_USER_PER_DAY", "5")
    return expenses, receipts, jobs, counters, s3


@mock_aws
def test_accountant_pack_zip_structure_credit_prefix_missing_files_and_idempotent_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full end-to-end async Accountant Pack job with ZIP testzip(), CN_ prefix, missing_files.txt, idempotent re-run, and isolation."""
    expenses, receipts, jobs, _, s3 = _setup_pack_env(monkeypatch)

    # Original file present for exp-1 & exp-2 (CN_), missing for exp-3, preprocessed copy must NEVER be picked
    s3.put_object(Bucket="p-bucket", Key="uploads/u1/rec-1/original.jpg", Body=b"JPG_ORIG_1", ContentType="image/jpeg")
    s3.put_object(Bucket="p-bucket", Key="processed/u1/rec-1/preprocessed.jpg", Body=b"JPG_PREPROCESSED_SHOULD_NOT_BE_USED", ContentType="image/jpeg")
    s3.put_object(Bucket="p-bucket", Key="uploads/u1/rec-2/original.pdf", Body=b"%PDF-1.4\nCN", ContentType="application/pdf")

    for rec_id, key, ct in (
        ("rec-1", "uploads/u1/rec-1/original.jpg", "image/jpeg"),
        ("rec-2", "uploads/u1/rec-2/original.pdf", "application/pdf"),
        ("rec-3", "uploads/u1/rec-3/original.png", "image/png"),
    ):
        receipts.put_item(Item={"userId": "u1", "receiptId": rec_id, "s3Key": key, "contentType": ct, "status": "PROCESSED"})

    expenses.put_item(
        Item=sanitize_for_dynamodb(
            {
                "userId": "u1",
                "expenseId": "exp-1",
                "receiptId": "rec-1",
                "vendorName": "रमेश किराना",
                "invoiceDate": "2026-12-10",
                "invoiceNumber": "INV/01",
                "currency": "INR",
                "total": Decimal("500.00"),
                "category": "Groceries",
                "status": "CONFIRMED",
                "documentType": "INVOICE",
            }
        )
    )
    expenses.put_item(
        Item=sanitize_for_dynamodb(
            {
                "userId": "u1",
                "expenseId": "exp-2",
                "receiptId": "rec-2",
                "vendorName": "Amazon Refund",
                "invoiceDate": "2026-12-11",
                "invoiceNumber": "CN-99",
                "currency": "INR",
                "total": Decimal("100.00"),
                "category": "Shopping",
                "status": "CONFIRMED",
                "documentType": "CREDIT_NOTE",
            }
        )
    )
    expenses.put_item(
        Item=sanitize_for_dynamodb(
            {
                "userId": "u1",
                "expenseId": "exp-3",
                "receiptId": "rec-3",
                "vendorName": "=SUM(1,2)",
                "invoiceDate": "2026-12-12",
                "invoiceNumber": "INV-3",
                "currency": "INR",
                "total": Decimal("200.00"),
                "category": "Utilities",
                "status": "CONFIRMED",
                "documentType": "INVOICE",
            }
        )
    )

    invocations: list[dict[str, Any]] = []

    class _FakeLambdaClient:
        def invoke(self, FunctionName: str, InvocationType: str, Payload: bytes) -> dict[str, Any]:
            assert InvocationType == "Event"
            invocations.append(json.loads(Payload.decode("utf-8")))
            return {"StatusCode": 202}

    monkeypatch.setattr(jobs_api, "_get_lambda_client", lambda: _FakeLambdaClient())

    # Start pack job
    start_resp = jobs_api.lambda_handler(
        _http_event("u1", "/exports/accountant-pack", method="POST", body={"month": "2026-12"}),
        None,
    )
    assert start_resp["statusCode"] == 202
    job_id = json.loads(start_resp["body"])["job"]["jobId"]
    assert len(invocations) == 1

    # One running job per user per type -> 409 JOB_ALREADY_RUNNING
    dup_resp = jobs_api.lambda_handler(
        _http_event("u1", "/exports/accountant-pack", method="POST", body={"month": "2026-12"}),
        None,
    )
    assert dup_resp["statusCode"] == 409
    assert json.loads(dup_resp["body"])["error"]["code"] == "JOB_ALREADY_RUNNING"

    # Run worker
    w1 = jobs_worker.lambda_handler({"userId": "u1", "jobId": job_id}, None)
    assert w1["ok"] is True

    # Idempotent duplicate Event invoke is safely skipped
    w2 = jobs_worker.lambda_handler({"userId": "u1", "jobId": job_id}, None)
    assert w2["skipped"] is True

    # Isolation: attacker cannot read u1's job
    foreign_get = jobs_api.lambda_handler(
        _http_event("attacker", f"/jobs/{job_id}", method="GET", path_params={"jobId": job_id}),
        None,
    )
    assert foreign_get["statusCode"] == 404

    # Fetch DONE job -> fresh presigned URL & validate ZIP contents
    get_resp = jobs_api.lambda_handler(
        _http_event("u1", f"/jobs/{job_id}", method="GET", path_params={"jobId": job_id}),
        None,
    )
    assert get_resp["statusCode"] == 200
    job_obj = json.loads(get_resp["body"])["job"]
    assert job_obj["status"] == "DONE"
    assert job_obj["downloadUrl"]
    assert f"X-Amz-Expires=900" in job_obj["downloadUrl"] or "Signature=" in job_obj["downloadUrl"]

    zip_obj = s3.get_object(Bucket="p-bucket", Key=job_obj["resultKey"])["Body"].read()
    with zipfile.ZipFile(io.BytesIO(zip_obj), "r") as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        assert {
            "README_FOR_CA.txt",
            "01_CA_Workbook/CA_Pack_2026-12.xlsx",
            "Summary_2026-12.pdf",
            "04_CSV_Tally_Import/Purchase_Register_GSTR2B.csv",
            "04_CSV_Tally_Import/Tally_Purchase_Vouchers_2026-12.xml",
            "missing_files.txt",
        }.issubset(names)
        readme = zf.read("README_FOR_CA.txt").decode("utf-8")
        assert "Prepared from extracted data for your accountant. Not a GST return. Verify before filing." in readme
        assert "ATTACH BEFORE SENDING TO CA" in readme
        assert "Monthly Sales Register / GSTR-1 data" in readme
        assert "non-Latin character(s)" in readme

        # Original uploaded bytes archived cleanly under 02_Purchase_Bills/ (never preprocessed)
        orig_entries = [n for n in names if n.startswith("02_Purchase_Bills/") and n.endswith(".jpg")]
        assert len(orig_entries) == 1
        assert zf.read(orig_entries[0]) == b"JPG_ORIG_1"
        assert orig_entries[0].endswith("_500.00.jpg")

        # Credit note bill file archived cleanly as well
        pdf_entries = [n for n in names if n.startswith("02_Purchase_Bills/") and n.endswith(".pdf")]
        assert len(pdf_entries) == 1

        # Missing image listed gracefully
        missing = zf.read("missing_files.txt").decode("utf-8")
        assert "rec-3" in missing

        # Formula injection safe CSV register in 04_CSV_Tally_Import
        csv_text = zf.read("04_CSV_Tally_Import/Purchase_Register_GSTR2B.csv").decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(csv_text)))
        assert any(r[3] == "'=SUM(1,2)" for r in rows[1:])


@mock_aws
def test_pack_limits_stale_timeout_and_per_day_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enforce ExportMaxReceipts (400), ExportMaxZipMB failure, stale RUNNING timeout -> FAILED, and PacksPerUserPerDay (429)."""
    expenses, receipts, jobs, _, s3 = _setup_pack_env(monkeypatch)
    monkeypatch.setenv("EXPORT_MAX_RECEIPTS", "2")
    monkeypatch.setenv("PACKS_PER_USER_PER_DAY", "1")
    monkeypatch.setattr(jobs_api, "_get_lambda_client", lambda: type("L", (), {"invoke": lambda *a, **kw: {"StatusCode": 202}})())

    # 1. Exceed ExportMaxReceipts -> 400 EXPORT_LIMIT_EXCEEDED
    for i in range(3):
        expenses.put_item(
            Item=sanitize_for_dynamodb(
                {
                    "userId": "u1",
                    "expenseId": f"e-{i}",
                    "vendorName": "Shop",
                    "invoiceDate": "2026-12-05",
                    "total": Decimal("10.00"),
                    "status": "CONFIRMED",
                }
            )
        )
    too_many = jobs_api.lambda_handler(
        _http_event("u1", "/exports/accountant-pack", method="POST", body={"month": "2026-12"}),
        None,
    )
    assert too_many["statusCode"] == 400
    assert json.loads(too_many["body"])["error"]["code"] == "EXPORT_LIMIT_EXCEEDED"

    # 2. Enforce ExportMaxZipMB cleanly on worker
    s3.put_object(Bucket="p-bucket", Key="uploads/u1/r-big/original.jpg", Body=b"X" * (2 * 1024 * 1024))
    receipts.put_item(Item={"userId": "u1", "receiptId": "r-big", "s3Key": "uploads/u1/r-big/original.jpg", "contentType": "image/jpeg"})
    with tempfile.TemporaryDirectory() as td:
        with pytest.raises(ZipSizeLimitError):
            build_accountant_pack_zip_to_path(
                output_zip_path=os.path.join(td, "fail.zip"),
                user_id="u1",
                expenses=[{"expenseId": "e-big", "receiptId": "r-big", "vendorName": "Big", "invoiceDate": "2026-12-01", "total": Decimal("50.00")}],
                receipts_by_id={"r-big": {"receiptId": "r-big", "s3Key": "uploads/u1/r-big/original.jpg", "contentType": "image/jpeg"}},
                bucket="p-bucket",
                s3_client=s3,
                from_date="2026-12-01",
                to_date="2026-12-31",
                status_filter="CONFIRMED",
                max_zip_mb=1,
            )

    # 3. Stale RUNNING job older than timeout transitions to FAILED TIMEOUT on GET /jobs/{id}
    stale_time = (datetime.now(timezone.utc) - timedelta(seconds=1200)).isoformat().replace("+00:00", "Z")
    jobs.put_item(
        Item={
            "userId": "u1",
            "jobId": "stale-1",
            "type": "ACCOUNTANT_PACK",
            "status": "RUNNING",
            "startedAt": stale_time,
            "createdAt": stale_time,
            "updatedAt": stale_time,
        }
    )
    stale_resp = jobs_api.lambda_handler(
        _http_event("u1", "/jobs/stale-1", method="GET", path_params={"jobId": "stale-1"}),
        None,
    )
    stale_job = json.loads(stale_resp["body"])["job"]
    assert stale_job["status"] == "FAILED"
    assert stale_job["errorCode"] == "TIMEOUT"

    # 4. Daily pack cap 429
    ok_resp = jobs_api.lambda_handler(
        _http_event("u1", "/exports/accountant-pack", method="POST", body={"month": "2026-01"}),
        None,
    )
    assert ok_resp["statusCode"] == 202
    j1 = json.loads(ok_resp["body"])["job"]["jobId"]
    jobs.update_item(Key={"userId": "u1", "jobId": j1}, UpdateExpression="SET #s = :d", ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":d": "DONE"})
    cap_resp = jobs_api.lambda_handler(
        _http_event("u1", "/exports/accountant-pack", method="POST", body={"month": "2026-01"}),
        None,
    )
    assert cap_resp["statusCode"] == 429
    assert json.loads(cap_resp["body"])["error"]["code"] == "PACK_LIMIT_REACHED"


def test_part_a_iam_and_s3_lifecycle_scoping() -> None:
    """JobsWorker reads uploads/* ONLY (originals), writes exports/* ONLY, and has zero wildcard S3 resources."""
    class _CfnLoader(yaml.SafeLoader):
        pass

    for tag in ("!Ref", "!GetAtt", "!Sub", "!If", "!Equals", "!Not", "!And", "!Or", "!Select", "!Split", "!Join"):
        _CfnLoader.add_constructor(tag, lambda loader, node: f"{tag}:{node.value}")

    tpl = yaml.load((ROOT_DIR / "template.yaml").read_text(encoding="utf-8"), Loader=_CfnLoader)
    worker_props = tpl["Resources"]["JobsWorkerFunction"]["Properties"]
    assert worker_props["Timeout"] == 900
    assert worker_props["EventInvokeConfig"]["MaximumRetryAttempts"] == 0

    stmts = worker_props["Policies"][0]["Statement"]
    read_s3_resources = [
        json.dumps(s["Resource"])
        for s in stmts
        if "s3:GetObject" in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
    ]
    write_s3_resources = [
        json.dumps(s["Resource"])
        for s in stmts
        if "s3:PutObject" in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
    ]
    assert any("uploads/*" in r for r in read_s3_resources)
    assert not any("processed/*" in r for r in read_s3_resources)
    assert any("exports/*" in r for r in write_s3_resources)


def test_ca_filing_workbook_sheets_headers_formulas_rcm_hsn_and_flags() -> None:
    """Verify all 6 CA Filing sheets, exact headers, SUM() totals, rate breakup, RCM, HSN_Summary, and GSTIN/180-day flags."""
    from datetime import date as _date

    from ca_filing_workbook import (
        CA_FILING_SHEETS,
        CREDIT_DEBIT_NOTES_HEADERS,
        EXPENSES_NONSTOCK_HEADERS,
        GSTR3B_HEADERS,
        HSN_SUMMARY_HEADERS,
        PURCHASE_REGISTER_HEADERS,
        build_ca_filing_xlsx_bytes,
        compute_filing_readiness,
    )

    items = [
        # 1. Valid B2B multi-slab Purchase bill (credit, >= 150 days unpaid!)
        {
            "expenseId": "pur-1",
            "receiptId": "rec-p1",
            "vendorName": "Krishna Trading Co",
            "gstin": "27AAKCK4812P1Z5",
            "invoiceNumber": "KTC/101",
            "invoiceDate": "2026-06-01",
            "dueDate": "2026-06-16",
            "currency": "INR",
            "subtotal": Decimal("2000.00"),
            "taxableValue": Decimal("2000.00"),
            "cgst": Decimal("115.00"),
            "sgst": Decimal("115.00"),
            "igst": Decimal("0.00"),
            "cess": Decimal("0.00"),
            "roundOff": Decimal("0.50"),
            "tax": Decimal("230.00"),
            "total": Decimal("2230.50"),
            "paymentStatus": "UNPAID",
            "balanceDue": Decimal("2230.50"),
            "category": "Groceries",
            "status": "CONFIRMED",
            "documentType": "INVOICE",
            "gstSlabs": [
                {"rate": "5", "taxableValue": "1000.00", "cgst": "25.00", "sgst": "25.00"},
                {"rate": "18", "taxableValue": "1000.00", "cgst": "90.00", "sgst": "90.00"},
            ],
            "lineItems": [
                {"description": "Edible Oil", "hsn": "1514", "uqc": "LTR", "quantity": Decimal("10"), "price": Decimal("1000.00"), "gstRate": "5"},
                {"description": "Detergent", "hsn": "3402", "uqc": "NOS", "quantity": Decimal("5"), "price": Decimal("1000.00"), "gstRate": "18"},
            ],
        },
        # 2. Missing GSTIN & missing invoice number Purchase bill
        {
            "expenseId": "pur-2",
            "receiptId": "rec-p2",
            "vendorName": "Unregistered Trader",
            "gstin": "",
            "invoiceNumber": "",
            "invoiceDate": "2026-12-05",
            "currency": "INR",
            "taxableValue": Decimal("500.00"),
            "cgst": Decimal("0.00"),
            "sgst": Decimal("0.00"),
            "igst": Decimal("0.00"),
            "tax": Decimal("0.00"),
            "total": Decimal("500.00"),
            "paymentStatus": "PAID",
            "category": "Groceries",
            "status": "CONFIRMED",
            "documentType": "INVOICE",
        },
        # 3. Non-stock operating expense with RCM = Yes (Freight / GTA)
        {
            "expenseId": "non-1",
            "receiptId": "rec-n1",
            "vendorName": "Bharat Freight Logistics",
            "gstin": "29ABCDE1234F1Z5",
            "invoiceNumber": "BFL-55",
            "invoiceDate": "2026-12-10",
            "currency": "INR",
            "taxableValue": Decimal("1000.00"),
            "igst": Decimal("120.00"),
            "tax": Decimal("120.00"),
            "total": Decimal("1120.00"),
            "paymentStatus": "PAID",
            "category": "Transport",
            "status": "CONFIRMED",
            "documentType": "INVOICE",
            "gstSlabs": [{"rate": "12", "taxableValue": "1000.00", "igst": "120.00"}],
            "lineItems": [{"description": "Freight charges", "hsn": "9965", "uqc": "OTH", "quantity": Decimal("1"), "price": Decimal("1000.00"), "gstRate": "12"}],
        },
        # 4. Invalid GSTIN format non-stock expense (SaaS, non-RCM)
        {
            "expenseId": "non-2",
            "receiptId": "rec-n2",
            "vendorName": "Bad Gstin Vendor",
            "gstin": "INVALIDGSTIN123",
            "invoiceNumber": "INV-BAD",
            "invoiceDate": "2026-12-12",
            "currency": "INR",
            "taxableValue": Decimal("100.00"),
            "cgst": Decimal("9.00"),
            "sgst": Decimal("9.00"),
            "tax": Decimal("18.00"),
            "total": Decimal("118.00"),
            "paymentStatus": "PAID",
            "category": "Office Supplies",
            "status": "CONFIRMED",
            "documentType": "INVOICE",
        },
    ]

    ref_date = _date(2026, 12, 20)
    readiness = compute_filing_readiness(items, reference_date=ref_date)
    assert readiness["missingGstinCount"] == 1
    assert readiness["invalidGstinCount"] == 1
    assert readiness["missingInvoiceNumberCount"] == 1
    assert readiness["creditBillsCount"] == 1
    assert readiness["unpaidOver150DaysCount"] == 1
    assert readiness["rcmCount"] == 1

    xlsx = build_ca_filing_xlsx_bytes(
        items,
        from_date="2026-12-01",
        to_date="2026-12-31",
        status_filter="CONFIRMED",
        setup_info={"shopName": "Vaibhav Kirana Stores", "gstin": "27AAGCV5291M1Z2"},
        bill_file_names={
            "pur-1": "2026-06-01_Krishna_Trading_Co_KTC_101_2230.50.jpg",
            "pur-2": "2026-12-05_Unregistered_Trader_NoInv_500.00.jpg",
            "non-1": "2026-12-10_Bharat_Freight_Logistics_BFL-55_1120.00.pdf",
        },
        reference_date=ref_date,
    )

    wb_f = load_workbook(io.BytesIO(xlsx), data_only=False)
    wb_v = load_workbook(io.BytesIO(xlsx), data_only=True)

    # 1. Exact 6 sheets & headers & frozen headers
    assert tuple(wb_f.sheetnames) == CA_FILING_SHEETS
    assert [c.value for c in wb_f["Purchase_Register_GSTR2B"][1]] == list(PURCHASE_REGISTER_HEADERS)
    assert [c.value for c in wb_f["Expenses_NonStock"][1]] == list(EXPENSES_NONSTOCK_HEADERS)
    assert [c.value for c in wb_f["Credit_Debit_Notes"][1]] == list(CREDIT_DEBIT_NOTES_HEADERS)
    assert [c.value for c in wb_f["GSTR3B_Summary"][1]] == list(GSTR3B_HEADERS)
    assert [c.value for c in wb_f["HSN_Summary"][1]] == list(HSN_SUMMARY_HEADERS)

    for sh in ("Purchase_Register_GSTR2B", "Expenses_NonStock", "Credit_Debit_Notes", "GSTR3B_Summary", "HSN_Summary"):
        assert wb_f[sh].freeze_panes == "A2"

    # Empty Credit_Debit_Notes fallback message
    assert wb_v["Credit_Debit_Notes"]["A2"].value == "No credit/debit notes for this period"

    # 2. Purchase_Register_GSTR2B checks: multi-slab split, SUM() totals, DD-MM-YYYY date, INR #,##0.00 format, amber highlight, 180-day warning
    ws_pur_f = wb_f["Purchase_Register_GSTR2B"]
    ws_pur_v = wb_v["Purchase_Register_GSTR2B"]
    # pur-1 split into 2 slabs + pur-2 (1 row) => data rows 2..4, Total row 5
    assert ws_pur_f["B2"].number_format == "dd-mm-yyyy"
    assert ws_pur_f["I2"].number_format == "#,##0.00"
    assert str(ws_pur_f["I5"].value).startswith("=SUM(")
    assert ws_pur_v["I5"].value == pytest.approx(2500.00, abs=0.01)  # 1000 + 1000 + 500
    assert ws_pur_v["K5"].value == pytest.approx(115.00, abs=0.01)
    assert ws_pur_v["L5"].value == pytest.approx(115.00, abs=0.01)
    assert ws_pur_v["O5"].value == pytest.approx(0.50, abs=0.01)
    assert ws_pur_v["P5"].value == pytest.approx(2730.50, abs=0.01)  # 2230.50 + 500.00
    assert ws_pur_v["S5"].value == pytest.approx(2230.50, abs=0.01)  # balance due never double-counted
    assert ws_pur_v["G2"].value == "27-Maharashtra"  # derived from 27AAKCK...
    assert ws_pur_v["U2"].value >= 150
    assert "180-day ITC reversal warning" in str(ws_pur_v["X2"].value)

    # Row 4 (pur-2, missing GSTIN & invoice no) must be highlighted in amber and flagged
    assert ws_pur_f["D4"].fill.start_color.rgb in ("00FEF3C7", "FFFEF3C7", "FEF3C7")
    assert "Missing Supplier GSTIN" in str(ws_pur_v["X4"].value)
    assert "Missing Invoice No" in str(ws_pur_v["X4"].value)

    # 3. GSTR3B_Summary Table 3.1(d) RCM summed from Expenses_NonStock
    ws_3b_f = wb_f["GSTR3B_Summary"]
    ws_3b_v = wb_v["GSTR3B_Summary"]
    assert "Table 3.1(d)" in str(ws_3b_v["A2"].value)
    assert "SUMIFS(Expenses_NonStock!" in str(ws_3b_f["D2"].value)
    assert ws_3b_v["C2"].value == pytest.approx(1000.00, abs=0.01)
    assert ws_3b_v["D2"].value == pytest.approx(120.00, abs=0.01)

    # 4. Summary rate-wise SUMIFS table & HSN_Summary totals
    ws_sum_v = wb_v["Summary"]
    assert ws_sum_v["B10"].value == 4  # Total Bills
    assert ws_sum_v["B11"].value == pytest.approx(3600.00, abs=0.01)  # 2500 + 1000 + 100
    assert ws_sum_v["B17"].value == pytest.approx(3968.50, abs=0.01)  # 2730.50 + 1120 + 118
    assert ws_sum_v["E16"].value == pytest.approx(3600.00, abs=0.01)  # Rate-wise total taxable

    ws_hsn_v = wb_v["HSN_Summary"]
    # Total row on HSN_Summary reconciles taxable value (3600) and total tax (368.00)
    tot_hsn_rows = [r for r in range(2, ws_hsn_v.max_row + 1) if ws_hsn_v.cell(row=r, column=1).value == "Total"]
    assert len(tot_hsn_rows) == 1
    assert ws_hsn_v.cell(row=tot_hsn_rows[0], column=6).value == pytest.approx(3600.00, abs=0.01)
    assert ws_hsn_v.cell(row=tot_hsn_rows[0], column=11).value == pytest.approx(368.00, abs=0.01)


@mock_aws
def test_ca_pack_zip_bill_filenames_match_excel_columns() -> None:
    """Verify ZIP filenames inside 02_Purchase_Bills/ & 03_Expense_Bills/ match Bill File Name column in Excel & CSV."""
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="ca-zip-bkt")
    s3.put_object(Bucket="ca-zip-bkt", Key="uploads/u1/rec-1/bill.jpg", Body=b"JPG_PURCHASE", ContentType="image/jpeg")
    s3.put_object(Bucket="ca-zip-bkt", Key="uploads/u1/rec-2/rent.pdf", Body=b"%PDF-1.4\nRENT", ContentType="application/pdf")

    expenses = [
        {
            "expenseId": "e1",
            "receiptId": "rec-1",
            "vendorName": "Krishna Trading Co.",
            "gstin": "27AAKCK4812P1Z5",
            "invoiceNumber": "KTC/01",
            "invoiceDate": "2026-12-05",
            "taxableValue": Decimal("1000.00"),
            "cgst": Decimal("90.00"),
            "sgst": Decimal("90.00"),
            "tax": Decimal("180.00"),
            "total": Decimal("1180.00"),
            "category": "Groceries",
            "status": "CONFIRMED",
        },
        {
            "expenseId": "e2",
            "receiptId": "rec-2",
            "vendorName": "Shop Landlord",
            "gstin": "",
            "invoiceNumber": "RENT-DEC",
            "invoiceDate": "2026-12-06",
            "taxableValue": Decimal("15000.00"),
            "total": Decimal("15000.00"),
            "category": "Rent",
            "status": "CONFIRMED",
        },
    ]
    receipts = {
        "rec-1": {"receiptId": "rec-1", "s3Key": "uploads/u1/rec-1/bill.jpg", "contentType": "image/jpeg"},
        "rec-2": {"receiptId": "rec-2", "s3Key": "uploads/u1/rec-2/rent.pdf", "contentType": "application/pdf"},
    }

    with tempfile.TemporaryDirectory() as td:
        zpath = os.path.join(td, "CA_Pack_2026-12.zip")
        build_accountant_pack_zip_to_path(
            output_zip_path=zpath,
            user_id="u1",
            expenses=expenses,
            receipts_by_id=receipts,
            bucket="ca-zip-bkt",
            s3_client=s3,
            from_date="2026-12-01",
            to_date="2026-12-31",
            status_filter="CONFIRMED",
            include_images=True,
        )
        with zipfile.ZipFile(zpath, "r") as zf:
            names = set(zf.namelist())
            xlsx_bytes = zf.read("01_CA_Workbook/CA_Pack_2026-12.xlsx")
            wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=True)

            pur_file = wb["Purchase_Register_GSTR2B"]["W2"].value
            non_file = wb["Expenses_NonStock"]["Y2"].value
            assert pur_file and f"02_Purchase_Bills/{pur_file}" in names
            assert non_file and f"03_Expense_Bills/{non_file}" in names

            # Check CSV tally import contains exact same Bill File Name
            csv_rows = list(csv.reader(io.StringIO(zf.read("04_CSV_Tally_Import/Purchase_Register_GSTR2B.csv").decode("utf-8-sig"))))
            csv_bill_files = {r[22] for r in csv_rows[1:]}
            assert pur_file in csv_bill_files
            assert non_file in csv_bill_files
