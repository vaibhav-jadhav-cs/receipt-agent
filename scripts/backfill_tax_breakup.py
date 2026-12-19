"""Safe local backfill script for GST tax breakup extraction.

Re-parses stored raw Textract JSON in S3 (`processed/{userId}/{receiptId}/textract.json`),
makes ZERO Textract or LLM calls, preserves any fields present in `editHistory`,
prints a before/after summary, and writes to DynamoDB ONLY when `--apply` is passed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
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

from config import PROCESSED_PREFIX, ExpenseStatus  # noqa: E402
from db import query_dup_hash_matches, sanitize_for_dynamodb  # noqa: E402
from parsing import decimals_to_str, extraction_to_dynamodb_fields, normalize_textract_expense  # noqa: E402
from utils import utc_now_iso  # noqa: E402
from validation import compute_dup_hash, validate_expense  # noqa: E402

TAX_BREAKUP_SCALAR_FIELDS: tuple[str, ...] = (
    "taxableValue",
    "cgst",
    "sgst",
    "igst",
    "cess",
)
_PRESERVED_PRIOR_ISSUE_CODES = frozenset(
    {
        "SOURCES_DISAGREE",
        "LLM_FALLBACK_FAILED",
        "BEDROCK_FALLBACK_FAILED",
        "FALLBACK_LIMIT_REACHED",
        "CATEGORISATION_FAILED",
        "CATEGORY_UNCERTAIN",
        "CATEGORY_LIMIT_REACHED",
        "LOW_CATEGORY_CONFIDENCE",
    }
)


def _resolve_stack_resources(
    session: boto3.Session,
    stack_name: str,
    explicit_bucket: str | None,
    explicit_table: str | None,
) -> tuple[str, str]:
    if explicit_bucket and explicit_table:
        return explicit_bucket, explicit_table

    cfn = session.client("cloudformation")
    resp = cfn.describe_stacks(StackName=stack_name)
    stacks = resp.get("Stacks") or []
    if not stacks:
        raise RuntimeError(f"CloudFormation stack '{stack_name}' not found.")

    outputs = {
        out["OutputKey"]: out["OutputValue"]
        for out in stacks[0].get("Outputs", [])
        if out.get("OutputKey") and out.get("OutputValue")
    }
    bucket = explicit_bucket or outputs.get("BucketName")
    table = explicit_table or outputs.get("ExpensesTableName")
    if not bucket or not table:
        raise RuntimeError(
            "Unable to resolve BucketName or ExpensesTableName from stack outputs; pass --bucket and --table-name explicitly."
        )
    return bucket, table


def _query_all_user_expenses(ddb_table: Any, user_id: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(user_id)}
    while True:
        page = ddb_table.query(**kwargs)
        items.extend(page.get("Items", []))
        last_key = page.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key
    return items


def _fmt_summary_val(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, Decimal):
        return format(val, "f")
    return str(val)


def backfill_user_tax_breakup(
    *,
    user_id: str,
    bucket: str,
    expenses_table_name: str,
    session: boto3.Session | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """
    Re-parse stored S3 Textract JSON for a user's expenses and compute GST breakup updates.
    Never calls Textract or any LLM, and never overwrites fields recorded in `editHistory`.
    """
    aws_session = session or boto3.Session()
    s3 = aws_session.client("s3")
    ddb = aws_session.resource("dynamodb")
    table = ddb.Table(expenses_table_name)

    expenses = _query_all_user_expenses(table, user_id)
    now = utc_now_iso()

    scanned = len(expenses)
    missing_json = 0
    unchanged = 0
    updated_count = 0
    changes: list[dict[str, Any]] = []

    for exp in expenses:
        expense_id = str(exp.get("expenseId") or "")
        receipt_id = str(exp.get("receiptId") or expense_id)
        if not expense_id:
            continue

        textract_key = f"{PROCESSED_PREFIX}/{user_id}/{receipt_id}/textract.json"
        try:
            obj = s3.get_object(Bucket=bucket, Key=textract_key)
            raw_textract = json.loads(obj["Body"].read().decode("utf-8"))
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404", "NotFound"):
                missing_json += 1
                continue
            raise

        parsed = normalize_textract_expense(raw_textract)
        parsed_ddb = extraction_to_dynamodb_fields(parsed)

        edit_history = exp.get("editHistory") or []
        edited_fields = {
            str(entry.get("field"))
            for entry in edit_history
            if isinstance(entry, dict) and entry.get("field")
        }

        updated_item = dict(exp)
        field_diffs: dict[str, tuple[Any, Any]] = {}

        # Respect user edits in editHistory: never overwrite edited tax or base amount fields.
        for field in TAX_BREAKUP_SCALAR_FIELDS:
            if field in edited_fields:
                continue
            new_val = parsed_ddb.get(field)
            old_val = exp.get(field)
            if old_val != new_val:
                field_diffs[field] = (old_val, new_val)
            updated_item[field] = new_val

        if "taxableValue" not in edited_fields:
            new_derived = bool(parsed_ddb.get("taxableValueDerived", False))
            if exp.get("taxableValueDerived") != new_derived:
                field_diffs["taxableValueDerived"] = (exp.get("taxableValueDerived"), new_derived)
            updated_item["taxableValueDerived"] = new_derived

        new_rates = parsed_ddb.get("rates") or {}
        if exp.get("rates") != new_rates:
            updated_item["rates"] = new_rates

        new_breakup_source = parsed_ddb.get("taxBreakupSource") or "NONE"
        if exp.get("taxBreakupSource") != new_breakup_source:
            updated_item["taxBreakupSource"] = new_breakup_source

        existing_conf = dict(exp.get("fieldConfidence") or {})
        parsed_conf = parsed_ddb.get("fieldConfidence") or {}
        for field in TAX_BREAKUP_SCALAR_FIELDS:
            if field not in edited_fields and field in parsed_conf:
                existing_conf[field] = parsed_conf[field]
        updated_item["fieldConfidence"] = existing_conf

        prior_issues = [
            issue
            for issue in (exp.get("issues") or [])
            if isinstance(issue, dict) and issue.get("code") in _PRESERVED_PRIOR_ISSUE_CODES
        ]
        dup_hash = exp.get("dupHash") or compute_dup_hash(
            updated_item.get("vendorName"),
            updated_item.get("invoiceDate"),
            updated_item.get("total"),
        )
        existing_dup_ids = (
            query_dup_hash_matches(expenses_table_name, user_id, str(dup_hash))
            if dup_hash
            else []
        )
        revalidation = validate_expense(
            updated_item,
            existing_dup_ids=existing_dup_ids,
            current_expense_id=expense_id,
            prior_issues=prior_issues,
        )

        issues_changed = (exp.get("issues") or []) != revalidation["issues"]
        if not field_diffs and not issues_changed and "taxBreakupSource" in exp:
            unchanged += 1
            continue

        new_status = exp.get("status")
        if new_status != ExpenseStatus.CONFIRMED.value:
            new_status = (
                ExpenseStatus.NEEDS_REVIEW.value
                if revalidation["needsReview"]
                else ExpenseStatus.VALIDATED.value
            )

        changes.append(
            {
                "expenseId": expense_id,
                "invoiceDate": exp.get("invoiceDate"),
                "taxBreakupSource": new_breakup_source,
                "before": {k: _fmt_summary_val(exp.get(k)) for k in TAX_BREAKUP_SCALAR_FIELDS},
                "after": {k: _fmt_summary_val(updated_item.get(k)) for k in TAX_BREAKUP_SCALAR_FIELDS},
                "editedFieldsSkipped": sorted(edited_fields & set(TAX_BREAKUP_SCALAR_FIELDS)),
                "issueCodesAfter": [i["code"] for i in revalidation["issues"]],
            }
        )

        if apply:
            set_updates: dict[str, Any] = {
                "taxableValue": updated_item.get("taxableValue"),
                "cgst": updated_item.get("cgst"),
                "sgst": updated_item.get("sgst"),
                "igst": updated_item.get("igst"),
                "cess": updated_item.get("cess"),
                "rates": updated_item.get("rates"),
                "taxBreakupSource": new_breakup_source,
                "taxableValueDerived": bool(updated_item.get("taxableValueDerived", False)),
                "fieldConfidence": existing_conf,
                "issues": revalidation["issues"],
                "needsReview": revalidation["needsReview"],
                "status": new_status,
                "updatedAt": now,
            }
            expr_names: dict[str, str] = {"#status": "status"}
            expr_values: dict[str, Any] = {}
            set_clauses: list[str] = []
            for idx, (attr, val) in enumerate(set_updates.items()):
                name_key = "#status" if attr == "status" else f"#f{idx}"
                expr_names[name_key] = attr
                val_key = f":v{idx}"
                expr_values[val_key] = sanitize_for_dynamodb(val)
                set_clauses.append(f"{name_key} = {val_key}")

            table.update_item(
                Key={"userId": user_id, "expenseId": expense_id},
                UpdateExpression="SET " + ", ".join(set_clauses),
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
            )
            updated_count += 1

    return {
        "dryRun": not apply,
        "scanned": scanned,
        "missingTextractJson": missing_json,
        "unchanged": unchanged,
        "wouldUpdate": len(changes),
        "updated": updated_count,
        "changes": decimals_to_str(changes),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Safely backfill GST breakup fields from archived S3 Textract JSON (dry run by default)."
    )
    parser.add_argument("--user-id", required=True, help="Cognito user sub (partition key).")
    parser.add_argument("--apply", action="store_true", help="Persist updates to DynamoDB (default is dry run).")
    parser.add_argument("--stack-name", default="receipt-agent-dev", help="SAM stack name for resource discovery.")
    parser.add_argument("--bucket", default=None, help="Explicit S3 bucket name (optional).")
    parser.add_argument("--table-name", default=None, help="Explicit Expenses DynamoDB table name (optional).")
    parser.add_argument("--region", default=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1")
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE") or None)

    args = parser.parse_args(argv)
    session_kwargs: dict[str, Any] = {"region_name": args.region}
    if args.profile:
        session_kwargs["profile_name"] = args.profile
    session = boto3.Session(**session_kwargs)

    bucket, table_name = _resolve_stack_resources(session, args.stack_name, args.bucket, args.table_name)
    summary = backfill_user_tax_breakup(
        user_id=args.user_id,
        bucket=bucket,
        expenses_table_name=table_name,
        session=session,
        apply=bool(args.apply),
    )

    mode = "APPLY" if args.apply else "DRY RUN (no DynamoDB writes)"
    print(f"Backfill mode: {mode}")
    print(
        f"Scanned: {summary['scanned']} | Missing textract.json: {summary['missingTextractJson']} "
        f"| Unchanged: {summary['unchanged']} | Eligible changes: {summary['wouldUpdate']} "
        f"| Written: {summary['updated']}"
    )
    for row in summary["changes"]:
        print(
            f"- {row['expenseId']} ({row.get('invoiceDate') or 'no-date'}) "
            f"[{row['taxBreakupSource']}]"
        )
        print(f"    before: {row['before']}")
        print(f"    after:  {row['after']}")
        if row["editedFieldsSkipped"]:
            print(f"    preserved user-edited fields: {row['editedFieldsSkipped']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
