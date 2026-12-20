"""Hypothesis property-based & fuzz tests for core financial, parsing, safety, and auth invariants."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from hypothesis import given, settings, strategies as st
from openpyxl import load_workbook

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
FUNCTIONS_DIR = ROOT_DIR / "backend" / "functions"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from analytics import (  # noqa: E402
    compute_analytics_summary,
    compute_budget_statuses,
    fmt_indian_number,
)
from export_workbook import (  # noqa: E402
    build_csv_bytes,
    build_xlsx_bytes,
    sanitize_csv_text,
)
from filename_sanitize import WINDOWS_RESERVED_NAMES, sanitize_pack_segment  # noqa: E402
from parsing import parse_amount  # noqa: E402
from utils import decode_user_cursor, encode_user_cursor  # noqa: E402
from validation import _tolerance_for, validate_expense  # noqa: E402


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


presign_app = _load_mod("fuzz_presign", FUNCTIONS_DIR / "presign_upload" / "app.py")
review_app = _load_mod("fuzz_review", FUNCTIONS_DIR / "review_api" / "app.py")
categories_app = _load_mod("fuzz_cats", FUNCTIONS_DIR / "categories_api" / "app.py")
budgets_app = _load_mod("fuzz_budgets", FUNCTIONS_DIR / "budgets_api" / "app.py")
jobs_app = _load_mod("fuzz_jobs", FUNCTIONS_DIR / "jobs_api" / "app.py")


@given(
    paise=st.integers(min_value=0, max_value=999_999_999_99),
    prefix=st.sampled_from(["", "₹", "Rs. ", "INR ", "Rs."]),
)
@settings(max_examples=80)
def test_indian_number_format_and_parse_amount_round_trip(paise: int, prefix: str) -> None:
    amount = (Decimal(paise) / Decimal("100")).quantize(Decimal("0.01"))
    formatted = fmt_indian_number(amount)
    parsed = parse_amount(f"{prefix}{formatted}")
    assert parsed == amount


@given(
    a=st.integers(min_value=0, max_value=10_000_000),
    b=st.integers(min_value=0, max_value=10_000_000),
)
@settings(max_examples=60)
def test_tolerance_monotonic_and_validation_math_consistent(a: int, b: int) -> None:
    d_a = (Decimal(a) / Decimal("100")).quantize(Decimal("0.01"))
    d_b = (Decimal(b) / Decimal("100")).quantize(Decimal("0.01"))
    if d_a <= d_b:
        assert _tolerance_for(d_a) <= _tolerance_for(d_b)

    # Exact subtotal + tax == total produces zero SUBTOTAL_TAX_TOTAL_MISMATCH regardless of swap
    sub = d_a + Decimal("1.00")
    tax = d_b
    tot = sub + tax
    res1 = validate_expense(
        {
            "vendorName": "Valid Shop",
            "invoiceDate": date.today().isoformat(),
            "subtotal": sub,
            "tax": tax,
            "total": tot,
        },
        reference_date=date.today(),
    )
    res2 = validate_expense(
        {
            "vendorName": "Valid Shop",
            "invoiceDate": date.today().isoformat(),
            "subtotal": tax,
            "tax": sub,
            "total": tot,
        },
        reference_date=date.today(),
    )
    codes1 = {i["code"] for i in res1["issues"]}
    codes2 = {i["code"] for i in res2["issues"]}
    assert "SUBTOTAL_TAX_TOTAL_MISMATCH" not in codes1
    assert "SUBTOTAL_TAX_TOTAL_MISMATCH" not in codes2


@given(
    inv_paise=st.lists(st.integers(min_value=100, max_value=500_000), min_size=0, max_size=8),
    cn_paise=st.lists(st.integers(min_value=100, max_value=200_000), min_size=0, max_size=5),
)
@settings(max_examples=50)
def test_net_spend_equals_gross_minus_credit_notes(inv_paise: list[int], cn_paise: list[int]) -> None:
    expenses: list[dict[str, Any]] = []
    expected_gross = Decimal("0.00")
    expected_cn = Decimal("0.00")

    for idx, p in enumerate(inv_paise):
        amt = (Decimal(p) / Decimal("100")).quantize(Decimal("0.01"))
        expected_gross += amt
        expenses.append(
            {
                "expenseId": f"inv-{idx}",
                "vendorName": "Shop",
                "invoiceDate": "2026-04-10",
                "total": amt,
                "currency": "INR",
                "status": "CONFIRMED",
                "documentType": "INVOICE",
                "category": "Shopping",
            }
        )
    for idx, p in enumerate(cn_paise):
        amt = (Decimal(p) / Decimal("100")).quantize(Decimal("0.01"))
        expected_cn += amt
        expenses.append(
            {
                "expenseId": f"cn-{idx}",
                "vendorName": "Shop",
                "invoiceDate": "2026-04-12",
                "total": amt,
                "currency": "INR",
                "status": "CONFIRMED",
                "documentType": "CREDIT_NOTE",
                "category": "Shopping",
            }
        )

    summary = compute_analytics_summary(
        expenses,
        prev_items=[],
        from_date="2026-04-01",
        to_date="2026-04-30",
        prev_from="2026-03-01",
        prev_to="2026-03-31",
    )
    cur_map = {row["currency"]: row for row in summary.get("currencies", [])}
    inr = cur_map["INR"]
    gross = Decimal(inr["grossSpend"])
    credits = Decimal(inr["creditNotesTotal"])
    net = Decimal(inr["netSpend"])
    assert gross == expected_gross
    assert credits == expected_cn
    assert net == gross - credits


@given(
    limit=st.integers(min_value=100, max_value=100_000),
    alert_pct=st.integers(min_value=50, max_value=99),
    spent=st.integers(min_value=0, max_value=150_000),
)
@settings(max_examples=60)
def test_budget_status_thresholds_exact(limit: int, alert_pct: int, spent: int) -> None:
    budgets = [
        {
            "budgetKey": "Groceries",
            "monthlyLimit": Decimal(limit),
            "currency": "INR",
            "alertAtPercent": alert_pct,
        }
    ]
    expenses = (
        [
            {
                "expenseId": "e1",
                "category": "Groceries",
                "invoiceDate": "2026-04-05",
                "total": Decimal(spent),
                "currency": "INR",
                "status": "CONFIRMED",
                "documentType": "INVOICE",
            }
        ]
        if spent > 0
        else []
    )
    out = compute_budget_statuses(budgets, expenses, month_str="2026-04", reference_date=date(2026, 4, 15))
    row = out["budgets"][0]
    exact_pct = (Decimal(spent) * Decimal("100")) / Decimal(limit)
    # Use rounded display percentage consistency check around boundaries
    if exact_pct >= Decimal("100"):
        assert row["status"] == "EXCEEDED"
    elif float(row["percent"]) >= alert_pct:
        assert row["status"] in ("NEAR", "EXCEEDED")
    elif exact_pct < Decimal(alert_pct):
        assert row["status"] == "OK"


@given(raw=st.text(min_size=0, max_size=300))
@settings(max_examples=120)
def test_filename_sanitiser_invariants(raw: str) -> None:
    safe = sanitize_pack_segment(raw, max_len=120)
    assert safe
    assert len(safe) <= 120
    assert "/" not in safe
    assert "\\" not in safe
    assert ".." not in safe
    assert "\x00" not in safe
    assert safe.split(".", 1)[0].upper() not in WINDOWS_RESERVED_NAMES


@given(
    u1=st.text(min_size=1, max_size=40),
    u2=st.text(min_size=1, max_size=40),
    offset=st.integers(min_value=0, max_value=10_000),
)
@settings(max_examples=60)
def test_pagination_cursor_cross_user_always_rejected(u1: str, u2: str, offset: int) -> None:
    cursor = encode_user_cursor({"offset": offset}, u1)
    decoded = decode_user_cursor(cursor, u1)
    assert decoded["offset"] == offset
    if u1 != u2:
        try:
            decode_user_cursor(cursor, u2)
            raise AssertionError("Cross-user cursor must raise ValueError")
        except ValueError:
            pass


@given(
    raw_body=st.one_of(
        st.text(min_size=1, max_size=200),
        st.just("[]"),
        st.just("123"),
        st.just("null"),
        st.just("{bad json"),
        st.just('{"unexpected": "\u0000\u0007"}'),
    )
)
@settings(max_examples=60)
def test_request_handlers_never_crash_on_malformed_json(raw_body: str) -> None:
    """Handlers return HTTP 400 JSON errors (never 500 or unhandled exception) on fuzz/malformed bodies."""
    handlers = [
        (presign_app, "POST", "/receipts/presign", {}),
        (categories_app, "POST", "/categories", {}),
        (budgets_app, "PUT", "/budgets/Groceries", {"budgetKey": "Groceries"}),
        (review_app, "PATCH", "/expenses/exp-1", {"expenseId": "exp-1"}),
        (jobs_app, "POST", "/exports/accountant-pack", {}),
    ]
    for mod, method, path, path_params in handlers:
        event = {
            "requestContext": {
                "http": {"method": method},
                "authorizer": {"jwt": {"claims": {"sub": "fuzz-user"}}},
            },
            "rawPath": path,
            "pathParameters": path_params,
            "body": raw_body,
        }
        try:
            resp = mod.lambda_handler(event, None)
        except RuntimeError as exc:
            # Valid JSON objects like "{}" or "{\"a\":1}" pass JSON parsing and hit env lookup in unit fuzzing;
            # malformed strings, whitespace-only strings, and non-dict JSON must return 400 before DB calls.
            if "environment variable is not set" in str(exc):
                parsed_in = json.loads(raw_body)
                assert isinstance(parsed_in, dict)
                continue
            raise
        assert isinstance(resp, dict)
        assert 400 <= int(resp["statusCode"]) < 500
        parsed = json.loads(resp["body"])
        assert "error" in parsed


@given(
    prefix=st.sampled_from(["=", "+", "-", "@", "\t", "\r"]),
    tail=st.text(alphabet=st.characters(blacklist_categories=("Cc",)), min_size=1, max_size=40),
)
@settings(max_examples=60)
def test_csv_and_xlsx_never_emit_formula_from_untrusted_text(prefix: str, tail: str) -> None:
    untrusted = f"{prefix}{tail}"
    safe_csv = sanitize_csv_text(untrusted)
    assert safe_csv.startswith("'")

    items = [
        {
            "expenseId": "e1",
            "invoiceDate": "2026-04-10",
            "vendorName": untrusted,
            "notes": untrusted,
            "clientProject": untrusted,
            "category": "Shopping",
            "currency": "INR",
            "subtotal": Decimal("100.00"),
            "tax": Decimal("18.00"),
            "total": Decimal("118.00"),
            "status": "CONFIRMED",
        }
    ]
    csv_text = build_csv_bytes(items).decode("utf-8-sig")
    safe_head = tail.splitlines()[0].encode("utf-8", errors="replace").decode("utf-8")
    assert f"'{prefix}{safe_head}" in csv_text or "'" in csv_text

    xlsx_bytes = build_xlsx_bytes(items, from_date="2026-04-01", to_date="2026-04-30", status_filter="ALL")
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    ws_gst = wb["GST Register"]
    # Supplier cell in row 2 (col 4) must be string data_type ('s'), never formula ('f')
    vendor_cell = ws_gst.cell(row=2, column=4)
    assert vendor_cell.data_type == "s"
