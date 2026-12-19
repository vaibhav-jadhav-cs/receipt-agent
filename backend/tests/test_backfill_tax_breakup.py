"""Tests for scripts/backfill_tax_breakup.py (dry run vs --apply against moto, no Textract/LLM)."""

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
BACKFILL_PATH = ROOT_DIR / "scripts" / "backfill_tax_breakup.py"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

_spec = importlib.util.spec_from_file_location("backfill_tax_breakup", BACKFILL_PATH)
assert _spec and _spec.loader
backfill_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backfill_mod)

BUCKET = "test-receipts-bucket"
TABLE = "test-expenses-backfill"


@pytest.fixture(autouse=True)
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


@mock_aws
def test_backfill_dry_run_writes_nothing_and_apply_preserves_edit_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    table = ddb.create_table(
        TableName=TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "dupHash", "AttributeType": "S"},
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
            }
        ],
    )
    table.wait_until_exists()

    # Upload archived Textract JSON for two receipts
    raw_intra = (FIXTURES_DIR / "gst_intrastate_receipt.json").read_text(encoding="utf-8")
    s3.put_object(
        Bucket=BUCKET,
        Key="processed/u1/rec-1/textract.json",
        Body=raw_intra.encode("utf-8"),
        ContentType="application/json",
    )
    s3.put_object(
        Bucket=BUCKET,
        Key="processed/u1/rec-2/textract.json",
        Body=raw_intra.encode("utf-8"),
        ContentType="application/json",
    )

    # rec-1: unedited older expense missing breakup
    table.put_item(
        Item={
            "userId": "u1",
            "expenseId": "rec-1",
            "receiptId": "rec-1",
            "vendorName": "Metro Stationery Mart",
            "invoiceDate": "2026-12-10",
            "currency": "INR",
            "tax": Decimal("180.00"),
            "total": Decimal("1180.00"),
            "gstin": "29ABCDE1234F1ZW",
            "status": "VALIDATED",
            "issues": [],
            "needsReview": False,
            "editHistory": [],
            "version": 1,
        }
    )

    # rec-2: user manually edited cgst in editHistory -> backfill MUST NOT overwrite cgst
    table.put_item(
        Item={
            "userId": "u1",
            "expenseId": "rec-2",
            "receiptId": "rec-2",
            "vendorName": "Metro Stationery Mart",
            "invoiceDate": "2026-12-10",
            "currency": "INR",
            "tax": Decimal("180.00"),
            "total": Decimal("1180.00"),
            "cgst": Decimal("95.00"),
            "gstin": "29ABCDE1234F1ZW",
            "status": "NEEDS_REVIEW",
            "issues": [],
            "needsReview": True,
            "editHistory": [
                {"field": "cgst", "old": None, "new": "95.00", "timestamp": "2026-12-11T00:00:00Z"}
            ],
            "version": 2,
        }
    )

    # Guard: assert no Textract or Bedrock clients are ever created
    orig_client = boto3.Session.client

    def _guarded_client(self: Any, service_name: str, *args: Any, **kwargs: Any) -> Any:
        assert service_name not in ("textract", "bedrock", "bedrock-runtime")
        return orig_client(self, service_name, *args, **kwargs)

    monkeypatch.setattr(boto3.Session, "client", _guarded_client)

    # 1. Dry run (default apply=False) must NOT write to DynamoDB
    dry_summary = backfill_mod.backfill_user_tax_breakup(
        user_id="u1",
        bucket=BUCKET,
        expenses_table_name=TABLE,
        apply=False,
    )
    assert dry_summary["dryRun"] is True
    assert dry_summary["scanned"] == 2
    assert dry_summary["wouldUpdate"] == 2
    assert dry_summary["updated"] == 0
    rec1_after_dry = table.get_item(Key={"userId": "u1", "expenseId": "rec-1"})["Item"]
    assert "cgst" not in rec1_after_dry

    # 2. Apply mode updates unedited fields and preserves user-edited cgst on rec-2
    apply_summary = backfill_mod.backfill_user_tax_breakup(
        user_id="u1",
        bucket=BUCKET,
        expenses_table_name=TABLE,
        apply=True,
    )
    assert apply_summary["dryRun"] is False
    assert apply_summary["updated"] == 2

    rec1_after = table.get_item(Key={"userId": "u1", "expenseId": "rec-1"})["Item"]
    assert rec1_after["cgst"] == Decimal("90.00")
    assert rec1_after["sgst"] == Decimal("90.00")
    assert rec1_after["taxableValue"] == Decimal("1000.00")
    assert rec1_after["taxableValueDerived"] is True
    assert rec1_after["taxBreakupSource"] == "TEXTRACT_FIELD"

    rec2_after = table.get_item(Key={"userId": "u1", "expenseId": "rec-2"})["Item"]
    # User-edited cgst (95.00) must remain intact while unedited sgst (90.00) & taxableValue fill in
    assert rec2_after["cgst"] == Decimal("95.00")
    assert rec2_after["sgst"] == Decimal("90.00")
    assert rec2_after["taxableValue"] == Decimal("1000.00")
