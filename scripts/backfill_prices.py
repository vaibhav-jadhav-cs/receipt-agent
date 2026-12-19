"""Safe local backfill script to populate PriceItems and PriceObservations from existing Expenses.

DEFAULT IS DRY RUN: inspects user's saved expenses without writing anything.
Makes ZERO Textract and ZERO LLM calls (deterministic only).

Usage:
  python scripts/backfill_prices.py --user-id <cognito-sub>
  python scripts/backfill_prices.py --user-id <cognito-sub> --apply
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

import boto3

ROOT_DIR = Path(__file__).resolve().parents[1]
LAYER_PYTHON = ROOT_DIR / "backend" / "layers" / "common" / "python"
if str(LAYER_PYTHON) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON))

from analytics import ist_today  # noqa: E402
from db import query_expenses_by_date_range  # noqa: E402
from item_key import normalize_line_item, verify_line_item_pricing  # noqa: E402
from price_sync import is_expense_price_eligible, sync_prices_for_expense  # noqa: E402


def _resolve_stack_config(cfn_client: Any, stack_name: str) -> dict[str, str]:
    resp = cfn_client.describe_stacks(StackName=stack_name)
    stacks = resp.get("Stacks") or []
    if not stacks:
        raise RuntimeError(f"Stack '{stack_name}' not found.")
    outputs = {o["OutputKey"]: o["OutputValue"] for o in (stacks[0].get("Outputs") or [])}
    return {
        "expensesTable": outputs["ExpensesTableName"],
        "priceItemsTable": outputs["PriceItemsTableName"],
        "priceObservationsTable": outputs["PriceObservationsTableName"],
    }


def run_backfill(
    *,
    expenses_table_name: str,
    price_items_table_name: str,
    price_obs_table_name: str,
    user_id: str,
    apply: bool = False,
) -> dict[str, int]:
    """Scan a user's existing expenses and either count dry-run candidates or sync prices."""
    expenses = query_expenses_by_date_range(expenses_table_name, user_id, raw=True)

    os.environ["EXPENSES_TABLE"] = expenses_table_name
    os.environ["PRICE_ITEMS_TABLE"] = price_items_table_name
    os.environ["PRICE_OBSERVATIONS_TABLE"] = price_obs_table_name
    os.environ["PRICE_LLM_ENABLED"] = "false"

    eligible_expenses = 0
    ineligible_expenses = 0
    candidate_observations = 0
    skipped_math = 0
    unique_keys: set[str] = set()
    recorded = 0
    deleted = 0

    for exp in expenses:
        exp_id = str(exp.get("expenseId") or "")
        if not exp_id:
            continue
        eligible = is_expense_price_eligible(exp)
        if not eligible:
            ineligible_expenses += 1
        else:
            eligible_expenses += 1
            for li in exp.get("lineItems") or []:
                if verify_line_item_pricing(li) is None:
                    skipped_math += 1
                    continue
                desc = str(li.get("description") or "").strip()
                norm = normalize_line_item(desc)
                if not norm["itemKey"]:
                    skipped_math += 1
                    continue
                candidate_observations += 1
                unique_keys.add(norm["itemKey"])

        if apply:
            res = sync_prices_for_expense(
                user_id,
                exp_id,
                expense=exp,
                expenses_table=expenses_table_name,
                price_items_table=price_items_table_name,
                price_obs_table=price_obs_table_name,
                llm_enabled=False,
            )
            recorded += int(res.get("recorded", 0))
            deleted += int(res.get("deleted", 0))

    return {
        "scannedExpenses": len(expenses),
        "eligibleExpenses": eligible_expenses,
        "ineligibleExpenses": ineligible_expenses,
        "candidateObservations": candidate_observations,
        "uniqueItemKeys": len(unique_keys),
        "skippedMath": skipped_math,
        "recorded": recorded if apply else 0,
        "deleted": deleted if apply else 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill PriceItems & PriceObservations (dry run by default).")
    parser.add_argument("--user-id", required=True, help="Cognito user sub to backfill.")
    parser.add_argument("--stack-name", default=os.environ.get("STACK_NAME", "receipt-agent-dev"))
    parser.add_argument("--expenses-table", default=os.environ.get("EXPENSES_TABLE", ""))
    parser.add_argument("--price-items-table", default=os.environ.get("PRICE_ITEMS_TABLE", ""))
    parser.add_argument("--price-obs-table", default=os.environ.get("PRICE_OBSERVATIONS_TABLE", ""))
    parser.add_argument("--apply", action="store_true", help="Write changes to DynamoDB (default is dry run).")
    args = parser.parse_args()

    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
    session = boto3.Session(profile_name=os.environ.get("AWS_PROFILE") or None, region_name=region)

    exp_tbl = args.expenses_table
    items_tbl = args.price_items_table
    obs_tbl = args.price_obs_table
    if not (exp_tbl and items_tbl and obs_tbl):
        cfg = _resolve_stack_config(session.client("cloudformation"), args.stack_name)
        exp_tbl = exp_tbl or cfg["expensesTable"]
        items_tbl = items_tbl or cfg["priceItemsTable"]
        obs_tbl = obs_tbl or cfg["priceObservationsTable"]

    # Ensure boto3 calls inside db/price_sync inherit the resolved session defaults.
    boto3.setup_default_session(profile_name=os.environ.get("AWS_PROFILE") or None, region_name=region)

    summary = run_backfill(
        expenses_table_name=exp_tbl,
        price_items_table_name=items_tbl,
        price_obs_table_name=obs_tbl,
        user_id=args.user_id,
        apply=bool(args.apply),
    )
    mode = "APPLY" if args.apply else "DRY RUN"
    print(f"[{mode}] {ist_today().isoformat()} price backfill summary for user={args.user_id}:")
    for k, v in summary.items():
        print(f"  {k}: {v}")
    if not args.apply:
        print("Re-run with --apply to persist PriceItems and PriceObservations.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
