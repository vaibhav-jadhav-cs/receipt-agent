"""Manual evaluation harness for Step 5 chat agent (checks tool-computed numbers vs ground truth)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
from moto import mock_aws
from strands.models import BedrockModel

ROOT_DIR = Path(__file__).resolve().parents[1]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
CHAT_DIR = ROOT_DIR / "backend" / "functions" / "chat_agent"
SCRIPTS_DIR = Path(__file__).resolve().parent

for p in (str(LAYER_PYTHON_DIR), str(CHAT_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from analytics import (  # noqa: E402
    aggregate_expenses,
    compute_gst_summary,
    current_financial_year_start,
    filter_expenses_for_analytics,
    financial_year_range,
    fmt_money,
    ist_today,
    resolve_relative_period,
)
from seed_demo_data import build_synthetic_demo_expenses  # noqa: E402
import app as chat_app  # noqa: E402


def _ground_truth_cases(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build 20 deterministic ground-truth Q&A checks directly from `items`."""
    today = ist_today()
    this_m = resolve_relative_period("this month", today)
    last_m = resolve_relative_period("last month", today)
    fy_start = current_financial_year_start(today)
    fy_from, fy_to = financial_year_range(fy_start)

    def _in_range(rows: list[dict[str, Any]], f_d: str, t_d: str) -> list[dict[str, Any]]:
        return [r for r in rows if f_d <= str(r.get("invoiceDate") or "") <= t_d]

    def _total_for(f_d: str, t_d: str, category: str | None = None, vendor: str | None = None) -> str:
        inc, _ = filter_expenses_for_analytics(
            _in_range(items, f_d, t_d), category=category, vendor=vendor
        )
        tot = sum((Decimal(str(r.get("total") or "0")) for r in inc), Decimal("0"))
        return fmt_money(tot)

    def _gst_for(f_d: str, t_d: str) -> str:
        rep = compute_gst_summary(_in_range(items, f_d, t_d), period_label="FY", from_date=f_d, to_date=t_d)
        return rep["currencies"][0]["totalTax"]

    def _top_vendor(f_d: str, t_d: str) -> str:
        inc, _ = filter_expenses_for_analytics(_in_range(items, f_d, t_d))
        agg = aggregate_expenses(inc, group_by="vendor", metric="sum")
        return agg["groups"][0]["group"] if agg["groups"] else "None"

    cases = [
        {"q": "How much did I spend this month?", "expected": [_total_for(this_m["from"], this_m["to"])]},
        {"q": "How much did I spend last month?", "expected": [_total_for(last_m["from"], last_m["to"])]},
        {"q": "What is my total spending this financial year?", "expected": [_total_for(fy_from, fy_to)]},
        {"q": "How much did I spend on Travel this month?", "expected": [_total_for(this_m["from"], this_m["to"], category="Travel")]},
        {"q": "How much did I spend on Groceries this financial year?", "expected": [_total_for(fy_from, fy_to, category="Groceries")]},
        {"q": "How much did I spend on Fuel this financial year?", "expected": [_total_for(fy_from, fy_to, category="Fuel")]},
        {"q": "How much did I pay Bharti Airtel this financial year?", "expected": [_total_for(fy_from, fy_to, vendor="Airtel")]},
        {"q": "How much did I spend on Netflix this financial year?", "expected": [_total_for(fy_from, fy_to, vendor="Netflix")]},
        {"q": "How much did I spend at Croma this month?", "expected": [_total_for(this_m["from"], this_m["to"], vendor="Croma")]},
        {"q": "How much did I spend at Blue Tokai this month?", "expected": [_total_for(this_m["from"], this_m["to"], vendor="Blue Tokai")]},
        {"q": "How much did I spend on Zoho Books this financial year?", "expected": [_total_for(fy_from, fy_to, vendor="Zoho Books")]},
        {"q": "What is my total extracted GST this financial year?", "expected": [_gst_for(fy_from, fy_to)]},
        {"q": "Who is my top vendor this financial year?", "expected": [_top_vendor(fy_from, fy_to)]},
        {"q": "How much did I spend on Utilities this month?", "expected": [_total_for(this_m["from"], this_m["to"], category="Utilities")]},
        {"q": "How much did I spend on Entertainment last month?", "expected": [_total_for(last_m["from"], last_m["to"], category="Entertainment")]},
        {"q": "What was my total Software & Subscriptions spend this financial year?", "expected": [_total_for(fy_from, fy_to, category="Software & Subscriptions")]},
        {"q": "How much did I spend on Transport this month?", "expected": [_total_for(this_m["from"], this_m["to"], category="Transport")]},
        {"q": "Find my Croma Electronics receipt.", "expected": ["18500.00"]},
        {"q": "How much did I spend on Food & Dining this financial year?", "expected": [_total_for(fy_from, fy_to, category="Food & Dining")]},
        {"q": "How much did I spend in 2020-01?", "expected": ["0"]},
    ]
    return cases


def _normalize_text_for_match(text: str) -> str:
    return text.replace(",", "").lower()


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate Step 5 chat agent accuracy against deterministic ground truth.")
    parser.add_argument("--model-id", required=True, help="Approved Bedrock model or inference profile ID.")
    parser.add_argument("--region", default="us-east-1", help="AWS region (default: us-east-1).")
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", "receipt-dev"), help="AWS CLI profile.")
    parser.add_argument("--limit", type=int, default=0, help="Optional max number of questions to evaluate.")
    args = parser.parse_args()

    real_session = boto3.Session(profile_name=args.profile, region_name=args.region)
    model = BedrockModel(
        boto_session=real_session,
        model_id=args.model_id,
        temperature=0.0,
        max_tokens=1024,
        streaming=False,
    )

    user_id = "eval-user-1"
    demo_items = build_synthetic_demo_expenses(user_id, months=6)
    cases = _ground_truth_cases(demo_items)
    if args.limit > 0:
        cases = cases[: args.limit]

    passed = 0
    failures: list[dict[str, Any]] = []
    total_tokens = 0

    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=args.region)
        table = ddb.create_table(
            TableName="eval-expenses",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "userId", "AttributeType": "S"},
                {"AttributeName": "expenseId", "AttributeType": "S"},
                {"AttributeName": "invoiceDate", "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "userId", "AttributeType": "HASH"},
                {"AttributeName": "expenseId", "AttributeType": "RANGE"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "ByDate",
                    "KeySchema": [
                        {"AttributeName": "userId", "KeyType": "HASH"},
                        {"AttributeName": "invoiceDate", "AttributeType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        )
        table.wait_until_exists()
        with table.batch_writer() as batch:
            for item in demo_items:
                batch.put_item(Item=item)

        os.environ["EXPENSES_TABLE"] = "eval-expenses"
        os.environ["CHAT_MODEL_ID"] = args.model_id

        for idx, case in enumerate(cases, start=1):
            res = chat_app.run_chat_turn(
                user_id=user_id,
                session_id=f"eval-{idx}",
                message=case["q"],
                prior_messages=[],
                model_factory=lambda _mid: model,
            )
            if not res.get("ok"):
                failures.append({"index": idx, "question": case["q"], "error": res.get("message")})
                print(f"[{idx:02d}/{len(cases)}] FAIL ({res.get('code')}): {case['q']}")
                continue

            total_tokens += res["tokenUsage"]["totalTokens"]
            combined_haystack = _normalize_text_for_match(
                res["answer"] + "\n" + json.dumps(res.get("toolResults") or [])
            )
            missing = [
                exp for exp in case["expected"] if exp.lower().replace(",", "") not in combined_haystack
            ]
            if not missing:
                passed += 1
                print(f"[{idx:02d}/{len(cases)}] PASS: {case['q']} -> {case['expected']}")
            else:
                failures.append(
                    {
                        "index": idx,
                        "question": case["q"],
                        "expected": case["expected"],
                        "missing": missing,
                        "answer": res["answer"][:200],
                    }
                )
                print(f"[{idx:02d}/{len(cases)}] FAIL: {case['q']} (missing {missing})")

    acc = (passed / len(cases) * 100.0) if cases else 0.0
    print("\n=== Chat Evaluation Summary ===")
    print(f"Accuracy    : {passed}/{len(cases)} ({acc:.1f}%)")
    print(f"Total tokens: {total_tokens}")
    if failures:
        print("\n=== Failures ===")
        for f in failures:
            print(f"- Q{f['index']}: {f['question']} -> {f.get('error') or f.get('missing')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
