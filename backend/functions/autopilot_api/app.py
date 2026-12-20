"""Autopilot API: settings, opt-in, activity feed, one-tap undo, and Needs-Your-Attention inbox."""

from __future__ import annotations

import os
from collections import defaultdict
from typing import Any
from urllib.parse import unquote

from datetime import datetime, timedelta, timezone

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from analytics import ist_today
from autopilot_policy import (
    build_audit_record,
    compute_autopilot_metrics,
    compute_vendor_stats_from_history,
    default_autopilot_settings,
    evaluate_auto_approve,
    normalize_autopilot_settings,
    validate_autopilot_settings_update,
)
from db import get_dynamodb_resource, increment_daily_pack_counter, query_user_expenses_capped, sanitize_for_dynamodb, serialize_dynamodb_item
from validation import validate_expense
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


def _ok(payload: dict[str, Any], status_code: int = 200) -> dict[str, Any]:
    return json_response(status_code, serialize_dynamodb_item(payload))


def _get_user_prefs_item(ddb: Any, user_id: str) -> dict[str, Any]:
    tbl = os.environ.get("USER_PREFS_TABLE", "").strip()
    if not tbl:
        return {}
    return ddb.Table(tbl).get_item(Key={"userId": user_id}).get("Item") or {}


def _save_autopilot_settings(ddb: Any, user_id: str, settings: dict[str, Any], *, dismissed_onboarding: bool = True) -> None:
    tbl = os.environ.get("USER_PREFS_TABLE", "").strip()
    if not tbl:
        return
    ddb.Table(tbl).update_item(
        Key={"userId": user_id},
        UpdateExpression="SET autopilotSettings = :s, autopilotOnboardingSeen = :seen, updatedAt = :now",
        ExpressionAttributeValues={
            ":s": sanitize_for_dynamodb(settings),
            ":seen": bool(dismissed_onboarding),
            ":now": utc_now_iso(),
        },
    )


def _query_audit_items(ddb: Any, user_id: str, limit: int = 100) -> list[dict[str, Any]]:
    tbl = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
    if not tbl:
        return []
    resp = ddb.Table(tbl).query(
        KeyConditionExpression=Key("userId").eq(user_id),
        ScanIndexForward=False,
        Limit=limit,
    )
    return [serialize_dynamodb_item(it) for it in (resp.get("Items") or [])]


def _undo_audit_record(ddb: Any, user_id: str, audit_id: str) -> dict[str, Any]:
    audit_tbl = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
    if not audit_tbl:
        return error_response(500, "CONFIG_ERROR", "Autopilot audit table not configured.")
    table = ddb.Table(audit_tbl)
    rec = table.get_item(Key={"userId": user_id, "auditId": audit_id}).get("Item")
    if not rec:
        return error_response(404, "NOT_FOUND", "Audit record not found.")
    if rec.get("undone"):
        return error_response(409, "ALREADY_UNDONE", "This action has already been undone.")

    target_table = str(rec.get("targetTable") or "")
    target_key = rec.get("targetKey") or {}
    before = rec.get("before") or {}

    if target_table and target_key and str(target_key.get("userId") or "") == user_id:
        tgt = ddb.Table(target_table)
        if before.get("_deleted"):
            tgt.delete_item(Key=target_key)
        elif before:
            expr_parts: list[str] = []
            names: dict[str, str] = {}
            values: dict[str, Any] = {}
            for idx, (k, v) in enumerate(before.items()):
                if k in target_key:
                    continue
                nk = f"#k{idx}"
                nv = f":v{idx}"
                names[nk] = k
                values[nv] = sanitize_for_dynamodb(v)
                expr_parts.append(f"{nk} = {nv}")
            if expr_parts:
                tgt.update_item(
                    Key=target_key,
                    UpdateExpression="SET " + ", ".join(expr_parts),
                    ExpressionAttributeNames=names,
                    ExpressionAttributeValues=values,
                )

    table.update_item(
        Key={"userId": user_id, "auditId": audit_id},
        UpdateExpression="SET undone = :u, undoneAt = :now",
        ExpressionAttributeValues={":u": True, ":now": utc_now_iso()},
    )
    return _ok({"undone": True, "auditId": audit_id})


def lambda_handler(
    event: dict[str, Any],
    context: Any,
    *,
    ddb_resource: Any | None = None,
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

    ddb = ddb_resource or get_dynamodb_resource()
    safe_log(logger, "INFO", "autopilot_api_request", extra={"requestId": request_id, "userId": user_id, "method": method})

    if method == "GET" and path.endswith("/autopilot/settings"):
        pref = _get_user_prefs_item(ddb, user_id)
        settings = normalize_autopilot_settings(pref.get("autopilotSettings"))
        onboarding_seen = bool(pref.get("autopilotOnboardingSeen", False))
        audits = _query_audit_items(ddb, user_id, limit=100)
        exps, _ = query_user_expenses_capped(os.environ["EXPENSES_TABLE"], user_id, max_scan=500)
        visible_exps = [e for e in exps if not e.get("hidden")]
        needs_review_cnt = sum(1 for e in visible_exps if e.get("status") == "NEEDS_REVIEW")
        metrics = compute_autopilot_metrics(audits, len(visible_exps), needs_review_cnt)
        return _ok({
            "settings": settings,
            "onboardingSeen": onboarding_seen,
            "metrics": metrics,
        })

    if method == "PUT" and path.endswith("/autopilot/settings"):
        try:
            body = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))
        pref = _get_user_prefs_item(ddb, user_id)
        current = normalize_autopilot_settings(pref.get("autopilotSettings"))
        try:
            updated = validate_autopilot_settings_update(body, current)
        except ValueError as exc:
            return error_response(400, "INVALID_SETTINGS", str(exc))
        _save_autopilot_settings(ddb, user_id, updated, dismissed_onboarding=True)
        # Audit accountType / limit changes
        changed_fields = {
            k: (current.get(k), updated.get(k))
            for k in ("accountType", "safetyLimitInr", "firstTimeVendorLimitInr")
            if current.get(k) != updated.get(k)
        }
        if changed_fields and os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip():
            rec = build_audit_record(
                user_id,
                what="SETTINGS_CHANGE",
                why="Updated Autopilot account type or safety limits",
                before={k: v[0] for k, v in changed_fields.items()},
                after={k: v[1] for k, v in changed_fields.items()},
                target_table=os.environ.get("USER_PREFS_TABLE", ""),
                target_key={"userId": user_id},
            )
            ddb.Table(os.environ["AUTOPILOT_AUDIT_TABLE"]).put_item(Item=sanitize_for_dynamodb(rec))
        return _ok({"settings": updated})

    if method == "POST" and path.endswith("/autopilot/opt-in"):
        try:
            body = parse_json_body(event) if (event.get("body") or "").strip() else {}
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))
        enable = bool(body.get("enable", True))
        acct = str(body.get("accountType") or "PERSONAL").upper()
        if acct not in ("PERSONAL", "BUSINESS"):
            return error_response(400, "INVALID_ACCOUNT_TYPE", "accountType must be PERSONAL or BUSINESS.")
        settings = default_autopilot_settings(opted_in=enable, account_type=acct, account_type_set=True)
        _save_autopilot_settings(ddb, user_id, settings, dismissed_onboarding=True)
        return _ok({"settings": settings, "onboardingSeen": True})

    if method == "GET" and path.endswith("/autopilot/activity"):
        audits = _query_audit_items(ddb, user_id, limit=100)
        exps, _ = query_user_expenses_capped(os.environ["EXPENSES_TABLE"], user_id, max_scan=500)
        visible_exps = [e for e in exps if not e.get("hidden")]
        needs_review_cnt = sum(1 for e in visible_exps if e.get("status") == "NEEDS_REVIEW")
        metrics = compute_autopilot_metrics(audits, len(visible_exps), needs_review_cnt)
        return _ok({"items": audits, "metrics": metrics})

    if method == "POST" and "/autopilot/undo/" in path:
        raw_id = str((event.get("pathParameters") or {}).get("auditId") or "").strip()
        audit_id = unquote(raw_id) if raw_id else unquote(path.split("/autopilot/undo/", 1)[1].strip("/"))
        if not audit_id:
            return error_response(400, "MISSING_AUDIT_ID", "auditId is required.")
        return _undo_audit_record(ddb, user_id, audit_id)

    if method == "GET" and path.endswith("/autopilot/attention"):
        exps, _ = query_user_expenses_capped(os.environ["EXPENSES_TABLE"], user_id, max_scan=500)
        attention_items: list[dict[str, Any]] = []
        groups: dict[str, list[str]] = defaultdict(list)
        for e in exps:
            if e.get("hidden") or e.get("status") != "NEEDS_REVIEW":
                continue
            reason = str(
                e.get("autopilotReason")
                or ((e.get("issues") or [{}])[0].get("message") if isinstance(e.get("issues"), list) and e.get("issues") else "")
                or "Needs review"
            )
            item = {
                "expenseId": e.get("expenseId"),
                "vendorName": e.get("vendorName") or "Unknown vendor",
                "invoiceDate": e.get("invoiceDate"),
                "total": str(e.get("total")) if e.get("total") is not None else None,
                "currency": e.get("currency") or "INR",
                "category": e.get("category") or "Other",
                "reason": reason,
                "reasons": e.get("autopilotReasons") or [{"code": "NEEDS_REVIEW", "humanSentence": reason}],
            }
            attention_items.append(item)
            groups[reason].append(str(e.get("expenseId")))
        pref = _get_user_prefs_item(ddb, user_id)
        ap_settings = normalize_autopilot_settings(pref.get("autopilotSettings"))
        grouped = [
            {"reason": r, "count": len(ids), "expenseIds": ids}
            for r, ids in sorted(groups.items(), key=lambda kv: -len(kv[1]))
        ]
        return _ok({
            "items": attention_items,
            "groups": grouped,
            "total": len(attention_items),
            "activeLimits": {
                "accountType": ap_settings["accountType"],
                "safetyLimitInr": ap_settings["safetyLimitInr"],
                "firstTimeVendorLimitInr": ap_settings["firstTimeVendorLimitInr"],
            },
        })

    if method == "POST" and path.endswith("/autopilot/attention/bulk"):
        try:
            body = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))
        ids = body.get("expenseIds") or []
        action = str(body.get("action") or "confirm").lower()
        if not isinstance(ids, list) or len(ids) > 50 or action not in ("confirm", "dismiss"):
            return error_response(400, "INVALID_REQUEST", "Provide up to 50 expenseIds and action confirm|dismiss.")
        exp_tbl = ddb.Table(os.environ["EXPENSES_TABLE"])
        updated_ids: list[str] = []
        new_status = "CONFIRMED" if action == "confirm" else "VALIDATED"
        for eid in ids:
            res = exp_tbl.get_item(Key={"userId": user_id, "expenseId": str(eid)}).get("Item")
            if not res:
                continue
            exp_tbl.update_item(
                Key={"userId": user_id, "expenseId": str(eid)},
                UpdateExpression="SET #st = :st, needsReview = :nr, updatedAt = :now",
                ExpressionAttributeNames={"#st": "status"},
                ExpressionAttributeValues={":st": new_status, ":nr": False, ":now": utc_now_iso()},
            )
            updated_ids.append(str(eid))
        return _ok({"updated": len(updated_ids), "expenseIds": updated_ids, "action": action})

    if method == "POST" and path.endswith("/autopilot/re-evaluate"):
        try:
            body = parse_json_body(event) if (event.get("body") or "").strip() else {}
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))
        dry_run = bool(body.get("dryRun", True))

        # Rate-limit live re-evaluation runs (max 20/day when UsageCountersTable is configured)
        counters_tbl = os.environ.get("USAGE_COUNTERS_TABLE", "").strip()
        if not dry_run and counters_tbl:
            ttl_ep = int((datetime.now(timezone.utc) + timedelta(days=2)).timestamp())
            allowed = increment_daily_pack_counter(counters_tbl, user_id, f"REEVAL#{ist_today().isoformat()}", 20, ttl_ep)
            if not allowed:
                return error_response(429, "RATE_LIMIT_EXCEEDED", "Daily re-evaluation limit reached.")

        pref = _get_user_prefs_item(ddb, user_id)
        settings = normalize_autopilot_settings(pref.get("autopilotSettings"))
        if not settings["autopilotEnabled"] or settings["level"] == "OFF":
            return _ok({"dryRun": dry_run, "checked": 0, "wouldApprove": 0, "applied": 0, "items": [], "message": "Autopilot is paused."})

        exps, _ = query_user_expenses_capped(os.environ["EXPENSES_TABLE"], user_id, max_scan=500)
        confirmed_by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for e in exps:
            if e.get("status") == "CONFIRMED" and not e.get("hidden") and e.get("vendorKey"):
                confirmed_by_vendor[str(e["vendorKey"])].append(e)

        waiting = [e for e in exps if not e.get("hidden") and e.get("status") == "NEEDS_REVIEW"]
        qualifying: list[dict[str, Any]] = []
        exp_tbl = ddb.Table(os.environ["EXPENSES_TABLE"])
        audit_tbl_name = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
        applied = 0

        for e in waiting:
            if str(e.get("documentType") or "INVOICE") != "INVOICE":
                continue
            vk = str(e.get("vendorKey") or "")
            v_stats = compute_vendor_stats_from_history(confirmed_by_vendor.get(vk, []))
            decision = evaluate_auto_approve(e, settings=settings, vendor_stats=v_stats)
            if not decision["approved"]:
                continue

            eid = str(e["expenseId"])
            qualifying.append({
                "expenseId": eid,
                "vendorName": e.get("vendorName") or "Unknown vendor",
                "total": str(e.get("total") or "0"),
                "reason": decision["reason"],
            })
            if not dry_run:
                before_snap = {
                    "status": e.get("status", "NEEDS_REVIEW"),
                    "needsReview": bool(e.get("needsReview", True)),
                    "autopilotApproved": bool(e.get("autopilotApproved", False)),
                }
                ap_dec = {
                    "approved": True,
                    "rule": decision["rule"],
                    "failingCodes": [],
                    "reason": decision["reason"],
                }
                exp_tbl.update_item(
                    Key={"userId": user_id, "expenseId": eid},
                    UpdateExpression="SET #st = :st, needsReview = :nr, autopilotApproved = :aa, autopilotReason = :ar, autopilotDecision = :ad, gstinWarning = :gw, gstinIssueCode = :gc, updatedAt = :now",
                    ExpressionAttributeNames={"#st": "status"},
                    ExpressionAttributeValues=sanitize_for_dynamodb({
                        ":st": "CONFIRMED",
                        ":nr": False,
                        ":aa": True,
                        ":ar": decision["reason"],
                        ":ad": ap_dec,
                        ":gw": decision.get("gstinWarning"),
                        ":gc": decision.get("gstinIssueCode"),
                        ":now": utc_now_iso(),
                    }),
                )
                if audit_tbl_name:
                    rec = build_audit_record(
                        user_id,
                        what="AUTO_APPROVE",
                        why=decision["reason"],
                        before=before_snap,
                        after={"status": "CONFIRMED", "needsReview": False, "autopilotApproved": True},
                        target_table=os.environ["EXPENSES_TABLE"],
                        target_key={"userId": user_id, "expenseId": eid},
                        expense_id=eid,
                        audit_id=f"RE_EVALUATE#{eid}",
                    )
                    try:
                        ddb.Table(audit_tbl_name).put_item(
                            Item=sanitize_for_dynamodb(rec),
                            ConditionExpression="attribute_not_exists(auditId)",
                        )
                    except ClientError:
                        pass
                applied += 1

        return _ok({
            "dryRun": dry_run,
            "checked": len(waiting),
            "wouldApprove": len(qualifying),
            "applied": applied,
            "items": qualifying,
        })

    if method == "POST" and "/autopilot/verify-gstin/" in path:
        raw_eid = str((event.get("pathParameters") or {}).get("expenseId") or "").strip()
        eid = unquote(raw_eid) if raw_eid else unquote(path.split("/autopilot/verify-gstin/", 1)[1].strip("/"))
        if not eid:
            return error_response(400, "MISSING_EXPENSE_ID", "expenseId is required.")
        exp_tbl = ddb.Table(os.environ["EXPENSES_TABLE"])
        exp = exp_tbl.get_item(Key={"userId": user_id, "expenseId": eid}).get("Item")
        if not exp:
            return error_response(404, "NOT_FOUND", "Expense not found.")
        before_snap = {
            "gstinVerified": bool(exp.get("gstinVerified", False)),
            "gstinWarning": exp.get("gstinWarning"),
            "gstinIssueCode": exp.get("gstinIssueCode"),
            "taxVerified": bool(exp.get("taxVerified", False)),
            "taxBreakupWarning": exp.get("taxBreakupWarning"),
            "taxBreakupIssueCode": exp.get("taxBreakupIssueCode"),
        }
        exp_tbl.update_item(
            Key={"userId": user_id, "expenseId": eid},
            UpdateExpression=(
                "SET gstinVerified = :gv, gstinWarning = :gw, gstinIssueCode = :gc, "
                "taxVerified = :tv, taxBreakupWarning = :tw, taxBreakupIssueCode = :tc, updatedAt = :now"
            ),
            ExpressionAttributeValues=sanitize_for_dynamodb({
                ":gv": True,
                ":gw": None,
                ":gc": None,
                ":tv": True,
                ":tw": None,
                ":tc": None,
                ":now": utc_now_iso(),
            }),
        )
        audit_id = None
        audit_tbl_name = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
        if audit_tbl_name:
            rec = build_audit_record(
                user_id,
                what="VERIFY_GSTIN",
                why=f"Marked GSTIN/tax breakup {exp.get('gstin') or ''} as verified by user",
                before=before_snap,
                after={
                    "gstinVerified": True,
                    "gstinWarning": None,
                    "gstinIssueCode": None,
                    "taxVerified": True,
                    "taxBreakupWarning": None,
                    "taxBreakupIssueCode": None,
                },
                target_table=os.environ["EXPENSES_TABLE"],
                target_key={"userId": user_id, "expenseId": eid},
                expense_id=eid,
            )
            audit_id = rec["auditId"]
            ddb.Table(audit_tbl_name).put_item(Item=sanitize_for_dynamodb(rec))
        return _ok({"verified": True, "expenseId": eid, "auditId": audit_id})

    if method == "POST" and "/autopilot/re-check/" in path:
        raw_eid = str((event.get("pathParameters") or {}).get("expenseId") or "").strip()
        eid = unquote(raw_eid) if raw_eid else unquote(path.split("/autopilot/re-check/", 1)[1].strip("/"))
        if not eid:
            return error_response(400, "MISSING_EXPENSE_ID", "expenseId is required.")
        exp_tbl = ddb.Table(os.environ["EXPENSES_TABLE"])
        exp = exp_tbl.get_item(Key={"userId": user_id, "expenseId": eid}).get("Item")
        if not exp:
            return error_response(404, "NOT_FOUND", "Expense not found.")

        pref = _get_user_prefs_item(ddb, user_id)
        ap_settings = normalize_autopilot_settings(pref.get("autopilotSettings"))
        all_exps, _ = query_user_expenses_capped(os.environ["EXPENSES_TABLE"], user_id, max_scan=500)

        vkey = str(exp.get("vendorKey") or "").strip()
        confirmed_for_vendor = [
            h for h in all_exps
            if h.get("expenseId") != eid
            and h.get("status") == "CONFIRMED"
            and (not vkey or str(h.get("vendorKey") or "").strip() == vkey)
        ] if vkey else []
        v_stats = compute_vendor_stats_from_history(confirmed_for_vendor)

        validation_out = validate_expense(exp)
        new_issues = list(validation_out.get("issues") or [])
        dup_flagged = any(
            isinstance(i, dict) and i.get("code") == "DUPLICATE_SUSPECTED"
            for i in (exp.get("issues") or [])
        )
        if dup_flagged and not any(i.get("code") == "DUPLICATE_SUSPECTED" for i in new_issues):
            for i in (exp.get("issues") or []):
                if isinstance(i, dict) and i.get("code") == "DUPLICATE_SUSPECTED":
                    new_issues.append(i)
                    break

        exp_for_eval = dict(exp)
        exp_for_eval["issues"] = new_issues
        decision = evaluate_auto_approve(
            exp_for_eval,
            settings=ap_settings,
            vendor_stats=v_stats,
            is_duplicate=dup_flagged,
        )
        approved = bool(decision.get("approved"))
        ap_failing_codes = list(decision.get("failingCodes") or ([] if approved else [decision["rule"]]))
        ap_reasons = list(
            decision.get("reasons")
            or ([] if approved else [{"code": decision["rule"], "humanSentence": decision["reason"]}])
        )
        new_status = "CONFIRMED" if approved else "NEEDS_REVIEW"
        new_needs_review = not approved
        ap_decision = {
            "approved": approved,
            "rule": decision["rule"],
            "failingCodes": ap_failing_codes,
            "reason": decision["reason"],
            "reasons": ap_reasons,
        }
        before_snap = {
            "status": exp.get("status"),
            "needsReview": bool(exp.get("needsReview", True)),
            "autopilotApproved": bool(exp.get("autopilotApproved", False)),
            "autopilotReason": exp.get("autopilotReason"),
        }
        now_iso = utc_now_iso()
        exp_tbl.update_item(
            Key={"userId": user_id, "expenseId": eid},
            UpdateExpression=(
                "SET #st = :st, needsReview = :nr, autopilotApproved = :aa, "
                "autopilotReason = :ar, autopilotReasons = :ars, autopilotDecision = :ad, "
                "issues = :iss, gstinWarning = :gw, gstinIssueCode = :gc, "
                "taxBreakupWarning = :tw, taxBreakupIssueCode = :tc, updatedAt = :now"
            ),
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues=sanitize_for_dynamodb({
                ":st": new_status,
                ":nr": new_needs_review,
                ":aa": approved,
                ":ar": decision["reason"],
                ":ars": ap_reasons,
                ":ad": ap_decision,
                ":iss": new_issues,
                ":gw": decision.get("gstinWarning"),
                ":gc": decision.get("gstinIssueCode"),
                ":tw": decision.get("taxBreakupWarning"),
                ":tc": decision.get("taxBreakupIssueCode"),
                ":now": now_iso,
            }),
        )
        audit_id = None
        audit_tbl_name = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
        if audit_tbl_name:
            rec = build_audit_record(
                user_id,
                what="RE_CHECK_APPROVE" if approved else "RE_CHECK_HELD",
                why=decision["reason"],
                before=before_snap,
                after={
                    "status": new_status,
                    "needsReview": new_needs_review,
                    "autopilotApproved": approved,
                    "autopilotReason": decision["reason"],
                },
                target_table=os.environ["EXPENSES_TABLE"],
                target_key={"userId": user_id, "expenseId": eid},
                expense_id=eid,
            )
            audit_id = rec["auditId"]
            ddb.Table(audit_tbl_name).put_item(Item=sanitize_for_dynamodb(rec))

        return _ok({
            "expenseId": eid,
            "approved": approved,
            "status": new_status,
            "needsReview": new_needs_review,
            "autopilotReason": decision["reason"],
            "autopilotReasons": ap_reasons,
            "autopilotDecision": ap_decision,
            "issues": serialize_dynamodb_item(new_issues),
            "auditId": audit_id,
        })

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported route or HTTP method.")
