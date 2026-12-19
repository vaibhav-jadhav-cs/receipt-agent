"""Tests for Feature 6: Price Memory normalisation, sync, insights, API merge, backfill, and IAM/ASL."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import boto3
import pytest
import yaml
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
PRICES_API_PATH = ROOT_DIR / "backend" / "functions" / "prices_api" / "app.py"
RECORD_PRICES_PATH = ROOT_DIR / "backend" / "functions" / "record_prices" / "app.py"
REVIEW_API_PATH = ROOT_DIR / "backend" / "functions" / "review_api" / "app.py"
BACKFILL_PRICES_PATH = ROOT_DIR / "scripts" / "backfill_prices.py"
ASL_PATH = ROOT_DIR / "backend" / "statemachine" / "process_receipt.asl.json"
TEMPLATE_PATH = ROOT_DIR / "template.yaml"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from db import batch_write_price_observations, put_expense_if_not_exists, query_price_observations_for_item  # noqa: E402
from insights_engine import detect_insights  # noqa: E402
from item_key import (  # noqa: E402
    compute_unit_price_per_base,
    match_existing_item_key,
    normalize_line_item,
    normalize_unmatched_items_with_llm,
    verify_line_item_pricing,
)
from price_sync import sync_prices_for_expense  # noqa: E402


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


prices_api_app = _load("prices_api_app_f6", PRICES_API_PATH)
record_prices_app = _load("record_prices_app_f6", RECORD_PRICES_PATH)
review_api_app = _load("review_api_app_f6", REVIEW_API_PATH)
backfill_mod = _load("backfill_prices_f6", BACKFILL_PRICES_PATH)

EXPENSES_TABLE = "test-f6-expenses"
PRICE_ITEMS_TABLE = "test-f6-price-items"
PRICE_OBS_TABLE = "test-f6-price-obs"
COUNTERS_TABLE = "test-f6-counters"
CATEGORIES_TABLE = "test-f6-categories"
CORRECTIONS_TABLE = "test-f6-corrections"
RECEIPTS_TABLE = "test-f6-receipts"
BUCKET = "test-f6-bucket"


def _api_event(
    method: str,
    path: str,
    user_id: str,
    *,
    path_params: dict[str, str] | None = None,
    query: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "requestContext": {
            "requestId": "req-f6",
            "http": {"method": method, "path": path},
            "authorizer": {"jwt": {"claims": {"sub": user_id}}},
        },
        "rawPath": path,
        "pathParameters": path_params or {},
        "queryStringParameters": query or {},
        "body": json.dumps(body) if body is not None else None,
    }


def _setup_aws(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("EXPENSES_TABLE", EXPENSES_TABLE)
    monkeypatch.setenv("PRICE_ITEMS_TABLE", PRICE_ITEMS_TABLE)
    monkeypatch.setenv("PRICE_OBSERVATIONS_TABLE", PRICE_OBS_TABLE)
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", COUNTERS_TABLE)
    monkeypatch.setenv("CATEGORIES_TABLE", CATEGORIES_TABLE)
    monkeypatch.setenv("CORRECTIONS_TABLE", CORRECTIONS_TABLE)
    monkeypatch.setenv("RECEIPTS_TABLE", RECEIPTS_TABLE)
    monkeypatch.setenv("RECEIPTS_BUCKET", BUCKET)
    monkeypatch.setenv("PRICE_LLM_ENABLED", "false")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=EXPENSES_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
            {"AttributeName": "invoiceDate", "AttributeType": "S"},
            {"AttributeName": "dupHash", "AttributeType": "S"},
            {"AttributeName": "vendorKey", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "expenseId", "KeyType": "RANGE"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByDupHash",
                "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "dupHash", "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            },
            {
                "IndexName": "ByVendorKey",
                "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "vendorKey", "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "ByDate",
                "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "invoiceDate", "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
    )
    ddb.create_table(
        TableName=PRICE_ITEMS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "itemKey", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "itemKey", "KeyType": "RANGE"},
        ],
    )
    ddb.create_table(
        TableName=PRICE_OBS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "obsKey", "AttributeType": "S"},
            {"AttributeName": "expenseId", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "obsKey", "KeyType": "RANGE"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByExpenseId",
                "KeySchema": [
                    {"AttributeName": "userId", "KeyType": "HASH"},
                    {"AttributeName": "expenseId", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ],
    )
    ddb.create_table(
        TableName=COUNTERS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "counterKey", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "counterKey", "KeyType": "RANGE"},
        ],
    )
    ddb.create_table(
        TableName=CATEGORIES_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "categoryName", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "categoryName", "KeyType": "RANGE"},
        ],
    )
    ddb.create_table(
        TableName=CORRECTIONS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "vendorKey", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "vendorKey", "KeyType": "RANGE"},
        ],
    )
    ddb.create_table(
        TableName=RECEIPTS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "userId", "AttributeType": "S"},
            {"AttributeName": "receiptId", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "userId", "KeyType": "HASH"},
            {"AttributeName": "receiptId", "KeyType": "RANGE"},
        ],
    )
    return ddb


# ---------------------------------------------------------------------------
# 1. >= 60 realistic Indian grocery & household items normalisation table
# ---------------------------------------------------------------------------
_INDIAN_GROCERY_CASES: list[tuple[str, Decimal, str, Decimal | None, str | None, Decimal]] = [
    ("Amul Taaza Milk 500ml", Decimal("28.00"), "amul-taaza-milk", Decimal("500"), "ml", Decimal("5.60")),
    ("Amul Gold Milk 500 ml", Decimal("34.00"), "amul-gold-milk", Decimal("500"), "ml", Decimal("6.80")),
    ("Amul Taaza Milk 1L", Decimal("54.00"), "amul-taaza-milk", Decimal("1000"), "ml", Decimal("5.40")),
    ("Mother Dairy Full Cream Milk 1 Litre", Decimal("66.00"), "mother-dairy-full-cream-milk", Decimal("1000"), "ml", Decimal("6.60")),
    ("Tata Salt 1kg", Decimal("28.00"), "tata-salt", Decimal("1000"), "g", Decimal("2.80")),
    ("Tata Salt Lite 1kg", Decimal("45.00"), "tata-salt-lite", Decimal("1000"), "g", Decimal("4.50")),
    ("Tata Iodised Salt 2kg", Decimal("56.00"), "tata-iodised-salt", Decimal("2000"), "g", Decimal("2.80")),
    ("Aashirvaad Whole Wheat Atta 5kg", Decimal("265.00"), "aashirvaad-whole-wheat-atta", Decimal("5000"), "g", Decimal("5.30")),
    ("Aashirvaad Select Atta 5 kg", Decimal("310.00"), "aashirvaad-select-atta", Decimal("5000"), "g", Decimal("6.20")),
    ("Fortune Sunlite Refined Oil 1L", Decimal("150.00"), "fortune-sunlite-refined-oil", Decimal("1000"), "ml", Decimal("15.00")),
    ("Fortune Kachi Ghani Mustard Oil 1 ltr", Decimal("165.00"), "fortune-kachi-ghani-mustard-oil", Decimal("1000"), "ml", Decimal("16.50")),
    ("Dhara Groundnut Oil 500ml", Decimal("95.00"), "dhara-groundnut-oil", Decimal("500"), "ml", Decimal("19.00")),
    ("Saffola Gold Oil 2L", Decimal("390.00"), "saffola-gold-oil", Decimal("2000"), "ml", Decimal("19.50")),
    ("India Gate Basmati Rice 5kg", Decimal("550.00"), "india-gate-basmati-rice", Decimal("5000"), "g", Decimal("11.00")),
    ("Daawat Rozana Basmati Rice 1kg", Decimal("98.00"), "daawat-rozana-basmati-rice", Decimal("1000"), "g", Decimal("9.80")),
    ("Amul Butter 100g", Decimal("58.00"), "amul-butter", Decimal("100"), "g", Decimal("58.00")),
    ("Amul Butter Unsalted 100 g", Decimal("62.00"), "amul-butter-unsalted", Decimal("100"), "g", Decimal("62.00")),
    ("Amul Malai Paneer 200gm", Decimal("92.00"), "amul-malai-paneer", Decimal("200"), "g", Decimal("46.00")),
    ("Amul Cow Ghee 500ml", Decimal("330.00"), "amul-cow-ghee", Decimal("500"), "ml", Decimal("66.00")),
    ("Patanjali Cow Ghee 1L", Decimal("640.00"), "patanjali-cow-ghee", Decimal("1000"), "ml", Decimal("64.00")),
    ("Maggi Masala Noodles Pack of 6", Decimal("84.00"), "maggi-masala-noodles", Decimal("6"), "pcs", Decimal("14.00")),
    ("Maggi 2-Minute Noodles 280g", Decimal("56.00"), "maggi-2-minute-noodles", Decimal("280"), "g", Decimal("20.00")),
    ("Fresh Maggi Pack of 4 MRP Offer!", Decimal("56.00"), "maggi", Decimal("4"), "pcs", Decimal("14.00")),
    ("Parle-G Gold Biscuits 1kg", Decimal("100.00"), "parle-g-gold-biscuits", Decimal("1000"), "g", Decimal("10.00")),
    ("Britannia Good Day Butter 200g", Decimal("40.00"), "britannia-good-day-butter", Decimal("200"), "g", Decimal("20.00")),
    ("Brooke Bond Red Label Tea 500g", Decimal("280.00"), "brooke-bond-red-label-tea", Decimal("500"), "g", Decimal("56.00")),
    ("Tata Tea Gold 250g", Decimal("160.00"), "tata-tea-gold", Decimal("250"), "g", Decimal("64.00")),
    ("Nescafe Classic Coffee 50g", Decimal("185.00"), "nescafe-classic-coffee", Decimal("50"), "g", Decimal("370.00")),
    ("Bru Instant Coffee 100g", Decimal("210.00"), "bru-instant-coffee", Decimal("100"), "g", Decimal("210.00")),
    ("Tata Sampann Toor Dal 1kg", Decimal("185.00"), "tata-sampann-toor-dal", Decimal("1000"), "g", Decimal("18.50")),
    ("Tata Sampann Moong Dal 500g", Decimal("85.00"), "tata-sampann-moong-dal", Decimal("500"), "g", Decimal("17.00")),
    ("Rajdhani Besan 500g", Decimal("65.00"), "rajdhani-besan", Decimal("500"), "g", Decimal("13.00")),
    ("Madhur Pure Sugar 1kg", Decimal("55.00"), "madhur-pure-sugar", Decimal("1000"), "g", Decimal("5.50")),
    ("Surf Excel Matic Top Load 2kg", Decimal("440.00"), "surf-excel-matic-top-load", Decimal("2000"), "g", Decimal("22.00")),
    ("Surf Excel Easy Wash 1kg", Decimal("138.00"), "surf-excel-easy-wash", Decimal("1000"), "g", Decimal("13.80")),
    ("Ariel Matic Front Load Liquid 1L", Decimal("245.00"), "ariel-matic-front-load-liquid", Decimal("1000"), "ml", Decimal("24.50")),
    ("Vim Dishwash Gel Lemon 750ml", Decimal("155.00"), "vim-dishwash-gel-lemon", Decimal("750"), "ml", Decimal("20.67")),
    ("Dettol Antiseptic Liquid 500ml", Decimal("195.00"), "dettol-antiseptic-liquid", Decimal("500"), "ml", Decimal("39.00")),
    ("Dettol Original Soap 4 x 125g", Decimal("160.00"), "dettol-original-soap", Decimal("500"), "g", Decimal("32.00")),
    ("Dove Cream Beauty Bar 3 x 100g", Decimal("180.00"), "dove-cream-beauty-bar", Decimal("300"), "g", Decimal("60.00")),
    ("Lifebuoy Total Soap 125g", Decimal("36.00"), "lifebuoy-total-soap", Decimal("125"), "g", Decimal("28.80")),
    ("Colgate Strong Teeth 200g", Decimal("120.00"), "colgate-strong-teeth", Decimal("200"), "g", Decimal("60.00")),
    ("Head & Shoulders Shampoo 340ml", Decimal("340.00"), "head-shoulders-shampoo", Decimal("340"), "ml", Decimal("100.00")),
    ("Clinic Plus Strong Long Shampoo 650ml", Decimal("325.00"), "clinic-plus-strong-long-shampoo", Decimal("650"), "ml", Decimal("50.00")),
    ("Harpic Power Plus 1L", Decimal("210.00"), "harpic-power-plus", Decimal("1000"), "ml", Decimal("21.00")),
    ("Lizol Citrus Surface Cleaner 975ml", Decimal("195.00"), "lizol-citrus-surface-cleaner", Decimal("975"), "ml", Decimal("20.00")),
    ("Bisleri Mineral Water 20L", Decimal("90.00"), "bisleri-mineral-water", Decimal("20000"), "ml", Decimal("0.45")),
    ("Bisleri Pack of 12 Bottles", Decimal("240.00"), "bisleri-bottles", Decimal("12"), "pcs", Decimal("20.00")),
    ("Kissan Fresh Tomato Ketchup 950g", Decimal("135.00"), "kissan-tomato-ketchup", Decimal("950"), "g", Decimal("14.21")),
    ("MDH Garam Masala 100g", Decimal("88.00"), "mdh-garam-masala", Decimal("100"), "g", Decimal("88.00")),
    ("Everest Haldi Powder 200g", Decimal("76.00"), "everest-haldi-powder", Decimal("200"), "g", Decimal("38.00")),
    ("MTR Sambar Powder 200g", Decimal("115.00"), "mtr-sambar-powder", Decimal("200"), "g", Decimal("57.50")),
    ("Farm Fresh White Eggs 12 pcs", Decimal("84.00"), "farm-white-eggs", Decimal("12"), "pcs", Decimal("7.00")),
    ("Britannia Brown Bread 400g", Decimal("50.00"), "britannia-brown-bread", Decimal("400"), "g", Decimal("12.50")),
    ("Harvest Gold White Bread 400g", Decimal("45.00"), "harvest-gold-white-bread", Decimal("400"), "g", Decimal("11.25")),
    ("Dabur Honey 500g", Decimal("230.00"), "dabur-honey", Decimal("500"), "g", Decimal("46.00")),
    ("Quaker Oats 1.5 kg", Decimal("270.00"), "quaker-oats", Decimal("1500"), "g", Decimal("18.00")),
    ("Kelloggs Corn Flakes 875g", Decimal("350.00"), "kelloggs-corn-flakes", Decimal("875"), "g", Decimal("40.00")),
    # Devanagari & Hinglish cases
    ("अमूल ताज़ा दूध 500 मिली", Decimal("28.00"), "amul-taaza-doodh", Decimal("500"), "ml", Decimal("5.60")),
    ("अमूल गोल्ड दूध 1 लीटर", Decimal("66.00"), "amul-gold-doodh", Decimal("1000"), "ml", Decimal("6.60")),
    ("टाटा नमक 1 किलो", Decimal("28.00"), "tata-namak", Decimal("1000"), "g", Decimal("2.80")),
    ("आशीर्वाद आटा 5 किग्रा", Decimal("265.00"), "aashirvaad-atta", Decimal("5000"), "g", Decimal("5.30")),
    ("Amul Doodh Taaza 500ml", Decimal("28.00"), "amul-doodh-taaza", Decimal("500"), "ml", Decimal("5.60")),
]


@pytest.mark.parametrize("raw_name,price,expected_key,expected_size,expected_unit,expected_per_base", _INDIAN_GROCERY_CASES)
def test_indian_grocery_normalisation_table(
    raw_name: str,
    price: Decimal,
    expected_key: str,
    expected_size: Decimal | None,
    expected_unit: str | None,
    expected_per_base: Decimal,
) -> None:
    norm = normalize_line_item(raw_name)
    assert norm["itemKey"] == expected_key
    assert norm["sizeUnit"] == expected_unit
    assert norm["sizeValue"] == expected_size
    upb = compute_unit_price_per_base(price, norm["sizeValue"], norm["sizeUnit"])
    assert upb == expected_per_base


def test_negative_merge_guards_prevent_false_merges() -> None:
    existing = [
        {"itemKey": "amul-taaza-milk", "displayName": "Amul Taaza Milk", "sizeValue": Decimal("500"), "sizeUnit": "ml"},
        {"itemKey": "tata-salt", "displayName": "Tata Salt", "sizeValue": Decimal("1000"), "sizeUnit": "g"},
        {"itemKey": "dettol-soap", "displayName": "Dettol Soap", "sizeValue": Decimal("125"), "sizeUnit": "g"},
    ]

    # Variant differences must NOT merge
    gold = normalize_line_item("Amul Gold Milk 500ml")
    assert match_existing_item_key(gold, existing) == "amul-gold-milk"

    salt_lite = normalize_line_item("Tata Salt Lite 1kg")
    assert match_existing_item_key(salt_lite, existing) == "tata-salt-lite"

    # Different base units (ml vs g) must NEVER merge even with identical brand/title tokens
    dettol_liquid = normalize_line_item("Dettol Soap 500ml")
    assert match_existing_item_key(dettol_liquid, existing) == "dettol-soap-ml"

    # 500ml vs 1L of SAME product & SAME base unit maps via per-base unit (ml), comparable cleanly
    taaza_1l = normalize_line_item("Amul Taaza Milk 1L")
    assert match_existing_item_key(taaza_1l, existing) == "amul-taaza-milk"


def test_line_math_consistency_check() -> None:
    assert verify_line_item_pricing({"description": "Oil", "quantity": "2", "unitPrice": "150.00", "price": "300.00"}) == (
        Decimal("2"), Decimal("150.00"), Decimal("300.00")
    )
    # Inconsistent OCR qty * unitPrice != price -> skipped (None)
    assert verify_line_item_pricing({"description": "Oil", "quantity": "2", "unitPrice": "150.00", "price": "999.00"}) is None
    # Derive unit price when only quantity & total price exist
    assert verify_line_item_pricing({"description": "Eggs", "quantity": "2", "unitPrice": None, "price": "168.00"}) == (
        Decimal("2"), Decimal("84.00"), Decimal("168.00")
    )


@mock_aws
def test_sync_idempotency_transitions_patch_and_batch_write_efficiency(monkeypatch: pytest.MonkeyPatch) -> None:
    ddb = _setup_aws(monkeypatch)
    exp_tbl = ddb.Table(EXPENSES_TABLE)

    valid_exp = {
        "userId": "u1",
        "expenseId": "e1",
        "receiptId": "e1",
        "vendorName": "FreshMart",
        "vendorKey": "freshmart",
        "invoiceDate": "2026-11-10",
        "currency": "INR",
        "total": Decimal("180.00"),
        "documentType": "INVOICE",
        "status": "CONFIRMED",
        "version": 1,
        "issues": [],
        "lineItems": [
            {"description": "Amul Taaza Milk 500ml", "quantity": Decimal("2"), "unitPrice": Decimal("30.00"), "price": Decimal("60.00")},
            {"description": "Corrupt OCR line", "quantity": Decimal("3"), "unitPrice": Decimal("10.00"), "price": Decimal("120.00")},
        ],
    }
    put_expense_if_not_exists(EXPENSES_TABLE, valid_exp)

    # First sync via RecordPrices Lambda using BatchWriteItem (not per-item PutItem)
    with patch("price_sync.batch_write_price_observations", wraps=batch_write_price_observations) as spy_bw:
        r1 = record_prices_app.lambda_handler({"userId": "u1", "receiptId": "e1", "saveResult": {"expenseId": "e1"}}, None)
        assert r1["recorded"] == 1
        assert r1["skippedMath"] == 1
        assert spy_bw.call_count >= 1

    # Idempotent re-run produces zero duplicate observations
    r2 = sync_prices_for_expense("u1", "e1")
    assert r2["recorded"] == 1
    assert len(query_price_observations_for_item(PRICE_OBS_TABLE, "u1", "amul-taaza-milk")) == 1

    # Transitioning via PATCH to CREDIT_NOTE deletes observations cleanly
    patch_res = review_api_app.lambda_handler(
        _api_event("PATCH", "/expenses/e1", "u1", path_params={"expenseId": "e1"}, body={"version": 1, "documentType": "CREDIT_NOTE"}),
        None,
    )
    assert patch_res["statusCode"] == 200
    assert query_price_observations_for_item(PRICE_OBS_TABLE, "u1", "amul-taaza-milk") == []

    # Credit notes and LINE_ITEMS_SUM_MISMATCH expenses are excluded
    exp_tbl.put_item(
        Item={
            "userId": "u1",
            "expenseId": "e-mismatch",
            "vendorName": "FreshMart",
            "vendorKey": "freshmart",
            "invoiceDate": "2026-11-12",
            "total": Decimal("100.00"),
            "documentType": "INVOICE",
            "status": "VALIDATED",
            "issues": [{"code": "LINE_ITEMS_SUM_MISMATCH", "severity": "WARNING", "field": "lineItems", "message": "mismatch"}],
            "lineItems": [{"description": "Amul Taaza Milk 500ml", "quantity": Decimal("1"), "unitPrice": Decimal("30.00"), "price": Decimal("30.00")}],
        }
    )
    res_mm = sync_prices_for_expense("u1", "e-mismatch")
    assert res_mm["eligible"] is False and res_mm["recorded"] == 0


def test_price_increase_and_cheaper_elsewhere_boundaries_and_ignored() -> None:
    ref = date(2026, 11, 25)
    # 1. 4.99% increase -> NO insight (threshold 5%)
    # 2. +5.00% AND >= INR 1.00 AND >= 7 days -> PRICE_INCREASE fires
    # 3. INR 0.99 absolute increase (even >= 5%) -> NO insight
    # 4. Ignored item suppressed
    # 5. Cheaper vendor within 60 days >=10% lower same units -> CHEAPER_ELSEWHERE
    items = [
        {"itemKey": "item-pass", "displayName": "Atta 5kg", "sizeUnit": "g", "ignored": False},
        {"itemKey": "item-pct-low", "displayName": "Tea Powder", "sizeUnit": "g", "ignored": False},
        {"itemKey": "item-abs-low", "displayName": "Matchbox", "sizeUnit": "pcs", "ignored": False},
        {"itemKey": "item-ignored", "displayName": "Coffee", "sizeUnit": "g", "ignored": True},
    ]
    obs = [
        # item-pass: 100.00 -> 105.00 (+5.00%, +5.00 INR, 10 days later)
        {"obsKey": "item-pass#2026-11-01#e1#0", "itemKey": "item-pass", "vendorKey": "freshmart", "date": "2026-11-01", "unitPricePerBase": Decimal("100.00"), "linePrice": Decimal("100.00"), "currency": "INR", "sizeUnit": "g", "baseUnitLabel": "per 100g", "expenseId": "e1"},
        {"obsKey": "item-pass#2026-11-11#e2#0", "itemKey": "item-pass", "vendorKey": "freshmart", "date": "2026-11-11", "unitPricePerBase": Decimal("105.00"), "linePrice": Decimal("105.00"), "currency": "INR", "sizeUnit": "g", "baseUnitLabel": "per 100g", "expenseId": "e2"},
        # Other vendor 20% cheaper within 60 days
        {"obsKey": "item-pass#2026-11-15#e3#0", "itemKey": "item-pass", "vendorKey": "dmart", "date": "2026-11-15", "unitPricePerBase": Decimal("84.00"), "linePrice": Decimal("84.00"), "currency": "INR", "sizeUnit": "g", "baseUnitLabel": "per 100g", "expenseId": "e3"},
        # item-pct-low: 100.00 -> 104.99 (4.99%)
        {"obsKey": "item-pct-low#2026-11-01#e4#0", "itemKey": "item-pct-low", "vendorKey": "freshmart", "date": "2026-11-01", "unitPricePerBase": Decimal("100.00"), "linePrice": Decimal("100.00"), "currency": "INR", "sizeUnit": "g", "baseUnitLabel": "per 100g", "expenseId": "e4"},
        {"obsKey": "item-pct-low#2026-11-15#e5#0", "itemKey": "item-pct-low", "vendorKey": "freshmart", "date": "2026-11-15", "unitPricePerBase": Decimal("104.99"), "linePrice": Decimal("104.99"), "currency": "INR", "sizeUnit": "g", "baseUnitLabel": "per 100g", "expenseId": "e5"},
        # item-abs-low: 10.00 -> 10.99 (+9.9%, +0.99 INR < 1.00 min)
        {"obsKey": "item-abs-low#2026-11-01#e6#0", "itemKey": "item-abs-low", "vendorKey": "freshmart", "date": "2026-11-01", "unitPricePerBase": Decimal("10.00"), "linePrice": Decimal("10.00"), "currency": "INR", "sizeUnit": "pcs", "baseUnitLabel": "per pc", "expenseId": "e6"},
        {"obsKey": "item-abs-low#2026-11-15#e7#0", "itemKey": "item-abs-low", "vendorKey": "freshmart", "date": "2026-11-15", "unitPricePerBase": Decimal("10.99"), "linePrice": Decimal("10.99"), "currency": "INR", "sizeUnit": "pcs", "baseUnitLabel": "per pc", "expenseId": "e7"},
        # item-ignored: huge spike, must be suppressed
        {"obsKey": "item-ignored#2026-11-01#e8#0", "itemKey": "item-ignored", "vendorKey": "freshmart", "date": "2026-11-01", "unitPricePerBase": Decimal("100.00"), "linePrice": Decimal("100.00"), "currency": "INR", "sizeUnit": "g", "baseUnitLabel": "per 100g", "expenseId": "e8"},
        {"obsKey": "item-ignored#2026-11-15#e9#0", "itemKey": "item-ignored", "vendorKey": "freshmart", "date": "2026-11-15", "unitPricePerBase": Decimal("200.00"), "linePrice": Decimal("200.00"), "currency": "INR", "sizeUnit": "g", "baseUnitLabel": "per 100g", "expenseId": "e9"},
    ]
    ins = detect_insights([], price_items=items, price_observations=obs, reference_date=ref)
    types_by_key = {(x["type"], x["data"]["itemKey"]): x for x in ins}
    assert ("PRICE_INCREASE", "item-pass") in types_by_key
    assert "may be a price change, a different pack, or the end of a promotion" in types_by_key[("PRICE_INCREASE", "item-pass")]["data"]["message"]
    assert ("PRICE_INCREASE", "item-pct-low") not in types_by_key
    assert ("PRICE_INCREASE", "item-abs-low") not in types_by_key
    assert ("PRICE_INCREASE", "item-ignored") not in types_by_key

    # Now make freshmart the LATEST observation for item-pass to trigger CHEAPER_ELSEWHERE against dmart (84.00 vs 105.00)
    obs2 = [o for o in obs if o["obsKey"] != "item-pass#2026-11-15#e3#0"] + [
        {"obsKey": "item-pass#2026-11-10#e3#0", "itemKey": "item-pass", "vendorKey": "dmart", "date": "2026-11-10", "unitPricePerBase": Decimal("84.00"), "linePrice": Decimal("84.00"), "currency": "INR", "sizeUnit": "g", "baseUnitLabel": "per 100g", "expenseId": "e3"},
    ]
    ins2 = detect_insights([], price_items=items, price_observations=obs2, reference_date=ref)
    cheaper = [x for x in ins2 if x["type"] == "CHEAPER_ELSEWHERE" and x["data"]["itemKey"] == "item-pass"]
    assert len(cheaper) == 1
    assert cheaper[0]["severity"] == "INFO"
    assert cheaper[0]["data"]["cheaperVendorKey"] == "dmart"

    # Less than 7 days apart does NOT fire PRICE_INCREASE
    obs_6d = [
        {"obsKey": "item-pass#2026-11-10#e1#0", "itemKey": "item-pass", "vendorKey": "freshmart", "date": "2026-11-10", "unitPricePerBase": Decimal("100.00"), "linePrice": Decimal("100.00"), "currency": "INR", "sizeUnit": "g", "baseUnitLabel": "per 100g", "expenseId": "e1"},
        {"obsKey": "item-pass#2026-11-16#e2#0", "itemKey": "item-pass", "vendorKey": "freshmart", "date": "2026-11-16", "unitPricePerBase": Decimal("120.00"), "linePrice": Decimal("120.00"), "currency": "INR", "sizeUnit": "g", "baseUnitLabel": "per 100g", "expenseId": "e2"},
    ]
    ins_6d = detect_insights([], price_items=items, price_observations=obs_6d, reference_date=ref)
    assert [x for x in ins_6d if x["type"] == "PRICE_INCREASE"] == []


@mock_aws
def test_prices_api_isolation_merge_retry_and_backfill(monkeypatch: pytest.MonkeyPatch) -> None:
    ddb = _setup_aws(monkeypatch)
    exp_tbl = ddb.Table(EXPENSES_TABLE)

    exp_tbl.put_item(
        Item={
            "userId": "u1",
            "expenseId": "e1",
            "vendorName": "FreshMart",
            "vendorKey": "freshmart",
            "invoiceDate": "2026-11-01",
            "total": Decimal("100.00"),
            "documentType": "INVOICE",
            "status": "CONFIRMED",
            "issues": [],
            "lineItems": [
                {"description": "Amul Taaza Milk 500ml", "quantity": Decimal("1"), "unitPrice": Decimal("28.00"), "price": Decimal("28.00")},
                {"description": "Amul Taaza Pouch Milk 500ml", "quantity": Decimal("1"), "unitPrice": Decimal("28.00"), "price": Decimal("28.00")},
            ],
        }
    )

    # Backfill dry run writes nothing
    dry = backfill_mod.run_backfill(
        expenses_table_name=EXPENSES_TABLE,
        price_items_table_name=PRICE_ITEMS_TABLE,
        price_obs_table_name=PRICE_OBS_TABLE,
        user_id="u1",
        apply=False,
    )
    assert dry["eligibleExpenses"] == 1 and dry["recorded"] == 0
    assert ddb.Table(PRICE_ITEMS_TABLE).scan()["Count"] == 0

    # Backfill --apply populates both items cleanly
    applied = backfill_mod.run_backfill(
        expenses_table_name=EXPENSES_TABLE,
        price_items_table_name=PRICE_ITEMS_TABLE,
        price_obs_table_name=PRICE_OBS_TABLE,
        user_id="u1",
        apply=True,
    )
    assert applied["recorded"] == 2

    # User u2 is isolated (404 on detail, empty list)
    assert prices_api_app.lambda_handler(_api_event("GET", "/prices/items/amul-taaza-milk", "u2", path_params={"itemKey": "amul-taaza-milk"}), None)["statusCode"] == 404
    assert json.loads(prices_api_app.lambda_handler(_api_event("GET", "/prices/items", "u2"), None)["body"])["items"] == []

    # Merge dryRun
    m_dry = prices_api_app.lambda_handler(
        _api_event("POST", "/prices/items/merge", "u1", body={"sourceKeys": ["amul-taaza-pouch-milk"], "targetKey": "amul-taaza-milk", "dryRun": True}),
        None,
    )
    assert m_dry["statusCode"] == 200
    assert json.loads(m_dry["body"])["observationsToMove"] == 1

    # BatchWriteItem retry of UnprocessedItems during merge apply
    orig_bw = ddb.batch_write_item
    attempts = {"n": 0}

    class _FakeRes:
        def Table(self, name: str) -> Any:
            return ddb.Table(name)

        def batch_write_item(self, RequestItems: Any) -> dict[str, Any]:
            attempts["n"] += 1
            if attempts["n"] == 1:
                first_tbl = next(iter(RequestItems))
                return {"UnprocessedItems": {first_tbl: list(RequestItems[first_tbl])}}
            return orig_bw(RequestItems=RequestItems)

    with patch("db.get_dynamodb_resource", return_value=_FakeRes()):
        m_apply = prices_api_app.lambda_handler(
            _api_event("POST", "/prices/items/merge", "u1", body={"sourceKeys": ["amul-taaza-pouch-milk"], "targetKey": "amul-taaza-milk", "dryRun": False}),
            None,
        )
    assert m_apply["statusCode"] == 200
    assert attempts["n"] >= 2
    assert json.loads(m_apply["body"])["item"]["observationCount"] == 2
    assert ddb.Table(PRICE_ITEMS_TABLE).get_item(Key={"userId": "u1", "itemKey": "amul-taaza-pouch-milk"}).get("Item") is None


def test_optional_llm_price_normalisation_disabled_by_default_and_fallback() -> None:
    unmatched = [{"rawDescription": "Org Tata Chana 1kg"}]
    # Off by default -> zero LLM calls
    with patch("item_key.invoke_structured_text_tool") as spy:
        assert normalize_unmatched_items_with_llm(unmatched, llm_enabled=False) == {}
        spy.assert_not_called()

    # Enabled + valid structured output -> returns validated override
    with patch(
        "item_key.invoke_structured_text_tool",
        return_value=("gemini", "gemini-3.5-flash-lite", {"toolInput": {"items": [{"index": 0, "canonicalName": "Tata Chana Dal", "sizeValue": 1000, "sizeUnit": "g"}]}}),
    ):
        res = normalize_unmatched_items_with_llm(unmatched, llm_enabled=True)
        assert res[0]["itemKey"] == "tata-chana-dal"
        assert res[0]["sizeUnit"] == "g"

    # Provider error -> falls back cleanly to empty overrides
    with patch("item_key.invoke_structured_text_tool", side_effect=RuntimeError("throttled")):
        assert normalize_unmatched_items_with_llm(unmatched, llm_enabled=True) == {}


def test_asl_record_prices_catch_and_iam_scoping() -> None:
    asl = json.loads(ASL_PATH.read_text(encoding="utf-8"))
    states = asl["States"]
    assert states["CreateWarrantyItems"]["Next"] == "RecordPrices"
    assert states["CreateWarrantyFallbackError"]["Next"] == "RecordPrices"
    assert states["RecordPrices"]["Catch"][0]["Next"] == "RecordPricesFallbackError"
    assert states["RecordPrices"]["Next"] == "MarkProcessed"
    assert states["RecordPricesFallbackError"]["Next"] == "MarkProcessed"

    class _CfnLoader(yaml.SafeLoader):
        pass

    for tag in ("!Ref", "!GetAtt", "!Sub"):
        _CfnLoader.add_constructor(tag, lambda loader, node: loader.construct_scalar(node))
    for tag in ("!If", "!Not", "!Equals"):
        _CfnLoader.add_constructor(
            tag,
            lambda loader, node: loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else loader.construct_scalar(node),
        )

    tpl = yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnLoader)
    assert tpl["Parameters"]["PriceLlmEnabled"]["Default"] == "false"
    prices_fn = tpl["Resources"]["PricesApiFunction"]["Properties"]
    for stmt in prices_fn["Policies"][0]["Statement"]:
        res = stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]]
        assert "*" not in res
