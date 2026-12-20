"""Asynchronous Lambda worker executing ExportJobs (ACCOUNTANT_PACK, DATA_EXPORT, DATA_DELETE)."""

from __future__ import annotations

import json
import os
import tempfile
import time
import zipfile
from typing import Any

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.exceptions import ClientError

from analytics import ist_now
from config import (
    EXPORTS_PREFIX,
    JOB_EXPORTS_SUBPREFIX,
    get_account_deletion_wait_seconds,
    get_cognito_user_pool_id,
    get_export_jobs_table_name,
    get_export_max_receipts,
    get_export_max_zip_mb,
    get_expenses_table_name,
    get_receipts_bucket,
    get_receipts_table_name,
)
from ca_filing_workbook import ca_period_tag
from db import (
    batch_get_expenses,
    batch_get_receipts,
    claim_export_job_execution,
    complete_export_job,
    delete_user_s3_prefix_all_versions,
    delete_user_table_items_batched,
    export_user_table_items,
    fail_export_job,
    get_dynamodb_resource,
    get_export_job,
    query_expenses_by_date_range,
    update_export_job_progress,
)
from export_workbook import filter_for_export_status
from pack_builder import ZipSizeLimitError, build_accountant_pack_zip_to_path
from user_data_registry import USER_S3_PREFIXES, get_registered_user_tables
from utils import get_logger, utc_now_iso

logger = get_logger(__name__)


def _get_s3_client() -> Any:
    return boto3.client("s3")


def _get_cognito_client() -> Any:
    return boto3.client("cognito-idp")


def _process_accountant_pack_job(user_id: str, job_id: str, job: dict[str, Any]) -> None:
    jobs_table = get_export_jobs_table_name()
    params = dict(job.get("params") or {})
    from_date = str(params.get("from") or "")
    to_date = str(params.get("to") or "")
    status_filter = str(params.get("status") or "CONFIRMED").upper()
    include_images = bool(params.get("includeImages", True))

    max_receipts = get_export_max_receipts()
    max_zip_mb = get_export_max_zip_mb()
    expenses_table = get_expenses_table_name()
    receipts_table = get_receipts_table_name()
    bucket = get_receipts_bucket()

    update_export_job_progress(
        jobs_table,
        user_id,
        job_id,
        progress=10,
        step="Loading matching expenses",
        now_iso=utc_now_iso(),
    )
    batch_id = str(params.get("batchId") or "").strip()
    if batch_id:
        batch_items_tbl = os.environ.get("BATCH_ITEMS_TABLE", "").strip()
        if not batch_items_tbl:
            raise ValueError("BATCH_ITEMS_TABLE_NOT_CONFIGURED")
        from boto3.dynamodb.conditions import Key as _DdbKey
        from db import get_dynamodb_resource as _get_ddb
        b_items = _get_ddb().Table(batch_items_tbl).query(
            KeyConditionExpression=_DdbKey("userId").eq(user_id) & _DdbKey("itemSk").begins_with(f"{batch_id}#")
        ).get("Items") or []
        receipt_ids = [str(it["receiptId"]) for it in b_items if it.get("receiptId")]
        receipts_by_id = batch_get_receipts(receipts_table, user_id, receipt_ids) if receipt_ids else {}
        expense_ids = list(
            {
                str(r.get("expenseId") or rid)
                for rid, r in receipts_by_id.items()
            }
        )
        expenses = batch_get_expenses(expenses_table, user_id, expense_ids, raw=True) if expense_ids else []
        dates = sorted(str(e.get("invoiceDate") or "")[:10] for e in expenses if e.get("invoiceDate"))
        from_date = dates[0] if dates else "batch"
        to_date = dates[-1] if dates else batch_id[:8]
    else:
        index_rows = query_expenses_by_date_range(expenses_table, user_id, from_date, to_date, raw=True)
        matched_rows, _, _ = filter_for_export_status(index_rows, status_filter)
        if len(matched_rows) > max_receipts:
            raise ValueError("EXPORT_LIMIT_EXCEEDED")

        expense_ids = [str(r["expenseId"]) for r in matched_rows if r.get("expenseId")]
        expenses = batch_get_expenses(expenses_table, user_id, expense_ids, raw=True)
        receipt_ids = list({str(e.get("receiptId")) for e in expenses if e.get("receiptId")})
        receipts_by_id = batch_get_receipts(receipts_table, user_id, receipt_ids) if receipt_ids else {}

    s3_client = _get_s3_client()
    p_tag = ca_period_tag(from_date, to_date)
    safe_tag = "".join(c for c in p_tag if c.isalnum() or c in "-_") or "period"
    file_name = f"CA_Pack_batch_{batch_id[:8]}.zip" if batch_id else f"CA_Pack_{safe_tag}.zip"
    result_key = f"{EXPORTS_PREFIX}/{user_id}/{JOB_EXPORTS_SUBPREFIX}/{job_id}/{file_name}"

    setup_info: dict[str, Any] = {}
    prefs_tbl = os.environ.get("USER_PREFS_TABLE", "").strip()
    if prefs_tbl:
        try:
            pref_item = get_dynamodb_resource().Table(prefs_tbl).get_item(Key={"userId": user_id}).get("Item") or {}
            setup_info = {
                "shopName": pref_item.get("shopName") or pref_item.get("businessName") or "",
                "gstin": pref_item.get("gstin") or "",
            }
        except Exception:
            setup_info = {}

    def _progress_cb(pct: int, step_text: str) -> None:
        update_export_job_progress(
            jobs_table,
            user_id,
            job_id,
            progress=pct,
            step=step_text,
            now_iso=utc_now_iso(),
        )

    with tempfile.TemporaryDirectory() as tmp_dir:
        zip_path = os.path.join(tmp_dir, file_name)
        meta = build_accountant_pack_zip_to_path(
            output_zip_path=zip_path,
            user_id=user_id,
            expenses=expenses,
            receipts_by_id=receipts_by_id,
            bucket=bucket,
            s3_client=s3_client,
            from_date=from_date,
            to_date=to_date,
            status_filter=status_filter,
            include_images=include_images,
            max_zip_mb=max_zip_mb,
            progress_cb=_progress_cb,
            setup_info=setup_info,
        )

        update_export_job_progress(
            jobs_table,
            user_id,
            job_id,
            progress=92,
            step="Uploading archive to S3",
            now_iso=utc_now_iso(),
        )
        transfer_cfg = TransferConfig(
            multipart_threshold=8 * 1024 * 1024,
            multipart_chunksize=8 * 1024 * 1024,
            max_concurrency=2,
            use_threads=False,
        )
        s3_client.upload_file(
            zip_path,
            bucket,
            result_key,
            ExtraArgs={
                "ContentType": "application/zip",
                "Tagging": "job-export=true",
            },
            Config=transfer_cfg,
        )

    complete_export_job(
        jobs_table,
        user_id,
        job_id,
        now_iso=utc_now_iso(),
        step="Accountant Pack ready",
        result_key=result_key,
        result_file_name=file_name,
        counts=meta,
    )


def _process_data_export_job(user_id: str, job_id: str) -> None:
    """Export all user-owned registered DynamoDB tables (JSON, Decimals as strings) + original uploads into a ZIP."""
    jobs_table = get_export_jobs_table_name()
    bucket = get_receipts_bucket()
    s3_client = _get_s3_client()
    registered = get_registered_user_tables(for_export=True)

    file_name = f"receipt_agent_my_data_{ist_now().strftime('%Y%m%d')}.zip"
    result_key = f"{EXPORTS_PREFIX}/{user_id}/{JOB_EXPORTS_SUBPREFIX}/{job_id}/{file_name}"
    table_counts: dict[str, int] = {}
    uploaded_files_count = 0

    with tempfile.TemporaryDirectory() as tmp_dir:
        zip_path = os.path.join(tmp_dir, file_name)
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            total_tbls = max(1, len(registered))
            for idx, entry in enumerate(registered, start=1):
                logical = str(entry["logicalName"])
                rows = export_user_table_items(
                    entry["tableName"],
                    user_id,
                    sort_key_name=str(entry.get("sk") or ""),
                )
                table_counts[logical] = len(rows)
                json_bytes = json.dumps(rows, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
                zf.writestr(f"tables/{logical}.json", json_bytes)
                pct = 10 + int(45 * idx / total_tbls)
                update_export_job_progress(
                    jobs_table,
                    user_id,
                    job_id,
                    progress=pct,
                    step=f"Exported table {logical}",
                    now_iso=utc_now_iso(),
                )

            update_export_job_progress(
                jobs_table,
                user_id,
                job_id,
                progress=65,
                step="Packaging original uploaded receipt files",
                now_iso=utc_now_iso(),
            )
            prefix = f"uploads/{user_id}/"
            paginator = s3_client.get_paginator("list_objects_v2")
            keys: list[str] = []
            for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    if obj.get("Key"):
                        keys.append(str(obj["Key"]))
            keys.sort()

            for k_idx, s3_key in enumerate(keys):
                rel = s3_key[len(prefix) :].lstrip("/")
                if not rel or ".." in rel:
                    continue
                local_tmp = os.path.join(tmp_dir, f"orig_{k_idx}.bin")
                try:
                    resp = s3_client.get_object(Bucket=bucket, Key=s3_key)
                    body = resp["Body"]
                    with open(local_tmp, "wb") as fh:
                        while True:
                            chunk = body.read(256 * 1024)
                            if not chunk:
                                break
                            fh.write(chunk)
                    zf.write(local_tmp, arcname=f"uploads/{rel}")
                    uploaded_files_count += 1
                finally:
                    if os.path.exists(local_tmp):
                        os.remove(local_tmp)

            readme_lines = [
                "RECEIPT AGENT - PERSONAL DATA EXPORT",
                "====================================",
                f"Generated At (IST): {ist_now().strftime('%Y-%m-%d %H:%M:%S IST')}",
                f"Original Files    : {uploaded_files_count}",
                "",
                "EXPORTED TABLES (JSON, Decimals encoded as strings):",
                *[f"- {k}: {table_counts[k]} row(s)" for k in sorted(table_counts)],
                "",
                "Note: Internal rate-limit counters, deduplication hashes, and secrets are excluded.",
                "",
            ]
            zf.writestr("README.txt", "\n".join(readme_lines).encode("utf-8"))

        update_export_job_progress(
            jobs_table,
            user_id,
            job_id,
            progress=92,
            step="Uploading personal data archive to S3",
            now_iso=utc_now_iso(),
        )
        transfer_cfg = TransferConfig(
            multipart_threshold=8 * 1024 * 1024,
            multipart_chunksize=8 * 1024 * 1024,
            max_concurrency=2,
            use_threads=False,
        )
        s3_client.upload_file(
            zip_path,
            bucket,
            result_key,
            ExtraArgs={
                "ContentType": "application/zip",
                "Tagging": "job-export=true",
            },
            Config=transfer_cfg,
        )

    complete_export_job(
        jobs_table,
        user_id,
        job_id,
        now_iso=utc_now_iso(),
        step="Personal data export ready",
        result_key=result_key,
        result_file_name=file_name,
        counts={**table_counts, "uploadedFiles": uploaded_files_count},
    )


def _process_data_delete_job(
    user_id: str,
    job_id: str,
    job: dict[str, Any],
    *,
    sleep_fn: Any = time.sleep,
) -> None:
    """
    Resumable, idempotent account deletion:
    1. Delete all registered tables (except UserPrefs lock & active ExportJobs row) with progress checkpoints
    2. Delete all user S3 objects + versions under uploads/, processed/, vault/, exports/
    3. Wait 90s verification window and run second verification pass for late pipeline writes, then delete UserPrefs
    4. Optionally perform global sign-out + AdminDeleteUser in Cognito
    """
    jobs_table = get_export_jobs_table_name()
    bucket = get_receipts_bucket()
    s3_client = _get_s3_client()
    params = dict(job.get("params") or {})
    delete_account = bool(params.get("deleteAccount", False))

    registered = get_registered_user_tables(for_export=False)
    completed_tables = set(str(t) for t in (job.get("completedTables") or []))
    table_counts: dict[str, int] = {
        str(k): int(v) for k, v in (job.get("tableCounts") or {}).items()
    }

    pass1_tables = [e for e in registered if not bool(e.get("deferToFinalPass"))]
    total_steps = max(1, len(pass1_tables))

    for idx, entry in enumerate(pass1_tables, start=1):
        logical = str(entry["logicalName"])
        if logical in completed_tables:
            continue
        deleted = delete_user_table_items_batched(
            entry["tableName"],
            user_id,
            sort_key_name=str(entry.get("sk") or ""),
            exclude_sk_value=job_id if bool(entry.get("excludeActiveJob")) else None,
        )
        table_counts[logical] = table_counts.get(logical, 0) + deleted
        completed_tables.add(logical)
        pct = 10 + int(45 * idx / total_steps)
        update_export_job_progress(
            jobs_table,
            user_id,
            job_id,
            progress=pct,
            step=f"Removed records from {logical}",
            now_iso=utc_now_iso(),
            extra_attrs={
                "completedTables": sorted(completed_tables),
                "tableCounts": table_counts,
            },
        )

    update_export_job_progress(
        jobs_table,
        user_id,
        job_id,
        progress=60,
        step="Deleting stored files and vault copies from S3",
        now_iso=utc_now_iso(),
    )
    s3_deleted = 0
    for prefix_root in USER_S3_PREFIXES:
        s3_deleted += delete_user_s3_prefix_all_versions(
            s3_client,
            bucket,
            f"{prefix_root}/{user_id}/",
        )
    table_counts["S3Objects"] = table_counts.get("S3Objects", 0) + s3_deleted

    wait_seconds = get_account_deletion_wait_seconds()
    update_export_job_progress(
        jobs_table,
        user_id,
        job_id,
        progress=75,
        step=f"Waiting {wait_seconds}s before verification cleanup pass",
        now_iso=utc_now_iso(),
    )
    if wait_seconds > 0:
        sleep_fn(wait_seconds)

    update_export_job_progress(
        jobs_table,
        user_id,
        job_id,
        progress=85,
        step="Running second verification cleanup pass",
        now_iso=utc_now_iso(),
    )
    # Verification pass cleans any late writes from in-flight pipeline runs, then removes UserPrefs
    for entry in registered:
        logical = str(entry["logicalName"])
        deleted_pass2 = delete_user_table_items_batched(
            entry["tableName"],
            user_id,
            sort_key_name=str(entry.get("sk") or ""),
            exclude_sk_value=job_id if bool(entry.get("excludeActiveJob")) else None,
        )
        table_counts[logical] = table_counts.get(logical, 0) + deleted_pass2

    for prefix_root in USER_S3_PREFIXES:
        table_counts["S3Objects"] += delete_user_s3_prefix_all_versions(
            s3_client,
            bucket,
            f"{prefix_root}/{user_id}/",
        )

    if delete_account:
        pool_id = get_cognito_user_pool_id()
        if not pool_id:
            raise RuntimeError("COGNITO_USER_POOL_ID_NOT_CONFIGURED")
        update_export_job_progress(
            jobs_table,
            user_id,
            job_id,
            progress=95,
            step="Signing out sessions and deleting Cognito account",
            now_iso=utc_now_iso(),
        )
        cog = _get_cognito_client()
        try:
            cog.admin_user_global_sign_out(UserPoolId=pool_id, Username=user_id)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "UserNotFoundException":
                raise
        try:
            cog.admin_delete_user(UserPoolId=pool_id, Username=user_id)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "UserNotFoundException":
                raise
        table_counts["CognitoAccountDeleted"] = 1

    complete_export_job(
        jobs_table,
        user_id,
        job_id,
        now_iso=utc_now_iso(),
        step="Account data deletion completed",
        counts=table_counts,
    )


def process_job(
    *,
    user_id: str,
    job_id: str,
    sleep_fn: Any = time.sleep,
) -> dict[str, Any]:
    """Idempotent & resumable entry point to execute one ExportJobs task by `(user_id, job_id)`."""
    jobs_table = get_export_jobs_table_name()
    job = get_export_job(jobs_table, user_id, job_id)
    if not job:
        logger.warning("Async job not found", extra={"userId": user_id, "jobId": job_id})
        return {"skipped": True, "reason": "NOT_FOUND"}

    cur_status = str(job.get("status") or "").upper()
    job_type = str(job.get("type") or "").upper()

    if cur_status == "DONE":
        return {"skipped": True, "reason": "ALREADY_DONE"}

    if cur_status == "QUEUED":
        claimed = claim_export_job_execution(
            jobs_table,
            user_id,
            job_id,
            now_iso=utc_now_iso(),
            step=f"Starting {job_type}",
        )
        if not claimed:
            return {"skipped": True, "reason": "CLAIM_LOST"}
    elif cur_status == "FAILED" and job_type == "DATA_DELETE":
        # Resumable DATA_DELETE recovery path from per-table checkpoint
        claimed = update_export_job_progress(
            jobs_table,
            user_id,
            job_id,
            progress=int(job.get("progress") or 10),
            step="Resuming data deletion",
            now_iso=utc_now_iso(),
        )
        if claimed:
            claimed = get_export_job(jobs_table, user_id, job_id)
            from db import get_dynamodb_resource

            get_dynamodb_resource().Table(jobs_table).update_item(
                Key={"userId": user_id, "jobId": job_id},
                UpdateExpression="SET #st = :r, errorCode = :none",
                ExpressionAttributeNames={"#st": "status"},
                ExpressionAttributeValues={":r": "RUNNING", ":none": None},
            )
            claimed["status"] = "RUNNING"
    else:
        logger.info(
            "Skipping non-QUEUED job for idempotency",
            extra={"userId": user_id, "jobId": job_id, "status": cur_status},
        )
        return {"skipped": True, "reason": f"ALREADY_{cur_status}"}

    try:
        if job_type == "ACCOUNTANT_PACK":
            _process_accountant_pack_job(user_id, job_id, claimed or job)
        elif job_type == "DATA_EXPORT":
            _process_data_export_job(user_id, job_id)
        elif job_type == "DATA_DELETE":
            _process_data_delete_job(user_id, job_id, claimed or job, sleep_fn=sleep_fn)
        else:
            raise ValueError("UNSUPPORTED_JOB_TYPE")

        logger.info(
            "Completed async job",
            extra={"userId": user_id, "jobId": job_id, "jobType": job_type},
        )
        return {"ok": True, "jobId": job_id, "status": "DONE"}
    except ZipSizeLimitError:
        fail_export_job(
            jobs_table,
            user_id,
            job_id,
            error_code="ZIP_SIZE_LIMIT_EXCEEDED",
            step="Archive exceeded maximum ZIP size limit",
            now_iso=utc_now_iso(),
        )
        return {"ok": False, "errorCode": "ZIP_SIZE_LIMIT_EXCEEDED"}
    except ValueError as exc:
        code = str(exc) if str(exc).isupper() else "INVALID_JOB_PARAMS"
        fail_export_job(
            jobs_table,
            user_id,
            job_id,
            error_code=code,
            step="Job failed validation",
            now_iso=utc_now_iso(),
        )
        return {"ok": False, "errorCode": code}
    except Exception as exc:
        code = type(exc).__name__
        fail_export_job(
            jobs_table,
            user_id,
            job_id,
            error_code=code,
            step="Job failed unexpectedly",
            now_iso=utc_now_iso(),
        )
        logger.exception(
            "Async job failed",
            extra={"userId": user_id, "jobId": job_id, "errorCode": code},
        )
        return {"ok": False, "errorCode": code}


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Handle asynchronous Event invoke `{userId, jobId}`."""
    user_id = str((event or {}).get("userId") or "").strip()
    job_id = str((event or {}).get("jobId") or "").strip()
    if not user_id or not job_id:
        logger.warning("Jobs worker invoked without userId/jobId")
        return {"skipped": True, "reason": "MISSING_IDS"}
    return process_job(user_id=user_id, job_id=job_id)
