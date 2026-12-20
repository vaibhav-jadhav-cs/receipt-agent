#!/usr/bin/env python3
"""Safe local backfill script for Supplier Credit (Payables) fields on existing expenses.

Default mode is DRY RUN (zero DynamoDB writes). Pass `--apply` to write updates.
Marks existing expenses without `paymentStatus` as PAID (`amountPaid=total`, `balanceDue="0.00"`)
and populates `supplierKey` + auto-creates `Suppliers` records.
"""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

ROOT_DIR = Path(__file__).resolve().parents[1]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from db import sanitize_for_dynamodb  # noqa: E402
from payables_ledger import ensure_supplier_record  # noqa: E402
from utils import utc_now_iso  # noqa: E402
from vendor_key import normalize_vendor_key  # noqa: E402


def backfill_user_payables(
    *,
    expenses_table_name: str,
    suppliers_table_name: str | None,
    user_id: str,
    apply: bool = False,
    ddb_resource: Any | None = None,
) -> dict[str, int]:
    """Backfill legacy expenses for `user_id` to PAID unless `paymentStatus` is already set."""
    ddb = ddb_resource or boto3.resource("dynamodb")
    exp_table = ddb.Table(expenses_table_name)

    scanned = 0
    needs_update = 0
    updated = 0
    already_set = 0

    kwargs: dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(user_id)}
    while True:
        resp = exp_table.query(**kwargs)
        for item in resp.get("Items") or []:
            scanned += 1
            if item.get("paymentStatus"):
                already_set += 1
                continue

            needs_update += 1
            total = Decimal(str(item.get("total") or "0.00")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            supplier_key = (
                str(item.get("supplierKey") or item.get("vendorKey") or normalize_vendor_key(item.get("vendorName")) or "unknown")
            )
            if apply:
                exp_table.update_item(
                    Key={"userId": user_id, "expenseId": item["expenseId"]},
                    UpdateExpression=(
                        "SET paymentStatus = :ps, amountPaid = :ap, balanceDue = :bd, "
                        "supplierKey = :sk, updatedAt = :now"
                    ),
                    ConditionExpression="attribute_not_exists(paymentStatus)",
                    ExpressionAttributeValues=sanitize_for_dynamodb(
                        {
                            ":ps": "PAID",
                            ":ap": str(total),
                            ":bd": "0.00",
                            ":sk": supplier_key,
                            ":now": utc_now_iso(),
                        }
                    ),
                )
                if suppliers_table_name and item.get("vendorName"):
                    ensure_supplier_record(
                        suppliers_table_name,
                        user_id,
                        item.get("vendorName"),
                        ddb_resource=ddb,
                    )
                updated += 1

        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key

    return {
        "scanned": scanned,
        "alreadySet": already_set,
        "needsUpdate": needs_update,
        "updated": updated,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backfill legacy expenses with default PAID payable fields (dry-run by default)."
    )
    parser.add_argument("--user-id", required=True, help="Cognito userId (sub) to backfill")
    parser.add_argument("--expenses-table", required=True, help="Expenses DynamoDB table name")
    parser.add_argument("--suppliers-table", default="", help="Optional Suppliers DynamoDB table name")
    parser.add_argument("--profile", default="receipt-dev", help="AWS CLI profile")
    parser.add_argument("--region", default="us-east-1", help="AWS region")
    parser.add_argument("--apply", action="store_true", help="Actually write updates to DynamoDB")
    args = parser.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    ddb = session.resource("dynamodb")
    summary = backfill_user_payables(
        expenses_table_name=args.expenses_table,
        suppliers_table_name=args.suppliers_table or None,
        user_id=args.user_id,
        apply=args.apply,
        ddb_resource=ddb,
    )
    mode = "APPLY" if args.apply else "DRY_RUN"
    print(f"[{mode}] Backfill summary: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
