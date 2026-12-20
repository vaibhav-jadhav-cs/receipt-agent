"""JWT-authenticated API for Supplier Credit (Udhaar) Manager — Phase 1."""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import unquote

from boto3.dynamodb.conditions import Key

from analytics import ist_today
from db import get_dynamodb_resource, sanitize_for_dynamodb
from parsing import decimals_to_str
from payables_ledger import (
    PayableError,
    compute_payables_summary,
    compute_supplier_ledger,
    effective_expense_payable_fields,
    ensure_supplier_record,
    record_expense_payment,
)
from payables_parser import (
    ALLOWED_PAYMENT_METHODS,
    PayableParseError,
    parse_payable_text,
    sanitize_note,
)
from utils import (
    error_response,
    extract_request_id,
    extract_user_id,
    get_logger,
    guard_not_deleting,
    json_response,
    parse_json_body,
    safe_log,
    utc_now_iso,
)
from vendor_key import normalize_vendor_key

logger = get_logger(__name__)


def _path_param(event: dict[str, Any], name: str) -> str:
    val = (event.get("pathParameters") or {}).get(name)
    return unquote(str(val)).strip() if val else ""

_DRAFT_TTL_SECONDS = 24 * 3600


def _table_names() -> dict[str, str]:
    return {
        "expenses": os.environ["EXPENSES_TABLE"],
        "suppliers": os.environ["SUPPLIERS_TABLE"],
        "payments": os.environ["SUPPLIER_PAYMENTS_TABLE"],
        "drafts": os.environ["PAYABLE_DRAFTS_TABLE"],
    }


def _query_all_user_items(table_name: str, user_id: str, *, ddb_resource: Any | None = None) -> list[dict[str, Any]]:
    ddb = ddb_resource or get_dynamodb_resource()
    table = ddb.Table(table_name)
    items: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(user_id)}
    while True:
        resp = table.query(**kwargs)
        items.extend(resp.get("Items") or [])
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key
    return items


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    clean = json.loads(
        json.dumps(
            payload,
            default=lambda o: int(o) if isinstance(o, Decimal) and o == int(o) else str(o),
        )
    )
    return json_response(200, clean)


def _handle_get_payables(user_id: str, *, ddb_resource: Any | None = None) -> dict[str, Any]:
    tbls = _table_names()
    expenses = _query_all_user_items(tbls["expenses"], user_id, ddb_resource=ddb_resource)
    suppliers_list = _query_all_user_items(tbls["suppliers"], user_id, ddb_resource=ddb_resource)
    suppliers_by_key = {str(s["supplierKey"]): s for s in suppliers_list if s.get("supplierKey")}
    summary = compute_payables_summary(expenses, suppliers_by_key, ist_today())
    return _ok(summary)


def _handle_get_supplier_ledger(
    user_id: str,
    supplier_key: str,
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    tbls = _table_names()
    ddb = ddb_resource or get_dynamodb_resource()
    clean_key = supplier_key.strip().lower()
    supplier = ddb.Table(tbls["suppliers"]).get_item(
        Key={"userId": user_id, "supplierKey": clean_key}
    ).get("Item")

    all_expenses = _query_all_user_items(tbls["expenses"], user_id, ddb_resource=ddb)
    matching_expenses = [
        exp for exp in all_expenses
        if effective_expense_payable_fields(exp)["supplierKey"] == clean_key
    ]
    if not supplier and not matching_expenses:
        return error_response(404, "NOT_FOUND", "Supplier not found.")

    all_payments = _query_all_user_items(tbls["payments"], user_id, ddb_resource=ddb)
    exp_ids = {str(e.get("expenseId")) for e in matching_expenses}
    matching_payments = [
        p for p in all_payments
        if p.get("supplierKey") == clean_key or str(p.get("expenseId")) in exp_ids
    ]

    ledger = compute_supplier_ledger(matching_expenses, matching_payments, ist_today())
    display_name = (
        (supplier or {}).get("displayName")
        or (matching_expenses[0].get("vendorName") if matching_expenses else None)
        or clean_key
    )
    return _ok(
        {
            "supplier": {
                "supplierKey": clean_key,
                "displayName": display_name,
                "phone": (supplier or {}).get("phone"),
                "defaultCreditDays": (supplier or {}).get("defaultCreditDays"),
                "notes": (supplier or {}).get("notes"),
            },
            **ledger,
        },
    )


def _handle_patch_supplier(
    user_id: str,
    supplier_key: str,
    body: dict[str, Any],
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    tbls = _table_names()
    ddb = ddb_resource or get_dynamodb_resource()
    clean_key = supplier_key.strip().lower()
    if not clean_key:
        return error_response(400, "INVALID_SUPPLIER", "Invalid supplierKey.")

    table = ddb.Table(tbls["suppliers"])
    existing = table.get_item(Key={"userId": user_id, "supplierKey": clean_key}).get("Item")

    now = utc_now_iso()
    display_name = str(body.get("displayName") or (existing or {}).get("displayName") or clean_key).strip()[:120]
    phone_raw = body.get("phone") if "phone" in body else (existing or {}).get("phone")
    phone = re.sub(r"[^0-9+\-\s]", "", str(phone_raw)).strip()[:24] if phone_raw else None
    notes_raw = body.get("notes") if "notes" in body else (existing or {}).get("notes")
    notes = sanitize_note(notes_raw) if notes_raw else None

    default_days = (existing or {}).get("defaultCreditDays")
    if "defaultCreditDays" in body:
        val = body["defaultCreditDays"]
        if val is None or val == "":
            default_days = None
        else:
            if isinstance(val, bool):
                return error_response(400, "INVALID_CREDIT_DAYS", "defaultCreditDays must be an integer.")
            try:
                days_int = int(val)
            except (TypeError, ValueError):
                return error_response(400, "INVALID_CREDIT_DAYS", "defaultCreditDays must be an integer.")
            if days_int < 0 or days_int > 365:
                return error_response(400, "INVALID_CREDIT_DAYS", "defaultCreditDays must be between 0 and 365.")
            default_days = days_int

    item = sanitize_for_dynamodb(
        {
            "userId": user_id,
            "supplierKey": clean_key,
            "displayName": display_name,
            "phone": phone,
            "defaultCreditDays": default_days,
            "notes": notes,
            "createdAt": (existing or {}).get("createdAt") or now,
            "updatedAt": now,
        }
    )
    table.put_item(Item=item)
    return _ok({"supplier": item})


def _handle_post_parse_draft(
    user_id: str,
    body: dict[str, Any],
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    tbls = _table_names()
    ddb = ddb_resource or get_dynamodb_resource()
    text = body.get("text")
    expense_id = str(body.get("expenseId") or "").strip()
    if not expense_id:
        return error_response(400, "MISSING_EXPENSE_ID", "expenseId is required.")

    expense = ddb.Table(tbls["expenses"]).get_item(
        Key={"userId": user_id, "expenseId": expense_id}
    ).get("Item")
    if not expense:
        return error_response(404, "NOT_FOUND", "Expense not found.")

    bill_total = Decimal(str(expense.get("total") or "0.00"))
    try:
        extracted, computed = parse_payable_text(
            str(text or ""),
            bill_total=bill_total,
            today_ist=ist_today(),
        )
    except PayableParseError as exc:
        return error_response(400, exc.code, exc.message)

    draft_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=_DRAFT_TTL_SECONDS)
    supplier_key = effective_expense_payable_fields(expense)["supplierKey"]

    draft_item = sanitize_for_dynamodb(
        {
            "userId": user_id,
            "draftId": draft_id,
            "expenseId": expense_id,
            "supplierKey": supplier_key,
            "vendorName": expense.get("vendorName"),
            "billTotal": str(bill_total),
            "status": "OPEN",
            "parsed": {k: str(v) for k, v in extracted.items()},
            "computed": {
                "paymentStatus": computed.payment_status,
                "amountPaid": str(computed.amount_paid),
                "balanceDue": str(computed.balance_due),
                "creditDays": computed.credit_days,
                "dueDate": computed.due_date,
                "method": computed.method,
                "note": computed.note,
            },
            "createdAt": utc_now_iso(),
            "expiresAt": expires.isoformat().replace("+00:00", "Z"),
            "ttl": int(expires.timestamp()),
        }
    )
    ddb.Table(tbls["drafts"]).put_item(Item=draft_item)
    return _ok({"draft": draft_item})


def _handle_confirm_draft(
    user_id: str,
    draft_id: str,
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    tbls = _table_names()
    ddb = ddb_resource or get_dynamodb_resource()
    drafts_table = ddb.Table(tbls["drafts"])
    draft = drafts_table.get_item(Key={"userId": user_id, "draftId": draft_id}).get("Item")
    if not draft:
        return error_response(404, "NOT_FOUND", "Draft not found.")
    if draft.get("status") != "OPEN":
        return error_response(409, "DRAFT_NOT_OPEN", f"Draft is already {draft.get('status')}.")

    expense_id = str(draft["expenseId"])
    comp = draft.get("computed") or {}
    amount_paid = Decimal(str(comp.get("amountPaid") or "0.00"))
    due_date = comp.get("dueDate")
    credit_days = comp.get("creditDays")
    method = str(comp.get("method") or "other")
    note = comp.get("note")

    exp_table = ddb.Table(tbls["expenses"])
    expense = exp_table.get_item(Key={"userId": user_id, "expenseId": expense_id}).get("Item")
    if not expense:
        return error_response(404, "NOT_FOUND", "Expense not found.")

    eff = effective_expense_payable_fields(expense)
    total = eff["total"]
    if amount_paid > total:
        return error_response(400, "OVERPAYMENT", "Draft paid amount exceeds bill total.")

    new_balance = (total - amount_paid).quantize(Decimal("0.01"))
    new_status = "PAID" if new_balance == Decimal("0.00") else ("PARTIAL" if amount_paid > Decimal("0") else "UNPAID")
    now = utc_now_iso()

    exp_table.update_item(
        Key={"userId": user_id, "expenseId": expense_id},
        UpdateExpression=(
            "SET paymentStatus = :ps, amountPaid = :ap, balanceDue = :bd, "
            "dueDate = :dd, creditDays = :cd, supplierKey = :sk, updatedAt = :now"
        ),
        ExpressionAttributeValues=sanitize_for_dynamodb(
            {
                ":ps": new_status,
                ":ap": str(amount_paid),
                ":bd": str(new_balance),
                ":dd": due_date if new_status != "PAID" else None,
                ":cd": int(credit_days) if credit_days is not None else None,
                ":sk": eff["supplierKey"],
                ":now": now,
            }
        ),
    )

    if amount_paid > Decimal("0.00"):
        pid = str(uuid.uuid4())
        ddb.Table(tbls["payments"]).put_item(
            Item=sanitize_for_dynamodb(
                {
                    "userId": user_id,
                    "paymentSk": f"{expense_id}#{pid}",
                    "paymentId": pid,
                    "expenseId": expense_id,
                    "supplierKey": eff["supplierKey"],
                    "amount": str(amount_paid),
                    "paidOn": ist_today().isoformat(),
                    "method": method,
                    "note": note,
                    "source": "app",
                    "idempotencyKey": f"draft:{draft_id}",
                    "createdAt": now,
                }
            )
        )

    ensure_supplier_record(tbls["suppliers"], user_id, expense.get("vendorName"), ddb_resource=ddb)
    drafts_table.update_item(
        Key={"userId": user_id, "draftId": draft_id},
        UpdateExpression="SET #s = :c, confirmedAt = :now",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":c": "CONFIRMED", ":now": now},
    )
    return json_response(
        200,
        {
            "confirmed": True,
            "expenseId": expense_id,
            "paymentStatus": new_status,
            "amountPaid": str(amount_paid),
            "balanceDue": str(new_balance),
            "dueDate": due_date if new_status != "PAID" else None,
        },
    )


def _handle_delete_draft(user_id: str, draft_id: str, *, ddb_resource: Any | None = None) -> dict[str, Any]:
    tbls = _table_names()
    ddb = ddb_resource or get_dynamodb_resource()
    drafts_table = ddb.Table(tbls["drafts"])
    draft = drafts_table.get_item(Key={"userId": user_id, "draftId": draft_id}).get("Item")
    if not draft:
        return error_response(404, "NOT_FOUND", "Draft not found.")
    drafts_table.update_item(
        Key={"userId": user_id, "draftId": draft_id},
        UpdateExpression="SET #s = :d, discardedAt = :now",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":d": "DISCARDED", ":now": utc_now_iso()},
    )
    return _ok({"discarded": True, "draftId": draft_id})


def _handle_record_payment(
    user_id: str,
    expense_id: str,
    body: dict[str, Any],
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    tbls = _table_names()
    try:
        amount = Decimal(str(body.get("amount")))
    except (InvalidOperation, TypeError, ValueError):
        return error_response(400, "INVALID_AMOUNT", "Valid numeric amount is required.")

    method = str(body.get("method") or "other").strip().lower()
    if method not in ALLOWED_PAYMENT_METHODS:
        return error_response(400, "INVALID_METHOD", f"Unsupported payment method '{method}'.")

    paid_on = str(body.get("paidOn") or ist_today().isoformat()).strip()
    note = sanitize_note(body.get("note"))
    idem = str(body.get("idempotencyKey") or "").strip() or None
    source = str(body.get("source") or "app").strip().lower()
    if source not in ("app", "telegram"):
        source = "app"

    try:
        res = record_expense_payment(
            expenses_table_name=tbls["expenses"],
            payments_table_name=tbls["payments"],
            suppliers_table_name=tbls["suppliers"],
            user_id=user_id,
            expense_id=expense_id,
            amount=amount,
            method=method,
            paid_on=paid_on,
            note=note,
            source=source,
            idempotency_key=idem,
            ddb_resource=ddb_resource,
        )
        return _ok(res)
    except PayableError as exc:
        return error_response(exc.status_code, exc.code, exc.message)


def _handle_patch_terms(
    user_id: str,
    expense_id: str,
    body: dict[str, Any],
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    tbls = _table_names()
    ddb = ddb_resource or get_dynamodb_resource()
    exp_table = ddb.Table(tbls["expenses"])
    expense = exp_table.get_item(Key={"userId": user_id, "expenseId": expense_id}).get("Item")
    if not expense:
        return error_response(404, "NOT_FOUND", "Expense not found.")

    eff = effective_expense_payable_fields(expense)
    total = eff["total"]

    if "amountPaid" in body and body["amountPaid"] is not None:
        try:
            amount_paid = Decimal(str(body["amountPaid"])).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            return error_response(400, "INVALID_AMOUNT", "Invalid amountPaid.")
        if amount_paid < Decimal("0") or amount_paid > total:
            return error_response(400, "OVERPAYMENT", "amountPaid must be between 0 and bill total.")
    elif str(body.get("paymentStatus") or "").upper() == "PAID":
        amount_paid = total
    elif str(body.get("paymentStatus") or "").upper() == "UNPAID":
        amount_paid = Decimal("0.00")
    else:
        amount_paid = eff["amountPaid"]

    balance_due = (total - amount_paid).quantize(Decimal("0.01"))
    payment_status = "PAID" if balance_due == Decimal("0.00") else ("PARTIAL" if amount_paid > Decimal("0") else "UNPAID")

    credit_days = body.get("creditDays", eff["creditDays"])
    due_date = body.get("dueDate", eff["dueDate"])
    if credit_days is not None and due_date is None and payment_status != "PAID":
        due_date = (ist_today() + timedelta(days=int(credit_days))).isoformat()
    if payment_status == "PAID":
        due_date = None

    now = utc_now_iso()
    exp_table.update_item(
        Key={"userId": user_id, "expenseId": expense_id},
        UpdateExpression=(
            "SET paymentStatus = :ps, amountPaid = :ap, balanceDue = :bd, "
            "dueDate = :dd, creditDays = :cd, supplierKey = :sk, updatedAt = :now"
        ),
        ExpressionAttributeValues=sanitize_for_dynamodb(
            {
                ":ps": payment_status,
                ":ap": str(amount_paid),
                ":bd": str(balance_due),
                ":dd": due_date,
                ":cd": int(credit_days) if credit_days is not None else None,
                ":sk": eff["supplierKey"],
                ":now": now,
            }
        ),
    )
    ensure_supplier_record(tbls["suppliers"], user_id, expense.get("vendorName"), ddb_resource=ddb)
    return json_response(
        200,
        {
            "expenseId": expense_id,
            "paymentStatus": payment_status,
            "amountPaid": str(amount_paid),
            "balanceDue": str(balance_due),
            "dueDate": due_date,
            "creditDays": credit_days,
            "supplierKey": eff["supplierKey"],
        },
    )


def lambda_handler(
    event: dict[str, Any],
    context: Any,
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    """Route handler for Payables API endpoints."""
    del context
    request_id = extract_request_id(event)
    user_id = extract_user_id(event)
    if not user_id:
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user claim.")

    method = str((event.get("requestContext") or {}).get("http", {}).get("method") or "GET").upper()
    path = str(event.get("rawPath") or event.get("path") or "")

    blocked = guard_not_deleting(user_id, method=method)
    if blocked:
        return blocked

    safe_log(logger, "INFO", "payables_api_request", extra={"requestId": request_id, "userId": user_id, "method": method})

    if method == "GET" and path.rstrip("/") == "/payables":
        return _handle_get_payables(user_id, ddb_resource=ddb_resource)

    supplier_key = _path_param(event, "supplierKey")
    if supplier_key and "/suppliers/" in path:
        if method == "GET":
            return _handle_get_supplier_ledger(user_id, supplier_key, ddb_resource=ddb_resource)
        if method == "PATCH":
            try:
                body = parse_json_body(event)
            except ValueError as exc:
                return error_response(400, "INVALID_JSON", str(exc))
            return _handle_patch_supplier(user_id, supplier_key, body, ddb_resource=ddb_resource)

    if method == "POST" and path.rstrip("/") == "/payables/parse":
        try:
            body = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))
        return _handle_post_parse_draft(user_id, body, ddb_resource=ddb_resource)

    draft_id = _path_param(event, "draftId")
    if draft_id and "/drafts/" in path:
        if method == "POST" and path.endswith("/confirm"):
            return _handle_confirm_draft(user_id, draft_id, ddb_resource=ddb_resource)
        if method == "DELETE":
            return _handle_delete_draft(user_id, draft_id, ddb_resource=ddb_resource)

    expense_id = _path_param(event, "expenseId")
    if expense_id:
        if method == "POST" and path.endswith("/payments"):
            try:
                body = parse_json_body(event)
            except ValueError as exc:
                return error_response(400, "INVALID_JSON", str(exc))
            return _handle_record_payment(user_id, expense_id, body, ddb_resource=ddb_resource)
        if method == "PATCH" and path.endswith("/terms"):
            try:
                body = parse_json_body(event)
            except ValueError as exc:
                return error_response(400, "INVALID_JSON", str(exc))
            return _handle_patch_terms(user_id, expense_id, body, ddb_resource=ddb_resource)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported route or HTTP method.")
