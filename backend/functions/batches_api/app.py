"""One-Tap Outputs API: batch sessions, CA GST pack trigger, reimbursement sheet, and exact splits."""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import unquote

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config

from analytics import ist_today
from config import EXPORT_PRESIGN_EXPIRY_SECONDS
from db import get_dynamodb_resource, increment_daily_pack_counter, sanitize_for_dynamodb
from one_tap_outputs import (
    build_batch_gst_pack_extras,
    build_reimbursement_summary,
    compute_batch_dup_key,
    compute_split_shares,
    parse_split_instruction,
    render_reimbursement_xlsx,
    summarize_batch_progress,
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

logger = get_logger(__name__)


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    clean = json.loads(
        json.dumps(
            payload,
            default=lambda o: int(o) if isinstance(o, Decimal) and o == int(o) else str(o),
        )
    )
    return json_response(200, clean)


def _path_param(event: dict[str, Any], name: str) -> str:
    val = (event.get("pathParameters") or {}).get(name)
    return unquote(str(val)).strip() if val else ""


def _s3_client():
    return boto3.client("s3", config=Config(signature_version="s3v4"))


def _presign_output_url(s3_client: Any, bucket: str, key: str, filename: str) -> str:
    return s3_client.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": bucket,
            "Key": key,
            "ResponseContentDisposition": f'attachment; filename="{filename}"',
        },
        ExpiresIn=EXPORT_PRESIGN_EXPIRY_SECONDS,
    )


def _load_batch_items(ddb: Any, table_name: str, user_id: str, batch_id: str) -> list[dict[str, Any]]:
    resp = ddb.Table(table_name).query(
        KeyConditionExpression=Key("userId").eq(user_id) & Key("itemSk").begins_with(f"{batch_id}#")
    )
    return list(resp.get("Items") or [])


def _hydrate_batch_items(
    ddb: Any,
    items: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Hydrate live receipt/expense status for each batch item."""
    rec_tbl = ddb.Table(os.environ["RECEIPTS_TABLE"])
    exp_tbl = ddb.Table(os.environ["EXPENSES_TABLE"])
    hydrated: list[dict[str, Any]] = []
    expenses: list[dict[str, Any]] = []

    for it in items:
        rid = str(it.get("receiptId") or "")
        rec = rec_tbl.get_item(Key={"userId": it["userId"], "receiptId": rid}).get("Item") or {}
        eid = str(rec.get("expenseId") or it.get("expenseId") or rid)
        exp = exp_tbl.get_item(Key={"userId": it["userId"], "expenseId": eid}).get("Item")
        if exp:
            expenses.append(exp)
        hydrated.append(
            {
                **it,
                "status": rec.get("status") or it.get("status") or "UPLOADED",
                "expenseId": exp.get("expenseId") if exp else eid,
                "expenseStatus": exp.get("status") if exp else None,
                "needsReview": (exp.get("status") == "NEEDS_REVIEW") if exp else False,
                "vendorName": (exp.get("vendorName") if exp else None) or it.get("vendorName"),
                "invoiceDate": (exp.get("invoiceDate") if exp else None) or it.get("invoiceDate"),
                "total": str(exp.get("total")) if exp and exp.get("total") is not None else it.get("total"),
            }
        )
    return hydrated, expenses


def _handle_list_batches(user_id: str, *, ddb_resource: Any | None = None) -> dict[str, Any]:
    ddb = ddb_resource or get_dynamodb_resource()
    resp = ddb.Table(os.environ["BATCHES_TABLE"]).query(
        KeyConditionExpression=Key("userId").eq(user_id)
    )
    batches = sorted(
        resp.get("Items") or [],
        key=lambda b: str(b.get("createdAt") or ""),
        reverse=True,
    )
    return _ok({"batches": batches})


def _handle_create_batch(user_id: str, body: dict[str, Any], *, ddb_resource: Any | None = None) -> dict[str, Any]:
    ddb = ddb_resource or get_dynamodb_resource()
    batch_id = str(uuid.uuid4())
    now = utc_now_iso()
    title = str(body.get("title") or f"Batch {ist_today().isoformat()}").strip()[:80]
    item = sanitize_for_dynamodb(
        {
            "userId": user_id,
            "batchId": batch_id,
            "title": title,
            "status": "OPEN",
            "source": str(body.get("source") or "app"),
            "itemCount": 0,
            "outputs": [],
            "createdAt": now,
            "updatedAt": now,
            "lastActivityEpoch": int(datetime.now(timezone.utc).timestamp()),
        }
    )
    ddb.Table(os.environ["BATCHES_TABLE"]).put_item(Item=item)
    return _ok({"batch": item})


def _handle_get_batch(
    user_id: str,
    batch_id: str,
    *,
    ddb_resource: Any | None = None,
    s3_client: Any | None = None,
) -> dict[str, Any]:
    ddb = ddb_resource or get_dynamodb_resource()
    batch = ddb.Table(os.environ["BATCHES_TABLE"]).get_item(
        Key={"userId": user_id, "batchId": batch_id}
    ).get("Item")
    if not batch:
        return error_response(404, "NOT_FOUND", "Batch not found.")

    raw_items = _load_batch_items(ddb, os.environ["BATCH_ITEMS_TABLE"], user_id, batch_id)
    hydrated, expenses = _hydrate_batch_items(ddb, raw_items)
    progress = summarize_batch_progress(hydrated)
    gst_preview = build_batch_gst_pack_extras(expenses) if expenses else None

    split_item = ddb.Table(os.environ["BATCH_SPLITS_TABLE"]).get_item(
        Key={"userId": user_id, "batchId": batch_id}
    ).get("Item")

    outputs_out: list[dict[str, Any]] = []
    bucket = os.environ.get("RECEIPTS_BUCKET", "").strip()
    s3 = s3_client or (_s3_client() if bucket else None)
    for out in batch.get("outputs") or []:
        entry = dict(out)
        if s3 and bucket and out.get("resultKey"):
            fname = str(out.get("filename") or f"{out.get('type', 'output').lower()}.bin")
            entry["downloadUrl"] = _presign_output_url(s3, bucket, str(out["resultKey"]), fname)
        outputs_out.append(entry)

    return _ok(
        {
            "batch": {**batch, "outputs": outputs_out},
            "items": hydrated,
            "progress": progress,
            "gstPreview": gst_preview,
            "split": split_item,
        }
    )


def _handle_add_items(
    user_id: str,
    batch_id: str,
    body: dict[str, Any],
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    ddb = ddb_resource or get_dynamodb_resource()
    batches_tbl = ddb.Table(os.environ["BATCHES_TABLE"])
    batch = batches_tbl.get_item(Key={"userId": user_id, "batchId": batch_id}).get("Item")
    if not batch:
        return error_response(404, "NOT_FOUND", "Batch not found.")

    receipt_ids = body.get("receiptIds") or []
    if not isinstance(receipt_ids, list) or not receipt_ids:
        return error_response(400, "INVALID_ITEMS", "receiptIds list is required.")

    max_items = int(os.environ.get("BATCH_MAX_ITEMS", "100"))
    existing = _load_batch_items(ddb, os.environ["BATCH_ITEMS_TABLE"], user_id, batch_id)
    if len(existing) + len(receipt_ids) > max_items:
        return error_response(
            400,
            "BATCH_LIMIT_EXCEEDED",
            f"Batch cannot exceed {max_items} bills.",
        )

    existing_hashes = {str(it.get("fileHash")) for it in existing if it.get("fileHash")}
    existing_rids = {str(it.get("receiptId")) for it in existing}
    rec_tbl = ddb.Table(os.environ["RECEIPTS_TABLE"])
    items_tbl = ddb.Table(os.environ["BATCH_ITEMS_TABLE"])

    added = 0
    deduped = 0
    now = utc_now_iso()

    for raw_rid in receipt_ids:
        rid = str(raw_rid or "").strip()
        if not rid or rid in existing_rids:
            deduped += 1
            continue
        rec = rec_tbl.get_item(Key={"userId": user_id, "receiptId": rid}).get("Item")
        if not rec:
            continue
        fhash = str(rec.get("contentHash") or "")
        if fhash and fhash in existing_hashes:
            deduped += 1
            continue
        if fhash:
            existing_hashes.add(fhash)
        existing_rids.add(rid)
        items_tbl.put_item(
            Item=sanitize_for_dynamodb(
                {
                    "userId": user_id,
                    "itemSk": f"{batch_id}#{rid}",
                    "batchId": batch_id,
                    "receiptId": rid,
                    "fileHash": fhash or None,
                    "status": rec.get("status") or "UPLOADED",
                    "createdAt": now,
                }
            )
        )
        added += 1

    batches_tbl.update_item(
        Key={"userId": user_id, "batchId": batch_id},
        UpdateExpression="SET itemCount = :c, updatedAt = :now, lastActivityEpoch = :ep",
        ExpressionAttributeValues={
            ":c": len(existing) + added,
            ":now": now,
            ":ep": int(datetime.now(timezone.utc).timestamp()),
        },
    )
    return _ok({"added": added, "deduped": deduped, "itemCount": len(existing) + added})


def _handle_close_batch(user_id: str, batch_id: str, *, ddb_resource: Any | None = None) -> dict[str, Any]:
    ddb = ddb_resource or get_dynamodb_resource()
    batches_tbl = ddb.Table(os.environ["BATCHES_TABLE"])
    batch = batches_tbl.get_item(Key={"userId": user_id, "batchId": batch_id}).get("Item")
    if not batch:
        return error_response(404, "NOT_FOUND", "Batch not found.")
    batches_tbl.update_item(
        Key={"userId": user_id, "batchId": batch_id},
        UpdateExpression="SET #s = :c, updatedAt = :now",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":c": "CLOSED", ":now": utc_now_iso()},
    )
    raw_items = _load_batch_items(ddb, os.environ["BATCH_ITEMS_TABLE"], user_id, batch_id)
    hydrated, _ = _hydrate_batch_items(ddb, raw_items)
    return _ok({"status": "CLOSED", "progress": summarize_batch_progress(hydrated)})


def _check_pack_rate_limit(user_id: str) -> bool:
    counters_tbl = os.environ.get("USAGE_COUNTERS_TABLE", "").strip()
    if not counters_tbl:
        return True
    max_per_day = int(os.environ.get("PACKS_PER_USER_PER_DAY", "5"))
    day_str = ist_today().isoformat()
    ttl = int((datetime.now(timezone.utc) + timedelta(days=2)).timestamp())
    return increment_daily_pack_counter(
        counters_tbl,
        user_id,
        day_str,
        max_per_day,
        ttl,
    )


def _handle_gst_pack_output(
    user_id: str,
    batch_id: str,
    *,
    ddb_resource: Any | None = None,
    lambda_client: Any | None = None,
) -> dict[str, Any]:
    ddb = ddb_resource or get_dynamodb_resource()
    batch = ddb.Table(os.environ["BATCHES_TABLE"]).get_item(
        Key={"userId": user_id, "batchId": batch_id}
    ).get("Item")
    if not batch:
        return error_response(404, "NOT_FOUND", "Batch not found.")

    if not _check_pack_rate_limit(user_id):
        return error_response(429, "RATE_LIMIT_EXCEEDED", "Daily pack limit reached. Try again tomorrow.")

    raw_items = _load_batch_items(ddb, os.environ["BATCH_ITEMS_TABLE"], user_id, batch_id)
    if not raw_items:
        return error_response(400, "EMPTY_BATCH", "Batch has no bills yet.")

    job_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    ttl = int((now + timedelta(days=7)).timestamp())
    job_item = sanitize_for_dynamodb(
        {
            "userId": user_id,
            "jobId": job_id,
            "type": "ACCOUNTANT_PACK",
            "params": {"batchId": batch_id, "status": "ALL", "includeImages": True},
            "status": "QUEUED",
            "progress": 0,
            "step": "Queued batch CA GST pack",
            "createdAt": utc_now_iso(),
            "ttl": ttl,
        }
    )
    ddb.Table(os.environ["EXPORT_JOBS_TABLE"]).put_item(Item=job_item)

    worker_name = os.environ.get("JOBS_WORKER_FUNCTION_NAME", "").strip()
    if worker_name:
        lmb = lambda_client or boto3.client("lambda")
        lmb.invoke(
            FunctionName=worker_name,
            InvocationType="Event",
            Payload=json.dumps({"userId": user_id, "jobId": job_id}).encode("utf-8"),
        )

    return _ok({"job": job_item})


def _handle_reimbursement_output(
    user_id: str,
    batch_id: str,
    body: dict[str, Any],
    *,
    ddb_resource: Any | None = None,
    s3_client: Any | None = None,
) -> dict[str, Any]:
    ddb = ddb_resource or get_dynamodb_resource()
    batches_tbl = ddb.Table(os.environ["BATCHES_TABLE"])
    batch = batches_tbl.get_item(Key={"userId": user_id, "batchId": batch_id}).get("Item")
    if not batch:
        return error_response(404, "NOT_FOUND", "Batch not found.")

    if not _check_pack_rate_limit(user_id):
        return error_response(429, "RATE_LIMIT_EXCEEDED", "Daily output limit reached. Try again tomorrow.")

    raw_items = _load_batch_items(ddb, os.environ["BATCH_ITEMS_TABLE"], user_id, batch_id)
    _hydrated, expenses = _hydrate_batch_items(ddb, raw_items)
    if not expenses:
        return error_response(400, "EMPTY_BATCH", "No processed expenses in this batch yet.")

    per_diem = None
    if body.get("perDiem") not in (None, ""):
        try:
            per_diem = Decimal(str(body["perDiem"]))
        except (InvalidOperation, ValueError):
            return error_response(400, "INVALID_PER_DIEM", "perDiem must be a valid number.")

    summary = build_reimbursement_summary(
        expenses,
        employee_name=str(body.get("employeeName") or ""),
        purpose=str(body.get("purpose") or ""),
        trip_dates=str(body.get("tripDates") or ""),
        non_reimbursable_keywords=body.get("nonReimbursableRules"),
        per_diem=per_diem,
    )
    xlsx_bytes = render_reimbursement_xlsx(summary)

    output_id = str(uuid.uuid4())
    bucket = os.environ["RECEIPTS_BUCKET"]
    filename = f"reimbursement_{batch_id[:8]}.xlsx"
    key = f"exports/{user_id}/batches/{batch_id}/{output_id}_{filename}"
    s3 = s3_client or _s3_client()
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=xlsx_bytes,
        ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    url = _presign_output_url(s3, bucket, key, filename)

    now = utc_now_iso()
    exp_iso = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat().replace("+00:00", "Z")
    existing_outputs = list(batch.get("outputs") or [])
    existing_outputs.append(
        {
            "outputId": output_id,
            "type": "REIMBURSEMENT",
            "filename": filename,
            "resultKey": key,
            "createdAt": now,
            "expiresAt": exp_iso,
        }
    )
    batches_tbl.update_item(
        Key={"userId": user_id, "batchId": batch_id},
        UpdateExpression="SET outputs = :o, updatedAt = :now",
        ExpressionAttributeValues={":o": existing_outputs, ":now": now},
    )

    return _ok({"summary": summary, "downloadUrl": url, "filename": filename, "outputId": output_id})


def _handle_split_parse(user_id: str, batch_id: str, body: dict[str, Any], *, ddb_resource: Any | None = None) -> dict[str, Any]:
    ddb = ddb_resource or get_dynamodb_resource()
    batch = ddb.Table(os.environ["BATCHES_TABLE"]).get_item(
        Key={"userId": user_id, "batchId": batch_id}
    ).get("Item")
    if not batch:
        return error_response(404, "NOT_FOUND", "Batch not found.")

    try:
        parsed = parse_split_instruction(str(body.get("text") or ""))
    except ValueError as exc:
        return error_response(400, "INVALID_SPLIT_TEXT", str(exc))
    return _ok({"draft": parsed})


def _handle_put_split(
    user_id: str,
    batch_id: str,
    body: dict[str, Any],
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    ddb = ddb_resource or get_dynamodb_resource()
    batch = ddb.Table(os.environ["BATCHES_TABLE"]).get_item(
        Key={"userId": user_id, "batchId": batch_id}
    ).get("Item")
    if not batch:
        return error_response(404, "NOT_FOUND", "Batch not found.")

    raw_items = _load_batch_items(ddb, os.environ["BATCH_ITEMS_TABLE"], user_id, batch_id)
    _hydrated, expenses = _hydrate_batch_items(ddb, raw_items)
    if not expenses:
        return error_response(400, "EMPTY_BATCH", "No processed expenses in this batch yet.")

    participants = body.get("participants") or []
    fixed_raw = body.get("fixedShares") or {}
    fixed_shares = {str(k): Decimal(str(v)) for k, v in fixed_raw.items()} if fixed_raw else None
    exclusions = body.get("exclusions") or {}
    paid_by_raw = body.get("paidBy") or {}
    paid_by = {str(k): Decimal(str(v)) for k, v in paid_by_raw.items()} if paid_by_raw else None

    try:
        result = compute_split_shares(
            expenses,
            participants,
            fixed_shares=fixed_shares,
            exclusions=exclusions,
            paid_by=paid_by,
        )
    except (ValueError, InvalidOperation) as exc:
        return error_response(400, "INVALID_SPLIT", str(exc))

    split_item = sanitize_for_dynamodb(
        {
            "userId": user_id,
            "batchId": batch_id,
            "exclusions": exclusions,
            "fixedShares": {k: str(v) for k, v in (fixed_shares or {}).items()},
            **result,
            "updatedAt": utc_now_iso(),
        }
    )
    ddb.Table(os.environ["BATCH_SPLITS_TABLE"]).put_item(Item=split_item)
    return _ok({"split": split_item})


def lambda_handler(
    event: dict[str, Any],
    context: Any,
    *,
    ddb_resource: Any | None = None,
    s3_client: Any | None = None,
    lambda_client: Any | None = None,
) -> dict[str, Any]:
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

    safe_log(logger, "INFO", "batches_api_request", extra={"requestId": request_id, "userId": user_id, "method": method})

    if method == "GET" and path.rstrip("/") == "/batches":
        return _handle_list_batches(user_id, ddb_resource=ddb_resource)
    if method == "POST" and path.rstrip("/") == "/batches":
        try:
            body = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))
        return _handle_create_batch(user_id, body, ddb_resource=ddb_resource)

    batch_id = _path_param(event, "batchId")
    if not batch_id:
        return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported route or HTTP method.")

    if method == "GET" and path.endswith(f"/{batch_id}"):
        return _handle_get_batch(user_id, batch_id, ddb_resource=ddb_resource, s3_client=s3_client)

    try:
        body = parse_json_body(event) if method in ("POST", "PUT") and (event.get("body") or "").strip() else {}
    except ValueError as exc:
        return error_response(400, "INVALID_JSON", str(exc))

    if method == "POST" and path.endswith("/items"):
        return _handle_add_items(user_id, batch_id, body, ddb_resource=ddb_resource)
    if method == "POST" and path.endswith("/close"):
        return _handle_close_batch(user_id, batch_id, ddb_resource=ddb_resource)
    if method == "POST" and path.endswith("/outputs/gst-pack"):
        return _handle_gst_pack_output(user_id, batch_id, ddb_resource=ddb_resource, lambda_client=lambda_client)
    if method == "POST" and path.endswith("/outputs/reimbursement"):
        return _handle_reimbursement_output(user_id, batch_id, body, ddb_resource=ddb_resource, s3_client=s3_client)
    if method == "POST" and path.endswith("/split/parse"):
        return _handle_split_parse(user_id, batch_id, body, ddb_resource=ddb_resource)
    if method == "PUT" and path.endswith("/split"):
        return _handle_put_split(user_id, batch_id, body, ddb_resource=ddb_resource)

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported route or HTTP method.")
