"""Asynchronous Lambda worker executing ExportJobs (Part A: ACCOUNTANT_PACK; Part C adds DATA_EXPORT & DATA_DELETE)."""

from __future__ import annotations

import os
import tempfile
from typing import Any

import boto3
from boto3.s3.transfer import TransferConfig

from config import (
    EXPORTS_PREFIX,
    JOB_EXPORTS_SUBPREFIX,
    get_export_jobs_table_name,
    get_export_max_receipts,
    get_export_max_zip_mb,
    get_expenses_table_name,
    get_receipts_bucket,
    get_receipts_table_name,
)
from db import (
    batch_get_expenses,
    batch_get_receipts,
    claim_export_job_execution,
    complete_export_job,
    fail_export_job,
    get_export_job,
    query_expenses_by_date_range,
    update_export_job_progress,
)
from export_workbook import filter_for_export_status
from pack_builder import ZipSizeLimitError, build_accountant_pack_zip_to_path
from utils import get_logger, utc_now_iso

logger = get_logger(__name__)


def _get_s3_client() -> Any:
    return boto3.client("s3")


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
    index_rows = query_expenses_by_date_range(expenses_table, user_id, from_date, to_date, raw=True)
    matched_rows, _, _ = filter_for_export_status(index_rows, status_filter)
    if len(matched_rows) > max_receipts:
        raise ValueError("EXPORT_LIMIT_EXCEEDED")

    expense_ids = [str(r["expenseId"]) for r in matched_rows if r.get("expenseId")]
    expenses = batch_get_expenses(expenses_table, user_id, expense_ids, raw=True)
    receipt_ids = list({str(e.get("receiptId")) for e in expenses if e.get("receiptId")})
    receipts_by_id = batch_get_receipts(receipts_table, user_id, receipt_ids) if receipt_ids else {}

    s3_client = _get_s3_client()
    safe_from = "".join(c for c in from_date if c.isalnum() or c in "-_") or "from"
    safe_to = "".join(c for c in to_date if c.isalnum() or c in "-_") or "to"
    file_name = f"accountant_pack_{safe_from}_{safe_to}.zip"
    result_key = f"{EXPORTS_PREFIX}/{user_id}/{JOB_EXPORTS_SUBPREFIX}/{job_id}/{file_name}"

    def _progress_cb(pct: int, step_text: str) -> None:
        update_export_job_progress(
            jobs_table,
            user_id,
            job_id,
            progress=pct,
            step=step_text,
            now_iso=utc_now_iso(),
        )

    with tempfile.TemporaryDirectory(dir="/tmp" if os.path.isdir("/tmp") else None) as tmp_dir:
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


def process_job(*, user_id: str, job_id: str) -> dict[str, Any]:
    """Idempotent entry point to execute one ExportJobs task by `(user_id, job_id)`."""
    jobs_table = get_export_jobs_table_name()
    job = get_export_job(jobs_table, user_id, job_id)
    if not job:
        logger.warning("Async job not found", extra={"userId": user_id, "jobId": job_id})
        return {"skipped": True, "reason": "NOT_FOUND"}

    if str(job.get("status") or "").upper() in ("DONE", "RUNNING", "FAILED"):
        logger.info(
            "Skipping non-QUEUED job for idempotency",
            extra={"userId": user_id, "jobId": job_id, "status": job.get("status")},
        )
        return {"skipped": True, "reason": f"ALREADY_{job.get('status')}"}

    claimed = claim_export_job_execution(
        jobs_table,
        user_id,
        job_id,
        now_iso=utc_now_iso(),
        step=f"Starting {job.get('type')}",
    )
    if not claimed:
        return {"skipped": True, "reason": "CLAIM_LOST"}

    job_type = str(claimed.get("type") or "").upper()
    try:
        if job_type == "ACCOUNTANT_PACK":
            _process_accountant_pack_job(user_id, job_id, claimed)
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
        logger.warning(
            "Accountant pack exceeded max ZIP size",
            extra={"userId": user_id, "jobId": job_id},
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
        logger.warning(
            "Async job failed validation",
            extra={"userId": user_id, "jobId": job_id, "errorCode": code},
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
