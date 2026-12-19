"""Delete only synthetic isDemo=true records for a given Cognito user sub."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

ROOT_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seed_demo_data import _resolve_expenses_table  # noqa: E402


def _delete_demo_rows_for_user(
    dynamodb_resource: Any,
    table_name: str,
    user_id: str,
    sort_key_name: str,
) -> int:
    table = dynamodb_resource.Table(table_name)
    to_delete: list[dict[str, str]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("userId").eq(user_id),
        "ProjectionExpression": f"userId, {sort_key_name}, isDemo",
    }
    while True:
        resp = table.query(**query_kwargs)
        for item in resp.get("Items", []):
            if item.get("isDemo") is True:
                to_delete.append({"userId": str(item["userId"]), sort_key_name: str(item[sort_key_name])})
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    with table.batch_writer() as batch:
        for key in to_delete:
            batch.delete_item(Key=key)

    return len(to_delete)


def delete_demo_expenses_for_user(dynamodb_resource: Any, table_name: str, user_id: str) -> int:
    return _delete_demo_rows_for_user(dynamodb_resource, table_name, user_id, "expenseId")


def main() -> int:
    parser = argparse.ArgumentParser(description="Remove only isDemo=true synthetic items for a user.")
    parser.add_argument("--user-id", required=True, help="Cognito user sub (UUID).")
    parser.add_argument("--stack-name", default="receipt-agent-dev", help="SAM stack name (default: receipt-agent-dev).")
    parser.add_argument("--table-name", default=None, help="Optional explicit Expenses DynamoDB table name.")
    parser.add_argument("--region", default="us-east-1", help="AWS region (default: us-east-1).")
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", "receipt-dev"), help="AWS CLI profile.")
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Required explicit confirmation flag before deleting synthetic items from DynamoDB.",
    )
    args = parser.parse_args()

    if not args.confirm:
        print("Refusing to delete from DynamoDB without explicit --confirm flag.", file=sys.stderr)
        return 1

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    ddb = session.resource("dynamodb")
    table_name = _resolve_expenses_table(session, args.stack_name, args.table_name)
    deleted = delete_demo_expenses_for_user(ddb, table_name, args.user_id)
    print(f"Deleted {deleted} isDemo expense(s) from {table_name} for userId={args.user_id}.")

    try:
        cfn = session.client("cloudformation")
        outputs = {
            o["OutputKey"]: o["OutputValue"]
            for o in cfn.describe_stacks(StackName=args.stack_name)["Stacks"][0].get("Outputs", [])
        }
        for output_key, sk_name in (
            ("BudgetsTableName", "budgetKey"),
            ("PriceItemsTableName", "itemKey"),
            ("PriceObservationsTableName", "obsKey"),
            ("ExpenseDraftsTableName", "draftId"),
        ):
            tbl = outputs.get(output_key)
            if tbl:
                cnt = _delete_demo_rows_for_user(ddb, tbl, args.user_id, sk_name)
                if cnt:
                    print(f"Deleted {cnt} isDemo row(s) from {tbl}.")
    except Exception:
        pass

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
