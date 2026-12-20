"""Seed synthetic Indian expense demo data with planted Step 5 patterns (requires --confirm)."""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3

ROOT_DIR = Path(__file__).resolve().parents[1]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from analytics import fmt_money, ist_today  # noqa: E402
from db import sanitize_for_dynamodb  # noqa: E402
from vendor_key import normalize_vendor_key  # noqa: E402


def _resolve_expenses_table(session: boto3.Session, stack_name: str, explicit_table: str | None) -> str:
    if explicit_table:
        return explicit_table
    cfn = session.client("cloudformation")
    resp = cfn.describe_stacks(StackName=stack_name)
    stacks = resp.get("Stacks") or []
    if not stacks:
        raise RuntimeError(f"Stack '{stack_name}' not found.")
    for out in stacks[0].get("Outputs", []):
        if out.get("OutputKey") == "ExpensesTableName" and out.get("OutputValue"):
            return str(out["OutputValue"])
    resources = cfn.describe_stack_resources(StackName=stack_name, LogicalResourceId="ExpensesTable")
    for res in resources.get("StackResources", []):
        if res.get("PhysicalResourceId"):
            return str(res["PhysicalResourceId"])
    raise RuntimeError("Could not resolve ExpensesTable name; pass --table-name explicitly.")


def _shift_month(ref: date, months_back: int, day: int) -> date:
    total = (ref.year * 12 + (ref.month - 1)) - months_back
    yr, m_zero = divmod(total, 12)
    m = m_zero + 1
    safe_day = min(day, 28)
    candidate = date(yr, m, safe_day)
    return min(candidate, ref)


def build_synthetic_demo_expenses(user_id: str, months: int = 6, ref_date: date | None = None) -> list[dict[str, Any]]:
    """Build deterministic realistic Indian synthetic expenses marked isDemo=True."""
    today = ref_date or ist_today()
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    items: list[dict[str, Any]] = []

    def _add(
        *,
        slug: str,
        vendor: str,
        inv_date: date,
        category: str | None,
        total: Decimal,
        tax_rate: Decimal = Decimal("0.18"),
        gstin: str | None = None,
        status: str = "CONFIRMED",
        currency: str = "INR",
    ) -> None:
        exp_id = f"demo-{slug}-{uuid.uuid5(uuid.NAMESPACE_DNS, f'{user_id}:{slug}').hex[:8]}"
        subtotal = (total / (Decimal("1") + tax_rate)).quantize(Decimal("0.01"))
        tax = (total - subtotal).quantize(Decimal("0.01"))
        items.append(
            sanitize_for_dynamodb(
                {
                    "userId": user_id,
                    "expenseId": exp_id,
                    "receiptId": exp_id,
                    "status": status,
                    "needsReview": status == "NEEDS_REVIEW",
                    "vendorName": vendor,
                    "vendorKey": normalize_vendor_key(vendor),
                    "invoiceDate": inv_date.isoformat(),
                    "invoiceNumber": f"DEMO-{len(items) + 101}",
                    "currency": currency,
                    "subtotal": subtotal,
                    "tax": tax,
                    "total": total.quantize(Decimal("0.01")),
                    "gstin": gstin,
                    "category": category,
                    "categorySource": "USER" if category else None,
                    "categoryConfidence": Decimal("1.0") if category else Decimal("0"),
                    "categoryRationale": "Synthetic demo seed data",
                    "lineItems": [
                        {
                            "description": f"{vendor} synthetic item",
                            "quantity": Decimal("1"),
                            "unitPrice": subtotal,
                            "price": subtotal,
                        }
                    ],
                    "issues": (
                        [
                            {
                                "code": "LOW_CONFIDENCE_FIELD",
                                "severity": "WARNING",
                                "field": "total",
                                "message": "Demo receipt flagged for review.",
                            }
                        ]
                        if status == "NEEDS_REVIEW"
                        else []
                    ),
                    "overallConfidence": Decimal("96") if status != "NEEDS_REVIEW" else Decimal("68"),
                    "source": "demo_seed",
                    "version": 1,
                    "editHistory": [],
                    "isDemo": True,
                    "createdAt": now_iso,
                }
            )
        )

    # 1. Monthly Subscriptions (~30 day cadence across `months` months -> SUBSCRIPTION)
    for m in range(months - 1, -1, -1):
        # Strictly 30-day spacing backwards from today - 3 days so intervals stay in 25..35d window
        sub_date_1 = today - timedelta(days=3 + m * 30)
        _add(
            slug=f"sub-netflix-{m}",
            vendor="Netflix India Services Pvt Ltd",
            inv_date=sub_date_1,
            category="Entertainment",
            total=Decimal("649.00"),
            gstin="27AABCN1234A1Z5",
        )
        sub_date_2 = today - timedelta(days=5 + m * 30)
        _add(
            slug=f"sub-zoho-{m}",
            vendor="Zoho Books India Pvt Ltd",
            inv_date=sub_date_2,
            category="Software & Subscriptions",
            total=Decimal("1768.82"),
            gstin="33AAACZ1234K1Z2",
        )

    # 2. Routine groceries, fuel, dining, and telecom across each month
    for m in range(months):
        _add(
            slug=f"groceries-dmart-{m}",
            vendor="DMart Avenue Supermarts Ltd Branch 03",
            inv_date=_shift_month(today, m, 8),
            category="Groceries",
            total=Decimal("2450.00") + Decimal(m * 110),
            tax_rate=Decimal("0.05"),
            gstin="27AAACA5678B1Z1",
        )
        _add(
            slug=f"fuel-iocl-{m}",
            vendor="Indian Oil Corporation Petrol Pump",
            inv_date=_shift_month(today, m, 14),
            category="Fuel",
            total=Decimal("1800.00"),
            tax_rate=Decimal("0.00"),
            gstin=None,
        )
        _add(
            slug=f"telecom-airtel-{m}",
            vendor="Bharti Airtel Limited",
            inv_date=_shift_month(today, m, 19),
            category="Utilities",
            total=Decimal("942.82"),
            gstin="07AAACB2894G1Z8",
        )

    # 3. Planted UNUSUAL_AMOUNT: 6 normal Uber rides + 1 huge outlier
    for idx, amt in enumerate(
        [Decimal("240.00"), Decimal("255.00"), Decimal("230.00"), Decimal("260.00"), Decimal("245.00"), Decimal("250.00")]
    ):
        _add(
            slug=f"uber-norm-{idx}",
            vendor="Uber India Systems Pvt Ltd",
            inv_date=today - timedelta(days=95 - idx * 14),
            category="Transport",
            total=amt,
            tax_rate=Decimal("0.05"),
            gstin="29AAACU1234C1Z4",
        )
    _add(
        slug="uber-outlier",
        vendor="Uber India Systems Pvt Ltd",
        inv_date=today - timedelta(days=4),
        category="Transport",
        total=Decimal("2480.00"),
        tax_rate=Decimal("0.05"),
        gstin="29AAACU1234C1Z4",
    )

    # 4. Planted SPEND_SPIKE in Travel (modest baseline in m-3..m-1, big spike this month)
    for m in (3, 2, 1):
        _add(
            slug=f"travel-base-{m}",
            vendor="IRCTC Rail Connect",
            inv_date=_shift_month(today, m, 11),
            category="Travel",
            total=Decimal("1400.00"),
            tax_rate=Decimal("0.05"),
            gstin="07AAACI1234D1Z9",
        )
    _add(
        slug="travel-spike-flight",
        vendor="IndiGo Airlines InterGlobe Aviation Ltd",
        inv_date=today - timedelta(days=2),
        category="Travel",
        total=Decimal("8950.00"),
        tax_rate=Decimal("0.05"),
        gstin="07AAACI9876E1Z3",
    )
    _add(
        slug="travel-spike-hotel",
        vendor="Taj Hotels IHCL",
        inv_date=today - timedelta(days=1),
        category="Travel",
        total=Decimal("6400.00"),
        tax_rate=Decimal("0.12"),
        gstin="27AAACT1234F1Z7",
    )

    # 6. Planted 10-week Groceries history for Adaptive Guidance + clear bump this week
    for wk in range(1, 10):
        base_d = today - timedelta(days=wk * 7)
        _add(
            slug=f"groc-wk-{wk}-a",
            vendor="BigBasket Groceries",
            inv_date=base_d - timedelta(days=2),
            category="Groceries",
            total=Decimal("820.00"),
            tax_rate=Decimal("0.05"),
        )
        _add(
            slug=f"groc-wk-{wk}-b",
            vendor="Mother Dairy Booth",
            inv_date=base_d - timedelta(days=1),
            category="Groceries",
            total=Decimal("680.00"),
            tax_rate=Decimal("0.00"),
        )
    _add(
        slug="groc-cur-bump-a",
        vendor="BigBasket Groceries",
        inv_date=today - timedelta(days=1),
        category="Groceries",
        total=Decimal("2400.00"),
        tax_rate=Decimal("0.05"),
    )
    _add(
        slug="groc-cur-bump-b",
        vendor="Nature's Basket",
        inv_date=today,
        category="Groceries",
        total=Decimal("1050.00"),
        tax_rate=Decimal("0.05"),
    )

    # 5. Planted POSSIBLE_DUPLICATE_PAYMENT (same vendor + exact amount within 1 day)
    _add(
        slug="dup-bluetokai-1",
        vendor="Blue Tokai Coffee Roasters",
        inv_date=today - timedelta(days=7),
        category="Food & Dining",
        total=Decimal("525.00"),
        tax_rate=Decimal("0.05"),
        gstin=None,
    )
    _add(
        slug="dup-bluetokai-2",
        vendor="Blue Tokai Coffee Roasters",
        inv_date=today - timedelta(days=6),
        category="Food & Dining",
        total=Decimal("525.00"),
        tax_rate=Decimal("0.05"),
        gstin=None,
    )

    # 6. Planted NEW_VENDOR_LARGE (single occurrence >= 5000)
    _add(
        slug="new-vendor-croma",
        vendor="Croma Infiniti Retail Ltd",
        inv_date=today - timedelta(days=3),
        category="Office Supplies",
        total=Decimal("18500.00"),
        gstin="27AAACI4444G1Z1",
    )

    # 7. Uncategorised & NEEDS_REVIEW items (excluded from default totals, counted in backlog)
    _add(
        slug="review-swiggymart",
        vendor="Swiggy Instamart",
        inv_date=today - timedelta(days=1),
        category="Groceries",
        total=Decimal("780.00"),
        status="NEEDS_REVIEW",
    )
    _add(
        slug="review-localshop",
        vendor="Sri Lakshmi Stationery",
        inv_date=today - timedelta(days=2),
        category=None,
        total=Decimal("410.00"),
        status="NEEDS_REVIEW",
    )

    # 8. Planted overdue PENDING refund for Refund Tracker & chat get_pending_refunds
    refund_slug = f"{today.strftime('%Y%m')}-flipkart-refund"
    items.append(
        sanitize_for_dynamodb(
            {
                "userId": user_id,
                "expenseId": f"demo-{refund_slug}",
                "receiptId": f"demo-{refund_slug}",
                "vendorName": "Flipkart Internet Pvt Ltd",
                "vendorKey": "flipkart internet",
                "invoiceDate": (today - timedelta(days=18)).isoformat(),
                "currency": "INR",
                "subtotal": Decimal("1100.85"),
                "tax": Decimal("198.15"),
                "total": Decimal("1299.00"),
                "gstin": "29AAACF8974M1Z1",
                "category": "Shopping",
                "categorySource": "RULE",
                "categoryConfidence": Decimal("1.0"),
                "categoryRationale": "Synthetic demo shopping expense with overdue pending refund.",
                "status": "CONFIRMED",
                "needsReview": False,
                "documentType": "INVOICE",
                "paymentMethod": "CARD",
                "refundStatus": "PENDING",
                "pendingRefundAmount": Decimal("1299.00"),
                "refundedAmount": Decimal("0.00"),
                "refundExpectedBy": (today - timedelta(days=4)).isoformat(),
                "issues": [],
                "lineItems": [],
                "source": "demo_seed",
                "isDemo": True,
                "version": 1,
                "editHistory": [],
                "createdAt": now_iso,
                "updatedAt": now_iso,
            }
        )
    )

    return items


def build_synthetic_demo_budgets(user_id: str) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return [
        {
            "userId": user_id,
            "budgetKey": "Travel",
            "monthlyLimit": Decimal("10000.00"),
            "currency": "INR",
            "alertAtPercent": 80,
            "isDemo": True,
            "createdAt": now,
            "updatedAt": now,
        },
        {
            "userId": user_id,
            "budgetKey": "Food & Dining",
            "monthlyLimit": Decimal("4000.00"),
            "currency": "INR",
            "alertAtPercent": 80,
            "isDemo": True,
            "createdAt": now,
            "updatedAt": now,
        },
        {
            "userId": user_id,
            "budgetKey": "__TOTAL__",
            "monthlyLimit": Decimal("50000.00"),
            "currency": "INR",
            "alertAtPercent": 80,
            "isDemo": True,
            "createdAt": now,
            "updatedAt": now,
        },
    ]


def build_synthetic_demo_warranties(user_id: str) -> list[dict[str, Any]]:
    today = ist_today()
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return [
        {
            "userId": user_id,
            "warrantyId": "demo-warranty-croma-headset",
            "expenseId": f"demo-{today.strftime('%Y%m')}-new-vendor-croma",
            "receiptId": f"demo-{today.strftime('%Y%m')}-new-vendor-croma",
            "itemDescription": "Sony Noise Cancelling Headphones",
            "purchaseDate": (today - timedelta(days=353)).isoformat(),
            "vendorName": "Croma Infiniti Retail Ltd",
            "amount": Decimal("18500.00"),
            "warrantyMonths": 12,
            "warrantySource": "PRINTED",
            "printedSnippet": "1 Year Manufacturer Warranty",
            "expiresOn": (today + timedelta(days=12)).isoformat(),
            "status": "ACTIVE",
            "isDemo": True,
            "version": 1,
            "createdAt": now,
            "updatedAt": now,
        },
    ]


def build_synthetic_demo_prices(user_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    today = ist_today()
    prev_d = (today - timedelta(days=20)).isoformat()
    curr_d = (today - timedelta(days=2)).isoformat()
    items = [
        {
            "userId": user_id,
            "itemKey": "amul_taaza_milk_500ml",
            "displayName": "Amul Taaza Toned Milk 500ml",
            "sizeValue": Decimal("500"),
            "sizeUnit": "ml",
            "baseUnitLabel": "per 100 ml",
            "lastUnitPrice": Decimal("6.40"),
            "lastDate": curr_d,
            "lastVendorKey": "swiggy instamart",
            "observationCount": 2,
            "ignored": False,
            "isDemo": True,
            "version": 1,
        }
    ]
    observations = [
        {
            "userId": user_id,
            "obsKey": f"amul_taaza_milk_500ml#{prev_d}#demo-p1#0",
            "itemKey": "amul_taaza_milk_500ml",
            "vendorKey": "swiggy instamart",
            "expenseId": "demo-p1",
            "quantity": Decimal("1"),
            "unitPrice": Decimal("27.00"),
            "unitPricePerBase": Decimal("5.40"),
            "linePrice": Decimal("27.00"),
            "currency": "INR",
            "date": prev_d,
            "sizeUnit": "ml",
            "baseUnitLabel": "per 100 ml",
            "isDemo": True,
        },
        {
            "userId": user_id,
            "obsKey": f"amul_taaza_milk_500ml#{curr_d}#demo-p2#0",
            "itemKey": "amul_taaza_milk_500ml",
            "vendorKey": "swiggy instamart",
            "expenseId": "demo-p2",
            "quantity": Decimal("1"),
            "unitPrice": Decimal("32.00"),
            "unitPricePerBase": Decimal("6.40"),
            "linePrice": Decimal("32.00"),
            "currency": "INR",
            "date": curr_d,
            "sizeUnit": "ml",
            "baseUnitLabel": "per 100 ml",
            "isDemo": True,
        },
    ]
    return items, observations


def _valid_gstin(prefix14: str) -> str:
    from validation import compute_gstin_check_char
    return prefix14 + compute_gstin_check_char(prefix14)


def build_business_demo_expenses(user_id: str) -> list[dict[str, Any]]:
    """Build synthetic BUSINESS demo expenses: 5 suppliers with regular large bills, 1 spike, 1 new vendor, 1 bad-checksum GSTIN."""
    today = ist_today()
    suppliers = [
        ("Patel Distributors", _valid_gstin("27AABCP1234L1Z"), Decimal("65000.00")),
        ("Mahalaxmi Wholesale", _valid_gstin("27AABCM2234K1Z"), Decimal("48000.00")),
        ("Metro Cash & Carry", _valid_gstin("29AABCM9999B1Z"), Decimal("55000.00")),
        ("Sri Ganesh Packaging", _valid_gstin("27AABCS8888D1Z"), Decimal("32000.00")),
        ("Apex Logistics Pvt Ltd", _valid_gstin("27AABCA7777E1Z"), Decimal("42000.00")),
    ]
    rows: list[dict[str, Any]] = []
    for idx, (vendor, gstin, amt) in enumerate(suppliers):
        for bill_i in range(1, 5):
            inv_d = today - timedelta(days=idx * 5 + bill_i * 7)
            sub = (amt / Decimal("1.18")).quantize(Decimal("0.01"))
            tax = (amt - sub).quantize(Decimal("0.01"))
            half_tax = (tax / Decimal("2")).quantize(Decimal("0.01"))
            rows.append({
                "userId": user_id,
                "expenseId": _demo_id(f"biz-{idx}-{bill_i}"),
                "receiptId": _demo_id(f"biz-{idx}-{bill_i}"),
                "vendorName": vendor,
                "vendorKey": normalize_vendor_key(vendor),
                "invoiceDate": inv_d.isoformat(),
                "currency": "INR",
                "subtotal": sub,
                "tax": tax,
                "cgst": half_tax,
                "sgst": tax - half_tax,
                "total": amt,
                "gstin": gstin,
                "category": "Office Supplies",
                "status": "CONFIRMED",
                "needsReview": False,
                "isDemo": True,
            })
    # 1 unusually large bill (4x usual)
    rows.append({
        "userId": user_id,
        "expenseId": _demo_id("biz-spike"),
        "receiptId": _demo_id("biz-spike"),
        "vendorName": "Patel Distributors",
        "vendorKey": normalize_vendor_key("Patel Distributors"),
        "invoiceDate": today.isoformat(),
        "currency": "INR",
        "subtotal": Decimal("203389.83"),
        "tax": Decimal("36610.17"),
        "total": Decimal("240000.00"),
        "gstin": _valid_gstin("27AABCP1234L1Z"),
        "category": "Office Supplies",
        "status": "NEEDS_REVIEW",
        "needsReview": True,
        "autopilotReason": "₹2,40,000 is 3.7x your usual bill from Patel Distributors.",
        "isDemo": True,
    })
    # 1 new vendor bill above ₹25,000
    rows.append({
        "userId": user_id,
        "expenseId": _demo_id("biz-new-vendor"),
        "receiptId": _demo_id("biz-new-vendor"),
        "vendorName": "New Horizon Traders",
        "vendorKey": normalize_vendor_key("New Horizon Traders"),
        "invoiceDate": today.isoformat(),
        "currency": "INR",
        "subtotal": Decimal("25423.73"),
        "tax": Decimal("4576.27"),
        "total": Decimal("30000.00"),
        "gstin": _valid_gstin("27AABCN1111F1Z"),
        "category": "Office Supplies",
        "status": "NEEDS_REVIEW",
        "needsReview": True,
        "autopilotReason": "First bill from this vendor above ₹25,000.",
        "isDemo": True,
    })
    # 1 deliberate checksum-mismatch GSTIN sample (< ₹50,000 -> auto-approved with warning)
    rows.append({
        "userId": user_id,
        "expenseId": _demo_id("biz-bad-gstin-checksum"),
        "receiptId": _demo_id("biz-bad-gstin-checksum"),
        "vendorName": "Krishna Agro & Spice Wholesalers",
        "vendorKey": normalize_vendor_key("Krishna Agro & Spice Wholesalers"),
        "invoiceDate": today.isoformat(),
        "currency": "INR",
        "subtotal": Decimal("19287.62"),
        "tax": Decimal("964.38"),
        "total": Decimal("20252.00"),
        "gstin": "27AABCK7241A1Z0",
        "gstinWarning": "GSTIN could not be verified, please check the number",
        "gstinIssueCode": "GSTIN_CHECKSUM_MISMATCH",
        "category": "Groceries",
        "status": "CONFIRMED",
        "needsReview": False,
        "isDemo": True,
    })
    return rows


def build_demo_user_prefs(user_id: str, *, business: bool = False) -> dict[str, Any]:
    """Build a completed Setup Wizard UserPrefs record for PERSONAL or BUSINESS demo users."""
    from setup_presets import SETUP_VERSION, compute_setup_presets

    now_iso = datetime.now(timezone.utc).isoformat()
    if business:
        profile = {
            "accountType": "BUSINESS",
            "businessType": "KIRANA",
            "shopName": "Krishna Kirana & General Store",
            "gstin": _valid_gstin("27AABCK7241A1Z"),
            "buysOnCredit": "YES",
            "billSizeBand": "MEDIUM",
            "hasAccountant": True,
            "accountantEmail": "ca.demo@example.com",
            "channels": ["IN_APP"],
            "language": "en",
            "autopilotEnabled": True,
        }
    else:
        profile = {
            "accountType": "PERSONAL",
            "trackGoals": ["HOUSEHOLD", "WARRANTIES", "SUBSCRIPTIONS"],
            "budgetMode": "AUTO",
            "channels": ["IN_APP"],
            "language": "en",
            "autopilotEnabled": True,
        }
    presets = compute_setup_presets(profile)
    rem = presets["reminderDefaults"]
    return {
        "userId": user_id,
        "setupProfile": presets["setup"],
        "setupCompletedAt": now_iso,
        "setupVersion": SETUP_VERSION,
        "setupWizardStep": 7,
        "setupDismissCount": 0,
        "autopilotSettings": presets["autopilotSettings"],
        "reminderOptIn": rem["reminderOptIn"],
        "monthlySummaryOptIn": rem["monthlySummaryOptIn"],
        "alertDigestOptIn": rem["alertDigestOptIn"],
        "alertTypes": rem["alertTypes"],
        "guidanceEnabled": rem["guidanceEnabled"],
        "guidanceChannel": rem["guidanceChannel"],
        "guidanceLanguage": rem["guidanceLanguage"],
        "guidanceDay": rem["guidanceDay"],
        "guidanceHour": rem["guidanceHour"],
        "accountantPackReminder": rem["accountantPackReminder"],
        "createdAt": now_iso,
        "updatedAt": now_iso,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed synthetic Indian demo expenses for Step 5.")
    parser.add_argument("--user-id", required=True, help="Cognito user sub (UUID) owning the demo expenses.")
    parser.add_argument("--months", type=int, default=6, help="Number of months of history (default: 6).")
    parser.add_argument("--business", action="store_true", help="Seed BUSINESS demo profile (5 suppliers, large bills, spike, new vendor).")
    parser.add_argument("--stack-name", default="receipt-agent-dev", help="SAM stack name (default: receipt-agent-dev).")
    parser.add_argument("--table-name", default=None, help="Optional explicit Expenses DynamoDB table name.")
    parser.add_argument("--region", default="us-east-1", help="AWS region (default: us-east-1).")
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", "receipt-dev"), help="AWS CLI profile.")
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Required explicit confirmation flag before writing synthetic items to DynamoDB.",
    )
    args = parser.parse_args()

    if not args.confirm:
        print("Refusing to write to DynamoDB without explicit --confirm flag.", file=sys.stderr)
        print("Re-run with --confirm once you verify --user-id and --profile.", file=sys.stderr)
        return 1

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    table_name = _resolve_expenses_table(session, args.stack_name, args.table_name)
    items = (
        build_business_demo_expenses(args.user_id)
        if args.business
        else build_synthetic_demo_expenses(args.user_id, months=max(3, args.months))
    )

    ddb = session.resource("dynamodb")
    table = ddb.Table(table_name)
    with table.batch_writer() as batch:
        for item in items:
            batch.put_item(Item=item)

    # Seed supporting demo Budgets, WarrantyItems, and PriceMemory rows if stack outputs exist
    try:
        cfn = session.client("cloudformation")
        outputs = {
            o["OutputKey"]: o["OutputValue"]
            for o in cfn.describe_stacks(StackName=args.stack_name)["Stacks"][0].get("Outputs", [])
        }
        if outputs.get("BudgetsTableName"):
            with ddb.Table(outputs["BudgetsTableName"]).batch_writer() as b_batch:
                for b in build_synthetic_demo_budgets(args.user_id):
                    b_batch.put_item(Item=b)
        if outputs.get("WarrantyItemsTableName"):
            with ddb.Table(outputs["WarrantyItemsTableName"]).batch_writer() as w_batch:
                for w in build_synthetic_demo_warranties(args.user_id):
                    w_batch.put_item(Item=w)
        if outputs.get("PriceItemsTableName") and outputs.get("PriceObservationsTableName"):
            p_items, p_obs = build_synthetic_demo_prices(args.user_id)
            with ddb.Table(outputs["PriceItemsTableName"]).batch_writer() as pi_batch:
                for pi in p_items:
                    pi_batch.put_item(Item=pi)
            with ddb.Table(outputs["PriceObservationsTableName"]).batch_writer() as po_batch:
                for po in p_obs:
                    po_batch.put_item(Item=po)
        if outputs.get("UserPrefsTableName"):
            ddb.Table(outputs["UserPrefsTableName"]).put_item(
                Item=build_demo_user_prefs(args.user_id, business=args.business)
            )
    except Exception:
        pass

    total_included = sum(
        (Decimal(str(i["total"])) for i in items if i["status"] in ("VALIDATED", "CONFIRMED")),
        Decimal("0"),
    )
    print(f"Seeded {len(items)} synthetic demo expenses into {table_name} for userId={args.user_id}.")
    print(f"Included VALIDATED/CONFIRMED total: INR {fmt_money(total_included)}")
    print("Planted patterns: SUBSCRIPTION (Netflix/Zoho), SPEND_SPIKE (Travel), POSSIBLE_DUPLICATE_PAYMENT (Blue Tokai), UNUSUAL_AMOUNT (Uber), NEW_VENDOR_LARGE (Croma), plus 2 NEEDS_REVIEW rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
