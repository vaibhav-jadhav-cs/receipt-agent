"""Safe local backfill script for deterministic Feature 4 & 5 enrichment.

Re-runs deterministic documentType, paymentMethod, and optional durable warranty detection
on stored raw Textract JSON in S3 (`processed/{userId}/{receiptId}/textract.json`), makes ZERO
Textract or LLM calls, never overwrites USER-set fields or edited fields in editHistory,
prints a before/after summary, and writes to DynamoDB ONLY when `--apply` is passed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

ROOT_DIR = Path(__file__).resolve().parents[1]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from analytics import ist_today, to_decimal  # noqa: E402
from config import DEFAULT_WARRANTY_MIN_AMOUNT, PROCESSED_PREFIX  # noqa: E402
from db import put_warranty_item_if_not_exists, sanitize_for_dynamodb  # noqa: E402
from parsing import extract_ocr_lines_from_textract  # noqa: E402
from refunds import detect_document_type, detect_payment_method  # noqa: E402
from utils import utc_now_iso  # noqa: E402
from validation import compute_dup_hash  # noqa: E402
from warranty import add_months_to_date, detect_warranty_candidates_deterministic  # noqa: E402


def _resolve_stack_resources(
    session: boto3.Session,
    stack_name: str,
    explicit_bucket: str | None,
    explicit_table: str | None,
    explicit_warranty_table: str | None,
    include_warranty: bool,
) -> tuple[str, str, str | None]:
    if explicit_bucket and explicit_table and (not include_warranty or explicit_warranty_table):
        return explicit_bucket, explicit_table, explicit_warranty_table

    cfn = session.client("cloudformation")
    resp = cfn.describe_stacks(StackName=stack_name)
    outputs = {o["OutputKey"]: o["OutputValue"] for o in resp["Stacks"][0].get("Outputs", [])}
    bucket = explicit_bucket or outputs.get("BucketName")
    table = explicit_table or outputs.get("ExpensesTableName")
    w_table = explicit_warranty_table
    if include_warranty and not w_table:
        resources = cfn.list_stack_resources(StackName=stack_name)["StackResourceSummaries"]
        for r in resources:
            if r.get("LogicalResourceId") == "WarrantyItemsTable":
                w_table = r.get("PhysicalResourceId")
                break
    if not bucket or not table:
        raise RuntimeError(
            "Unable to resolve BucketName/ExpensesTableName from CloudFormation outputs. "
            "Pass --bucket and --expenses-table explicitly."
        )
    if include_warranty and not w_table:
        raise RuntimeError("Unable to resolve WarrantyItemsTable; pass --warranty-table explicitly.")
    return bucket, table, w_table


def _fetch_user_expenses(table: Any, user_id: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(user_id)}
    while True:
        resp = table.query(**kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key
    return items


def run_backfill(
    *,
    s3_client: Any,
    ddb_resource: Any,
    bucket: str,
    expenses_table_name: str,
    warranty_table_name: str | None,
    user_id: str,
    include_warranty: bool = False,
    apply: bool = False,
    min_amount: Decimal = DEFAULT_WARRANTY_MIN_AMOUNT,
) -> dict[str, int]:
    """Run deterministic enrichment backfill (dry-run unless apply=True)."""
    expenses_table = ddb_resource.Table(expenses_table_name)
    expenses = _fetch_user_expenses(expenses_table, user_id)

    stats = {
        "scanned": len(expenses),
        "textractFound": 0,
        "textractMissing": 0,
        "wouldUpdateExpenses": 0,
        "updatedExpenses": 0,
        "skippedUserProtected": 0,
        "warrantyCandidates": 0,
        "warrantyCreated": 0,
    }

    now = utc_now_iso()
    for exp in expenses:
        expense_id = str(exp["expenseId"])
        receipt_id = str(exp.get("receiptId") or expense_id)
        key = f"{PROCESSED_PREFIX}/{user_id}/{receipt_id}/textract.json"

        try:
            obj = s3_client.get_object(Bucket=bucket, Key=key)
            raw_textract = json.loads(obj["Body"].read().decode("utf-8"))
            ocr_lines = extract_ocr_lines_from_textract(raw_textract)
            stats["textractFound"] += 1
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
                stats["textractMissing"] += 1
                ocr_lines = []
            else:
                raise

        history_fields = {
            str(e.get("field"))
            for e in (exp.get("editHistory") or [])
            if isinstance(e, dict) and e.get("field")
        }

        doc_type = detect_document_type(exp, ocr_lines=ocr_lines)
        payment_method = detect_payment_method(ocr_lines=ocr_lines, extraction=exp)

        updates: dict[str, Any] = {}
        if "documentType" not in history_fields and not exp.get("documentType"):
            updates["documentType"] = doc_type
        if (
            exp.get("paymentMethodSource") != "USER"
            and "paymentMethod" not in history_fields
            and (not exp.get("paymentMethod") or exp.get("paymentMethod") == "UNKNOWN")
            and payment_method != "UNKNOWN"
        ):
            updates["paymentMethod"] = payment_method
            updates["paymentMethodSource"] = "PRINTED"
        elif (
            exp.get("paymentMethodSource") == "USER"
            or "paymentMethod" in history_fields
            or "documentType" in history_fields
        ):
            stats["skippedUserProtected"] += 1

        if exp.get("refundStatus") is None:
            updates["refundStatus"] = "NONE"
            updates["refundedAmount"] = Decimal("0")

        effective_doc_type = updates.get("documentType") or exp.get("documentType") or "INVOICE"
        if effective_doc_type != "INVOICE" and not exp.get("dupHash"):
            dh = compute_dup_hash(
                exp.get("vendorName"),
                exp.get("invoiceDate"),
                exp.get("total"),
                document_type=effective_doc_type,
            )
            if dh:
                updates["dupHash"] = dh

        warranty_cands: list[dict[str, Any]] = []
        if include_warranty:
            durable, _, _ = detect_warranty_candidates_deterministic(
                exp, ocr_lines=ocr_lines, min_amount=min_amount
            )
            warranty_cands = durable
            stats["warrantyCandidates"] += len(durable)

        if updates:
            stats["wouldUpdateExpenses"] += 1
            print(
                f"  [{'APPLY' if apply else 'DRY-RUN'}] {expense_id}: "
                f"before(docType={exp.get('documentType')}, pm={exp.get('paymentMethod')}) -> "
                f"after({{k: str(v) for k, v in updates.items()}})"
            )
            if apply:
                updates["updatedAt"] = now
                sanitized = sanitize_for_dynamodb(updates)
                set_parts = []
                names: dict[str, str] = {}
                values: dict[str, Any] = {}
                for idx, (k, v) in enumerate(sanitized.items(), start=1):
                    names[f"#k{idx}"] = k
                    values[f":v{idx}"] = v
                    set_parts.append(f"#k{idx} = :v{idx}")
                expenses_table.update_item(
                    Key={"userId": user_id, "expenseId": expense_id},
                    UpdateExpression="SET " + ", ".join(set_parts),
                    ExpressionAttributeNames=names,
                    ExpressionAttributeValues=values,
                )
                stats["updatedExpenses"] += 1

        if include_warranty and apply and warranty_table_name and warranty_cands:
            purchase_date = str(exp.get("invoiceDate") or "").strip() or ist_today().isoformat()
            for idx, cand in enumerate(warranty_cands):
                wid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{user_id}:{receipt_id}:{idx}"))
                months = cand.get("warrantyMonths")
                exp_on = add_months_to_date(purchase_date, months) if months else None
                amt_dec = to_decimal(cand.get("amount")) or to_decimal(exp.get("total"))
                w_item: dict[str, Any] = {
                    "userId": user_id,
                    "warrantyId": wid,
                    "expenseId": expense_id,
                    "receiptId": receipt_id,
                    "itemDescription": cand["itemDescription"],
                    "purchaseDate": purchase_date,
                    "vendorName": exp.get("vendorName"),
                    "amount": amt_dec.quantize(Decimal("0.01")) if amt_dec is not None else None,
                    "warrantyMonths": months,
                    "warrantySource": cand.get("warrantySource"),
                    "printedSnippet": cand.get("printedSnippet"),
                    "status": "ACTIVE",
                    "proofOriginalKey": exp.get("s3Key"),
                    "proofEnhancedKey": None,
                    "remindersSent": {},
                    "version": 1,
                    "createdAt": now,
                    "updatedAt": now,
                }
                if exp_on:
                    w_item["expiresOn"] = exp_on
                if put_warranty_item_if_not_exists(warranty_table_name, w_item):
                    stats["warrantyCreated"] += 1

    print("\n=== Enrich Backfill Summary ===")
    print(f"Mode                   : {'APPLY' if apply else 'DRY RUN (no DB writes)'}")
    for k, v in stats.items():
        print(f"{k:<23}: {v}")
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Safely backfill documentType, paymentMethod, and optional deterministic warranty items (dry-run by default)."
    )
    parser.add_argument("--user-id", required=True, help="Target Cognito user sub.")
    parser.add_argument("--warranty", action="store_true", help="Also detect deterministic durable warranty items.")
    parser.add_argument("--apply", action="store_true", help="Actually write changes to DynamoDB (omit for dry-run).")
    parser.add_argument("--stack-name", default=os.environ.get("STACK_NAME", "receipt-agent-dev"))
    parser.add_argument("--bucket", default=None)
    parser.add_argument("--expenses-table", default=None)
    parser.add_argument("--warranty-table", default=None)
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", "receipt-dev"))
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", os.environ.get("AWS_DEFAULT_REGION", "us-east-1")))
    args = parser.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    bucket, expenses_table, warranty_table = _resolve_stack_resources(
        session, args.stack_name, args.bucket, args.expenses_table, args.warranty_table, args.warranty
    )
    run_backfill(
        s3_client=session.client("s3"),
        ddb_resource=session.resource("dynamodb"),
        bucket=bucket,
        expenses_table_name=expenses_table,
        warranty_table_name=warranty_table,
        user_id=args.user_id,
        include_warranty=args.warranty,
        apply=args.apply,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
