"""Offline evaluation of the deterministic Autopilot policy over PERSONAL and BUSINESS sample sets."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMON_DIR = ROOT / "backend" / "layers" / "common" / "python"
if str(COMMON_DIR) not in sys.path:
    sys.path.insert(0, str(COMMON_DIR))

from analytics import ist_today
from autopilot_policy import default_autopilot_settings, evaluate_auto_approve
from validation import compute_gstin_check_char


def _valid_gstin(prefix14: str = "29AABCT1234F1Z") -> str:
    return prefix14 + compute_gstin_check_char(prefix14)


def _eval_suite(name: str, settings: dict, cases: list[tuple[dict, dict, bool]]) -> int:
    approved = 0
    wrong = 0
    exceptions: list[str] = []
    for exp, v_stats, expected_approve in cases:
        res = evaluate_auto_approve(exp, settings=settings, vendor_stats=v_stats)
        if res["approved"]:
            approved += 1
            if not expected_approve:
                wrong += 1
        else:
            exceptions.append(f"{exp['expenseId']}: {res['reason']}")
    rate = (approved / len(cases)) * 100
    print(f"[{name}] Bills={len(cases)}, Auto-approved={approved} ({rate:.1f}%), Wrong={wrong}")
    for line in exceptions:
        print(f"  Exception -> {line}")
    return wrong


def run_eval() -> int:
    today_str = ist_today().isoformat()

    # 1. PERSONAL set (10 bills: 9 routine -> approved, 1 4x spike -> flagged)
    p_settings = default_autopilot_settings(opted_in=True, account_type="PERSONAL")
    p_settings["trustState"] = "SAFE"
    personal_cases = [
        *[
            (
                {
                    "expenseId": f"p-ok-{i}",
                    "vendorName": "Reliance Fresh",
                    "invoiceDate": today_str,
                    "currency": "INR",
                    "subtotal": "1000.00",
                    "tax": "50.00",
                    "total": "1050.00",
                    "overallConfidence": "94",
                    "lineItems": [{"description": "Groceries", "price": "1000.00"}],
                    "issues": [],
                },
                {"confirmedCount": 3, "usualAmount": "950.00"},
                True,
            )
            for i in range(1, 10)
        ],
        (
            {
                "expenseId": "p-exc-1",
                "vendorName": "Reliance Fresh",
                "invoiceDate": today_str,
                "currency": "INR",
                "subtotal": "3000.00",
                "tax": "100.00",
                "total": "4000.00",
                "overallConfidence": "91",
                "lineItems": [{"description": "Bulk", "price": "3000.00"}],
                "issues": [],
            },
            {"confirmedCount": 3, "usualAmount": "950.00"},
            False,
        ),
    ]

    # 2. BUSINESS set (10 supplier bills: 7 routine large bills -> approved, 3 exceptions -> flagged)
    b_settings = default_autopilot_settings(opted_in=True, account_type="BUSINESS")
    b_settings["trustState"] = "SAFE"
    gstin = _valid_gstin("27AABCP1234L1Z")
    business_cases = [
        *[
            (
                {
                    "expenseId": f"b-ok-{i}",
                    "vendorName": "Patel Distributors",
                    "invoiceDate": today_str,
                    "currency": "INR",
                    "gstin": gstin,
                    "subtotal": "60000.00",
                    "tax": "10800.00",
                    "cgst": "5400.00",
                    "sgst": "5400.00",
                    "total": "70800.00",
                    "overallConfidence": "95",
                    "lineItems": [{"description": "Wholesale Stock", "price": "60000.00"}],
                    "issues": [],
                },
                {"confirmedCount": 5, "usualAmount": "70000.00"},
                True,
            )
            for i in range(1, 8)
        ],
        # Exception 1: 4.2x usual -> exceeds safety limit / 3x rule
        (
            {
                "expenseId": "b-spike",
                "vendorName": "Patel Distributors",
                "invoiceDate": today_str,
                "currency": "INR",
                "gstin": gstin,
                "subtotal": "203389.83",
                "tax": "36610.17",
                "igst": "36610.17",
                "total": "240000.00",
                "overallConfidence": "96",
                "issues": [],
            },
            {"confirmedCount": 5, "usualAmount": "57000.00"},
            False,
        ),
        # Exception 2: New vendor above ₹25,000
        (
            {
                "expenseId": "b-new-vendor",
                "vendorName": "New Trade Corp",
                "invoiceDate": today_str,
                "currency": "INR",
                "gstin": gstin,
                "subtotal": "25000.00",
                "tax": "4500.00",
                "igst": "4500.00",
                "total": "29500.00",
                "overallConfidence": "96",
                "issues": [],
            },
            {"confirmedCount": 0, "usualAmount": None},
            False,
        ),
        # Exception 3: > ₹50,000 without valid GSTIN
        (
            {
                "expenseId": "b-no-gstin",
                "vendorName": "Patel Distributors",
                "invoiceDate": today_str,
                "currency": "INR",
                "gstin": None,
                "subtotal": "55000.00",
                "tax": "9900.00",
                "igst": "9900.00",
                "total": "64900.00",
                "overallConfidence": "96",
                "issues": [],
            },
            {"confirmedCount": 5, "usualAmount": "60000.00"},
            False,
        ),
    ]

    wrong = _eval_suite("PERSONAL", p_settings, personal_cases)
    wrong += _eval_suite("BUSINESS", b_settings, business_cases)

    # Also evaluate sample-data/demo-batch/manifest.json if present
    manifest = ROOT / "sample-data" / "demo-batch" / "manifest.json"
    if manifest.exists():
        import json as _json
        raw_bills = _json.loads(manifest.read_text(encoding="utf-8"))
        sample_cases = []
        for idx, b in enumerate(raw_bills, 1):
            exp = {
                "expenseId": f"sample-{idx}",
                "vendorName": b.get("vendorName"),
                "invoiceDate": today_str,
                "currency": "INR",
                "gstin": b.get("gstin"),
                "subtotal": b.get("taxableValue"),
                "tax": str(sum(float(b.get(k) or 0) for k in ("cgst", "sgst", "igst"))) if any(b.get(k) for k in ("cgst", "sgst", "igst")) else None,
                "total": b.get("total"),
                "overallConfidence": "95" if b.get("status") != "NEEDS_REVIEW" else "45",
                "issues": [],
            }
            expected_ok = b.get("status") != "NEEDS_REVIEW"
            sample_cases.append((exp, {"confirmedCount": 3, "usualAmount": b.get("total")}, expected_ok))
        wrong += _eval_suite("SAMPLE_DATA", p_settings, sample_cases)

    return 1 if wrong > 0 else 0


if __name__ == "__main__":
    raise SystemExit(run_eval())
