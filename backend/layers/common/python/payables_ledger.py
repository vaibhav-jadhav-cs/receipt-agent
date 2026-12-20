"""Pure ledger math, Indian INR formatting, aging buckets, and DynamoDB helpers for Payables."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from db import get_dynamodb_resource, sanitize_for_dynamodb
from utils import utc_now_iso
from vendor_key import normalize_vendor_key


class PayableError(Exception):
    """Domain error with HTTP status code and machine-readable code."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _q2(val: Any) -> Decimal:
    try:
        return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0.00")


def format_inr(amount: Any) -> str:
    """Format a Decimal/numeric value using Indian digit grouping (e.g. ₹1,25,000.00)."""
    dec = _q2(amount)
    sign = "-" if dec < Decimal("0") else ""
    abs_val = abs(dec)
    whole_str, frac_str = f"{abs_val:.2f}".split(".")
    if len(whole_str) <= 3:
        grouped = whole_str
    else:
        last3 = whole_str[-3:]
        rest = whole_str[:-3]
        pairs: list[str] = []
        while len(rest) > 2:
            pairs.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            pairs.append(rest)
        grouped = ",".join(reversed(pairs)) + "," + last3
    return f"{sign}₹{grouped}.{frac_str}"


def aging_bucket(due_date_str: str | None, today_ist: date) -> str:
    """Classify an unpaid/partial bill into CURRENT, 0-7, 8-30, 31-60, or 60+ overdue days."""
    if not due_date_str:
        return "CURRENT"
    try:
        due = date.fromisoformat(str(due_date_str)[:10])
    except ValueError:
        return "CURRENT"
    overdue_days = (today_ist - due).days
    if overdue_days <= 0:
        return "CURRENT"
    if overdue_days <= 7:
        return "0-7"
    if overdue_days <= 30:
        return "8-30"
    if overdue_days <= 60:
        return "31-60"
    return "60+"


def effective_expense_payable_fields(expense: dict[str, Any]) -> dict[str, Any]:
    """
    Normalise an Expense item into payable fields.
    Backward-compatible: older expenses without `paymentStatus` are treated as PAID.
    """
    total = _q2(expense.get("total") or "0.00")
    status = str(expense.get("paymentStatus") or "PAID").upper()
    if status not in ("PAID", "PARTIAL", "UNPAID"):
        status = "PAID"

    if expense.get("balanceDue") is not None:
        balance_due = _q2(expense.get("balanceDue"))
    elif status == "PAID":
        balance_due = Decimal("0.00")
    else:
        paid_raw = _q2(expense.get("amountPaid") or "0.00")
        balance_due = max(Decimal("0.00"), _q2(total - paid_raw))

    if expense.get("amountPaid") is not None:
        amount_paid = _q2(expense.get("amountPaid"))
    elif status == "PAID":
        amount_paid = total
    else:
        amount_paid = max(Decimal("0.00"), _q2(total - balance_due))

    supplier_key = str(
        expense.get("supplierKey")
        or expense.get("vendorKey")
        or normalize_vendor_key(expense.get("vendorName"))
        or "unknown"
    )
    return {
        "paymentStatus": status,
        "total": total,
        "amountPaid": amount_paid,
        "balanceDue": balance_due,
        "dueDate": expense.get("dueDate"),
        "creditDays": expense.get("creditDays"),
        "supplierKey": supplier_key,
    }


def compute_payables_summary(
    expenses: list[dict[str, Any]],
    suppliers_by_key: dict[str, dict[str, Any]],
    today_ist: date,
) -> dict[str, Any]:
    """Compute aggregate payables totals and suppliers sorted by urgency."""
    total_due = Decimal("0.00")
    overdue_total = Decimal("0.00")
    due_in_7 = Decimal("0.00")
    due_in_30 = Decimal("0.00")

    sup_agg: dict[str, dict[str, Any]] = {}

    for exp in expenses:
        eff = effective_expense_payable_fields(exp)
        bal = eff["balanceDue"]
        if bal <= Decimal("0.00") or eff["paymentStatus"] == "PAID":
            continue

        total_due += bal
        due_str = eff["dueDate"]
        days_until: int | None = None
        overdue_days = 0
        if due_str:
            try:
                due_d = date.fromisoformat(str(due_str)[:10])
                days_until = (due_d - today_ist).days
                if days_until < 0:
                    overdue_days = -days_until
                    overdue_total += bal
                elif days_until <= 7:
                    due_in_7 += bal
                if 0 <= days_until <= 30:
                    due_in_30 += bal
            except ValueError:
                pass

        skey = eff["supplierKey"]
        if skey not in sup_agg:
            sup_meta = suppliers_by_key.get(skey, {})
            sup_agg[skey] = {
                "supplierKey": skey,
                "displayName": sup_meta.get("displayName") or exp.get("vendorName") or skey,
                "phone": sup_meta.get("phone"),
                "defaultCreditDays": sup_meta.get("defaultCreditDays"),
                "balanceDue": Decimal("0.00"),
                "overdueAmount": Decimal("0.00"),
                "maxOverdueDays": 0,
                "earliestDueDate": None,
                "billCount": 0,
                "agingBucket": "CURRENT",
            }

        entry = sup_agg[skey]
        entry["balanceDue"] += bal
        entry["billCount"] += 1
        if overdue_days > 0:
            entry["overdueAmount"] += bal
            if overdue_days > entry["maxOverdueDays"]:
                entry["maxOverdueDays"] = overdue_days
                entry["agingBucket"] = aging_bucket(due_str, today_ist)
        if due_str and (entry["earliestDueDate"] is None or str(due_str) < str(entry["earliestDueDate"])):
            entry["earliestDueDate"] = due_str

    suppliers_sorted = sorted(
        sup_agg.values(),
        key=lambda s: (
            -s["maxOverdueDays"],
            s["earliestDueDate"] or "9999-12-31",
            -s["balanceDue"],
        ),
    )

    serialized_suppliers = [
        {
            **s,
            "balanceDue": str(_q2(s["balanceDue"])),
            "balanceDueFormatted": format_inr(s["balanceDue"]),
            "overdueAmount": str(_q2(s["overdueAmount"])),
        }
        for s in suppliers_sorted
    ]

    return {
        "totalDue": str(_q2(total_due)),
        "totalDueFormatted": format_inr(total_due),
        "overdue": str(_q2(overdue_total)),
        "overdueFormatted": format_inr(overdue_total),
        "dueIn7Days": str(_q2(due_in_7)),
        "dueIn7DaysFormatted": format_inr(due_in_7),
        "dueIn30Days": str(_q2(due_in_30)),
        "dueIn30DaysFormatted": format_inr(due_in_30),
        "suppliers": serialized_suppliers,
    }


def compute_supplier_ledger(
    expenses: list[dict[str, Any]],
    payments: list[dict[str, Any]],
    today_ist: date,
) -> dict[str, Any]:
    """Build full bill/payment ledger, running balance, and aging buckets for one supplier."""
    buckets: dict[str, Decimal] = {
        "CURRENT": Decimal("0.00"),
        "0-7": Decimal("0.00"),
        "8-30": Decimal("0.00"),
        "31-60": Decimal("0.00"),
        "60+": Decimal("0.00"),
    }

    events: list[dict[str, Any]] = []
    bills_out: list[dict[str, Any]] = []

    for exp in expenses:
        eff = effective_expense_payable_fields(exp)
        bal = eff["balanceDue"]
        if bal > Decimal("0.00") and eff["paymentStatus"] != "PAID":
            bkt = aging_bucket(eff["dueDate"], today_ist)
            buckets[bkt] += bal

        bills_out.append(
            {
                "expenseId": exp.get("expenseId"),
                "invoiceDate": exp.get("invoiceDate"),
                "invoiceNumber": exp.get("invoiceNumber"),
                "total": str(eff["total"]),
                "amountPaid": str(eff["amountPaid"]),
                "balanceDue": str(bal),
                "paymentStatus": eff["paymentStatus"],
                "dueDate": eff["dueDate"],
                "creditDays": eff["creditDays"],
                "agingBucket": aging_bucket(eff["dueDate"], today_ist) if bal > Decimal("0") else "CURRENT",
            }
        )
        events.append(
            {
                "type": "BILL",
                "date": exp.get("invoiceDate") or str(exp.get("createdAt") or "")[:10],
                "sortAt": exp.get("createdAt") or exp.get("invoiceDate") or "",
                "expenseId": exp.get("expenseId"),
                "amount": str(eff["total"]),
                "delta": eff["total"],
                "note": exp.get("invoiceNumber") or "Bill",
            }
        )

    payments_out: list[dict[str, Any]] = []
    for pay in payments:
        amt = _q2(pay.get("amount") or "0.00")
        payments_out.append(
            {
                "paymentSk": pay.get("paymentSk"),
                "expenseId": pay.get("expenseId"),
                "paymentId": pay.get("paymentId"),
                "amount": str(amt),
                "paidOn": pay.get("paidOn"),
                "method": pay.get("method"),
                "note": pay.get("note"),
                "source": pay.get("source"),
            }
        )
        events.append(
            {
                "type": "PAYMENT",
                "date": pay.get("paidOn") or str(pay.get("createdAt") or "")[:10],
                "sortAt": pay.get("createdAt") or pay.get("paidOn") or "",
                "expenseId": pay.get("expenseId"),
                "paymentId": pay.get("paymentId"),
                "amount": str(amt),
                "delta": -amt,
                "method": pay.get("method"),
                "note": pay.get("note") or "Payment",
            }
        )

    events.sort(key=lambda e: (str(e["date"]), str(e["sortAt"])))
    running = Decimal("0.00")
    ledger_rows: list[dict[str, Any]] = []
    for ev in events:
        running = _q2(running + ev["delta"])
        ledger_rows.append(
            {
                "type": ev["type"],
                "date": ev["date"],
                "expenseId": ev["expenseId"],
                "paymentId": ev.get("paymentId"),
                "amount": ev["amount"],
                "method": ev.get("method"),
                "note": ev.get("note"),
                "runningBalance": str(running),
            }
        )

    return {
        "bills": bills_out,
        "payments": payments_out,
        "ledger": ledger_rows,
        "runningBalance": str(running),
        "runningBalanceFormatted": format_inr(running),
        "agingBuckets": {k: str(_q2(v)) for k, v in buckets.items()},
    }


def ensure_supplier_record(
    suppliers_table_name: str,
    user_id: str,
    vendor_name: str | None,
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any] | None:
    """Auto-create a Suppliers record for a vendor if it does not already exist."""
    supplier_key = normalize_vendor_key(vendor_name)
    if not supplier_key:
        return None
    ddb = ddb_resource or get_dynamodb_resource()
    table = ddb.Table(suppliers_table_name)
    now = utc_now_iso()
    item = sanitize_for_dynamodb(
        {
            "userId": user_id,
            "supplierKey": supplier_key,
            "displayName": str(vendor_name or supplier_key).strip(),
            "createdAt": now,
            "updatedAt": now,
        }
    )
    try:
        table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(userId) AND attribute_not_exists(supplierKey)",
        )
        return item
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return table.get_item(Key={"userId": user_id, "supplierKey": supplier_key}).get("Item")
        raise


def record_expense_payment(
    *,
    expenses_table_name: str,
    payments_table_name: str,
    suppliers_table_name: str | None,
    user_id: str,
    expense_id: str,
    amount: Decimal,
    method: str,
    paid_on: str,
    note: str | None = None,
    source: str = "app",
    idempotency_key: str | None = None,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    """
    Idempotently record a supplier payment against an expense with conditional balance locking.
    """
    amt = _q2(amount)
    if amt <= Decimal("0.00"):
        raise PayableError(400, "INVALID_AMOUNT", "Payment amount must be greater than zero.")

    ddb = ddb_resource or get_dynamodb_resource()
    exp_table = ddb.Table(expenses_table_name)
    pay_table = ddb.Table(payments_table_name)

    expense = exp_table.get_item(Key={"userId": user_id, "expenseId": expense_id}).get("Item")
    if not expense:
        raise PayableError(404, "NOT_FOUND", "Expense not found.")

    # Idempotency check across existing payments for this expense
    if idempotency_key:
        existing_payments = pay_table.query(
            KeyConditionExpression=Key("userId").eq(user_id)
            & Key("paymentSk").begins_with(f"{expense_id}#")
        ).get("Items") or []
        for p in existing_payments:
            if p.get("idempotencyKey") == idempotency_key:
                eff = effective_expense_payable_fields(expense)
                return {
                    "idempotentReplay": True,
                    "payment": p,
                    "expense": {
                        "expenseId": expense_id,
                        "paymentStatus": eff["paymentStatus"],
                        "amountPaid": str(eff["amountPaid"]),
                        "balanceDue": str(eff["balanceDue"]),
                    },
                }

    eff = effective_expense_payable_fields(expense)
    current_balance = eff["balanceDue"]
    current_paid = eff["amountPaid"]

    if amt > current_balance:
        raise PayableError(
            400,
            "OVERPAYMENT",
            f"Payment ({amt}) exceeds remaining balance due ({current_balance}).",
        )

    new_paid = _q2(current_paid + amt)
    new_balance = _q2(current_balance - amt)
    new_status = "PAID" if new_balance == Decimal("0.00") else "PARTIAL"
    supplier_key = eff["supplierKey"]
    now = utc_now_iso()

    # Conditional write: prevent concurrent payments from driving balance negative
    cond_expr = "attribute_exists(userId) AND attribute_exists(expenseId)"
    expr_vals: dict[str, Any] = {
        ":ps": new_status,
        ":ap": str(new_paid),
        ":bd": str(new_balance),
        ":sk": supplier_key,
        ":now": now,
    }
    if expense.get("balanceDue") is not None:
        cond_expr += " AND balanceDue = :expected_bd"
        expr_vals[":expected_bd"] = expense["balanceDue"]
    else:
        cond_expr += " AND attribute_not_exists(balanceDue)"

    update_expr = (
        "SET paymentStatus = :ps, amountPaid = :ap, balanceDue = :bd, "
        "supplierKey = :sk, updatedAt = :now"
    )
    if new_status == "PAID":
        update_expr += " REMOVE dueDate"

    try:
        exp_table.update_item(
            Key={"userId": user_id, "expenseId": expense_id},
            UpdateExpression=update_expr,
            ConditionExpression=cond_expr,
            ExpressionAttributeValues=expr_vals,
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise PayableError(
                409,
                "CONFLICT",
                "Expense balance changed concurrently. Please refresh and try again.",
            ) from exc
        raise

    payment_id = str(uuid.uuid4())
    payment_item = sanitize_for_dynamodb(
        {
            "userId": user_id,
            "paymentSk": f"{expense_id}#{payment_id}",
            "paymentId": payment_id,
            "expenseId": expense_id,
            "supplierKey": supplier_key,
            "amount": str(amt),
            "paidOn": paid_on,
            "method": method,
            "note": note,
            "source": source,
            "idempotencyKey": idempotency_key,
            "createdAt": now,
        }
    )
    pay_table.put_item(Item=payment_item)

    if suppliers_table_name:
        ensure_supplier_record(
            suppliers_table_name,
            user_id,
            expense.get("vendorName"),
            ddb_resource=ddb,
        )

    return {
        "idempotentReplay": False,
        "payment": payment_item,
        "expense": {
            "expenseId": expense_id,
            "paymentStatus": new_status,
            "amountPaid": str(new_paid),
            "balanceDue": str(new_balance),
            "supplierKey": supplier_key,
        },
    }
