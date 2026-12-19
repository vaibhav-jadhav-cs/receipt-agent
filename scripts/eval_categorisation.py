"""Manual evaluation harness for Strands categorisation agent against Bedrock."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import boto3

ROOT_DIR = Path(__file__).resolve().parents[1]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
CATEGORIZE_DIR = ROOT_DIR / "backend" / "functions" / "categorize_agent"
CASES_PATH = ROOT_DIR / "backend" / "tests" / "eval" / "categorisation_cases.json"

for p in (str(LAYER_PYTHON_DIR), str(CATEGORIZE_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from config import DEFAULT_CATEGORIES  # noqa: E402
from llm_provider import create_strands_model  # noqa: E402
from vendor_key import normalize_vendor_key  # noqa: E402
import app as categorize_app  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate Strands categorisation agent on Indian merchants.")
    parser.add_argument(
        "--provider",
        choices=["bedrock", "gemini"],
        default="bedrock",
        help="LLM backend provider (default: bedrock).",
    )
    parser.add_argument("--model-id", required=True, help="Approved Bedrock or Gemini model ID.")
    parser.add_argument("--region", default="us-east-1", help="AWS region (default: us-east-1).")
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", "receipt-dev"), help="AWS CLI profile.")
    parser.add_argument(
        "--gemini-api-key-param",
        default=os.environ.get("GEMINI_API_KEY_PARAM", "/receipt-agent/dev/gemini-api-key"),
        help="SSM Parameter Store SecureString name for Gemini API key (when --provider gemini).",
    )
    parser.add_argument("--limit", type=int, default=0, help="Optional cap on number of cases to run.")
    args = parser.parse_args()

    cases: list[dict[str, Any]] = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    if args.limit > 0:
        cases = cases[: args.limit]

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    if args.provider == "gemini":
        os.environ["GEMINI_API_KEY_PARAM"] = args.gemini_api_key_param
        model = create_strands_model(
            role="categorizer",
            temperature=0.0,
            max_tokens=512,
            provider_override="gemini",
            model_id_override=args.model_id,
            ssm_client_factory=lambda: session.client("ssm"),
        )
    else:
        model = create_strands_model(
            role="categorizer",
            temperature=0.0,
            max_tokens=512,
            provider_override="bedrock",
            model_id_override=args.model_id,
            boto_session=session,
        )

    allowed = list(DEFAULT_CATEGORIES)
    total_cases = 0
    correct_all = 0
    easy_total = 0
    easy_correct = 0
    total_in = 0
    total_out = 0
    confusions: list[dict[str, Any]] = []

    for idx, case in enumerate(cases, start=1):
        vendor_name = case["vendorName"]
        vendor_key = normalize_vendor_key(vendor_name)
        prompt = categorize_app._build_agent_prompt(
            {
                "vendorName": vendor_name,
                "lineItems": [{"description": d} for d in case.get("lineItemDescriptions", [])],
                "total": case.get("total"),
                "currency": case.get("currency"),
                "gstin": case.get("gstin"),
            },
            vendor_key,
        )
        recorded, usage = categorize_app._run_strands_agent_with_retry(
            model=model,
            prompt=prompt,
            allowed_categories=allowed,
            history_rows=[],
        )
        predicted = (recorded or {}).get("category") or "NONE"
        expected = case["expectedCategory"]
        is_hard = bool(case.get("hard", False))

        total_cases += 1
        total_in += usage["inputTokens"]
        total_out += usage["outputTokens"]
        if predicted == expected:
            correct_all += 1
        else:
            confusions.append(
                {
                    "index": idx,
                    "vendorName": vendor_name,
                    "expected": expected,
                    "predicted": predicted,
                    "hard": is_hard,
                }
            )

        if not is_hard:
            easy_total += 1
            if predicted == expected:
                easy_correct += 1

        print(f"[{idx:02d}/{len(cases)}] {vendor_name} -> {predicted} (expected: {expected})")

    overall_acc = (correct_all / total_cases * 100.0) if total_cases else 0.0
    easy_acc = (easy_correct / easy_total * 100.0) if easy_total else 0.0

    print("\n=== Evaluation Summary ===")
    print(f"Overall accuracy      : {correct_all}/{total_cases} ({overall_acc:.1f}%)")
    print(f"Non-ambiguous accuracy: {easy_correct}/{easy_total} ({easy_acc:.1f}%)")
    print(f"Token usage           : input={total_in}, output={total_out}, total={total_in + total_out}")

    if confusions:
        print("\n=== Confusions ===")
        for item in confusions:
            tag = " [hard]" if item["hard"] else ""
            print(f"- {item['vendorName']}{tag}: expected '{item['expected']}', got '{item['predicted']}'")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
