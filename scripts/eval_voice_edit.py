"""Manual evaluation harness for voice_edit (AI + server validation across locales and negative cases)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

import boto3

ROOT_DIR = Path(__file__).resolve().parents[1]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
VOICE_EDIT_DIR = ROOT_DIR / "backend" / "functions" / "voice_edit"
CASES_PATH = ROOT_DIR / "backend" / "tests" / "eval" / "voice_edit_cases.json"

for p in (str(LAYER_PYTHON_DIR), str(VOICE_EDIT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from analytics import ist_now  # noqa: E402
from config import DEFAULT_CATEGORIES  # noqa: E402
from editable_fields import build_voice_edit_tool_schema, extract_prompt_context_fields  # noqa: E402
from llm_provider import invoke_structured_text_tool  # noqa: E402
import app as voice_edit_app  # noqa: E402


def _resolve_expected_date(token: str, today_ist: Any) -> str:
    if token == "REL_TODAY":
        return today_ist.isoformat()
    if token == "REL_YESTERDAY":
        return (today_ist - timedelta(days=1)).isoformat()
    if token == "REL_DAY_BEFORE":
        return (today_ist - timedelta(days=2)).isoformat()
    if token == "REL_LAST_FRIDAY":
        days_back = (today_ist.weekday() - 4) % 7 or 7
        return (today_ist - timedelta(days=days_back)).isoformat()
    if token.startswith("CURRENT_YEAR-"):
        return token.replace("CURRENT_YEAR", str(today_ist.year), 1)
    return token


def _score_case(
    expected: dict[str, Any],
    patch: dict[str, Any],
    *,
    current_tags: list[str],
    today_ist: Any,
    negative: bool,
) -> tuple[int, int, list[str]]:
    """Return `(matched_fields, total_expected_fields, mismatches)`."""
    if negative:
        if not patch:
            return 1, 1, []
        return 0, 1, [f"False positive on negative case: got fields {list(patch.keys())}"]

    matched = 0
    total = 0
    mismatches: list[str] = []

    for key, raw_exp in expected.items():
        if key in ("addTags", "removeTags"):
            total += 1
            actual_tags = patch.get("tags", {}).get("new")
            if not isinstance(actual_tags, list):
                mismatches.append(f"{key}: expected tags patch, missing")
                continue
            exp_list = [t.lower() for t in raw_exp]
            if key == "addTags":
                ok = all(t in actual_tags for t in exp_list)
            else:
                ok = all(t not in actual_tags for t in exp_list)
            if ok:
                matched += 1
            else:
                mismatches.append(f"{key}: expected {exp_list}, resulting tags={actual_tags}")
            continue

        total += 1
        exp_val = (
            _resolve_expected_date(raw_exp, today_ist)
            if key == "invoiceDate" and isinstance(raw_exp, str)
            else raw_exp
        )
        got_entry = patch.get(key)
        got_val = got_entry.get("new") if isinstance(got_entry, dict) else None
        if got_val == exp_val:
            matched += 1
        else:
            mismatches.append(f"{key}: expected={exp_val!r}, got={got_val!r}")

    return matched, total, mismatches


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate voice-edit extraction across English, Hinglish, Hindi, and negatives.")
    parser.add_argument("--provider", choices=["bedrock", "gemini"], default="gemini")
    parser.add_argument("--model-id", required=True, help="Approved Bedrock or Gemini model ID.")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", "receipt-dev"))
    parser.add_argument(
        "--gemini-api-key-param",
        default=os.environ.get("GEMINI_API_KEY_PARAM", "/receipt-agent/dev/gemini-api-key"),
    )
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    cases: list[dict[str, Any]] = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    if args.limit > 0:
        cases = cases[: args.limit]

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    os.environ["LLM_PROVIDER"] = args.provider
    if args.provider == "gemini":
        os.environ["GEMINI_API_KEY_PARAM"] = args.gemini_api_key_param
        os.environ["GEMINI_MODEL_ID"] = args.model_id
        ssm_factory = lambda: session.client("ssm")
        bedrock_client = None
    else:
        os.environ["CHAT_MODEL_ID"] = args.model_id
        ssm_factory = None
        bedrock_client = session.client("bedrock-runtime")

    allowed = list(DEFAULT_CATEGORIES)
    now_ist = ist_now()
    today_ist = now_ist.date()
    weekday_ist = now_ist.strftime("%A")

    baseline_expense = {
        "expenseId": "eval-exp",
        "vendorName": "Sample Store",
        "invoiceDate": (today_ist - timedelta(days=5)).isoformat(),
        "total": "420.00",
        "category": "Other",
        "expenseType": None,
        "clientProject": None,
        "reimbursable": False,
        "tags": ["trip"],
        "taxableValue": "400.00",
        "cgst": "10.00",
        "sgst": "10.00",
        "igst": None,
        "cess": None,
    }

    total_fields = 0
    matched_fields = 0
    neg_total = 0
    neg_fp = 0
    locale_stats: dict[str, dict[str, int]] = {}
    failures: list[dict[str, Any]] = []
    total_in = 0
    total_out = 0

    for case in cases:
        locale = case["locale"]
        is_neg = bool(case.get("negative"))
        _, _, response = invoke_structured_text_tool(
            role="voice_edit",
            system_prompt=voice_edit_app._build_system_prompt(),
            user_prompt=voice_edit_app._build_user_prompt(
                transcript=case["transcript"],
                locale=locale,
                today_ist=today_ist,
                weekday_ist=weekday_ist,
                allowed_categories=allowed,
                current_context=extract_prompt_context_fields(baseline_expense),
            ),
            tool_name=voice_edit_app._TOOL_NAME,
            tool_description=voice_edit_app._TOOL_DESCRIPTION,
            json_schema=build_voice_edit_tool_schema(),
            max_tokens=512,
            temperature=0.0,
            provider_override=args.provider,
            model_id_override=args.model_id,
            bedrock_client=bedrock_client,
            ssm_client_factory=ssm_factory,
        )
        parsed, usage = voice_edit_app._extract_tool_output(response)
        total_in += usage["inputTokens"]
        total_out += usage["outputTokens"]

        enforced = voice_edit_app.enforce_voice_patch(
            raw_output=parsed or {"edits": [], "unrecognised": []},
            current_expense=baseline_expense,
            allowed_categories=allowed,
            today_ist=today_ist,
        )
        m, t, errs = _score_case(
            case["expected"],
            enforced["patch"],
            current_tags=baseline_expense["tags"],
            today_ist=today_ist,
            negative=is_neg,
        )

        stat = locale_stats.setdefault(locale, {"matched": 0, "total": 0})
        stat["matched"] += m
        stat["total"] += t

        if is_neg:
            neg_total += 1
            if errs:
                neg_fp += 1
        else:
            matched_fields += m
            total_fields += t

        if errs:
            failures.append({"id": case["id"], "locale": locale, "errors": errs})

        print(f"[{case['id']} | {locale}] {'OK' if not errs else 'FAIL'}")

    field_acc = (matched_fields / total_fields * 100.0) if total_fields else 0.0
    neg_fp_rate = (neg_fp / neg_total * 100.0) if neg_total else 0.0

    print("\n=== Voice Edit Evaluation Summary ===")
    print(f"Provider/Model      : {args.provider} / {args.model_id}")
    print(f"Total cases         : {len(cases)}")
    print(f"Field accuracy      : {matched_fields}/{total_fields} ({field_acc:.1f}%)")
    print(f"Negative FP rate    : {neg_fp}/{neg_total} ({neg_fp_rate:.1f}%)")
    print("Per-locale scores   :")
    for loc, st in sorted(locale_stats.items()):
        pct = (st["matched"] / st["total"] * 100.0) if st["total"] else 0.0
        print(f"  - {loc}: {st['matched']}/{st['total']} ({pct:.1f}%)")
    print(f"Token usage         : in={total_in}, out={total_out}")
    if failures:
        print("\nFailures:")
        for item in failures:
            print(f"  - {item['id']} ({item['locale']}): {'; '.join(item['errors'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
