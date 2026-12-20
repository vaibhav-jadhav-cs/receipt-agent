"""Lambda handler for GET/PUT /me/prefs and POST /me/prefs/test-email."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

from analytics import ist_today
from config import (
    DIGEST_ALERT_TYPES,
    TEST_EMAIL_RATE_LIMIT_PER_DAY,
    get_frontend_base_url,
    get_sender_email,
    get_ses_region,
    get_user_prefs_table_name,
)
from db import (
    ensure_user_prefs,
    get_dynamodb_resource,
    increment_daily_test_email_counter,
    record_user_email_status,
    sanitize_for_dynamodb,
    update_user_prefs,
)
from notify import send_ses_email_safe
from autopilot_policy import build_audit_record
from setup_presets import (
    MAX_DISMISS_COUNT,
    SETUP_VERSION,
    apply_account_type_switch,
    build_setup_summary,
    compute_setup_presets,
    default_setup_profile,
    preview_account_type_switch,
    soft_check_gstin,
    validate_setup_payload,
)
from utils import (
    error_response,
    extract_request_id,
    extract_user_email,
    extract_user_id,
    get_logger,
    guard_not_deleting,
    json_response,
    parse_json_body,
    utc_now_iso,
)

logger = get_logger(__name__)


def _email_config_payload(prefs: dict[str, Any]) -> dict[str, Any]:
    sender = get_sender_email()
    return {
        "configured": bool(sender),
        "sesRegion": get_ses_region(),
        "hasVerifiedUserEmail": bool(prefs.get("email")),
    }


def _handle_test_email(
    user_id: str,
    email: str | None,
    request_id: str | None,
    *,
    ses_client: Any | None = None,
) -> dict[str, Any]:
    table_name = get_user_prefs_table_name()
    now = utc_now_iso()
    prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)

    sender = get_sender_email()
    if not sender:
        return error_response(
            400,
            "EMAIL_NOT_CONFIGURED",
            "Email sending is not enabled on this deployment (SenderEmail parameter is empty).",
        )

    recipient = str(prefs.get("email") or "").strip()
    if not recipient:
        return error_response(
            400,
            "NO_USER_EMAIL",
            "No verified email claim was found in your Cognito session.",
        )

    counters_table = os.environ.get("USAGE_COUNTERS_TABLE", "").strip()
    if counters_table:
        ttl = int((datetime.now(timezone.utc) + timedelta(days=2)).timestamp())
        allowed = increment_daily_test_email_counter(
            counters_table,
            user_id,
            ist_today().isoformat(),
            max_per_day=TEST_EMAIL_RATE_LIMIT_PER_DAY,
            ttl_epoch=ttl,
        )
        if not allowed:
            return error_response(
                429,
                "RATE_LIMIT_EXCEEDED",
                f"Test email limit reached ({TEST_EMAIL_RATE_LIMIT_PER_DAY} per day).",
            )

    settings_url = f"{get_frontend_base_url()}/?page=settings"
    status = send_ses_email_safe(
        sender=sender,
        recipient=recipient,
        subject="Receipt Agent notification test",
        body_text=(
            "This is a test notification from Receipt Agent.\n\n"
            f"Manage preferences in Settings: {settings_url}"
        ),
        body_html=(
            "<html><body style='font-family:Arial,sans-serif;color:#111827;'>"
            "<p>This is a test notification from <strong>Receipt Agent</strong>.</p>"
            "<p style='font-size:12px;color:#6b7280;'>You requested this test email from Settings. "
            f"<a href='{settings_url}'>Manage preferences</a>.</p>"
            "</body></html>"
        ),
        ses_client=ses_client,
    )
    record_user_email_status(table_name, user_id, status=status, sent_at=now)
    updated_prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)

    logger.info(
        "Sent notification test email attempt",
        extra={"requestId": request_id, "userId": user_id, "emailStatus": status},
    )
    return json_response(
        200,
        {
            "emailStatus": status,
            "prefs": updated_prefs,
            "emailConfig": _email_config_payload(updated_prefs),
        },
    )


def lambda_handler(
    event: dict[str, Any],
    _context: Any,
    *,
    ses_client: Any | None = None,
) -> dict[str, Any]:
    """Handle GET /me/prefs, PUT /me/prefs, and POST /me/prefs/test-email."""
    request_id = extract_request_id(event)
    try:
        user_id = extract_user_id(event)
    except ValueError as exc:
        return error_response(401, "UNAUTHORIZED", str(exc))
    if not user_id:
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user subject.")

    email = extract_user_email(event)
    table_name = get_user_prefs_table_name()
    now = utc_now_iso()

    http_ctx = (event.get("requestContext") or {}).get("http") or {}
    http_method = (http_ctx.get("method") or event.get("httpMethod") or "").upper()
    blocked = guard_not_deleting(user_id, method=http_method)
    if blocked:
        return blocked
    path = (event.get("rawPath") or http_ctx.get("path") or event.get("path") or "").rstrip("/")

    if http_method == "POST" and path == "/me/prefs/test-email":
        return _handle_test_email(user_id, email, request_id, ses_client=ses_client)

    if http_method == "GET" and path == "/me/prefs":
        prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)
        logger.info(
            "Fetched user preferences",
            extra={
                "requestId": request_id,
                "userId": user_id,
                "monthlySummaryOptIn": prefs.get("monthlySummaryOptIn"),
                "alertDigestOptIn": prefs.get("alertDigestOptIn"),
            },
        )
        return json_response(200, {"prefs": prefs, "emailConfig": _email_config_payload(prefs)})

    if http_method == "PUT" and path == "/me/prefs":
        try:
            body = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))

        if "email" in body or "recipient" in body or "to" in body:
            return error_response(
                400,
                "FORBIDDEN_FIELD",
                "Email address cannot be supplied directly; only your verified Cognito email is used.",
            )

        reminder_opt_in = body.get("reminderOptIn")
        monthly_opt_in = body.get("monthlySummaryOptIn")
        digest_opt_in = body.get("alertDigestOptIn")
        raw_alert_types = body.get("alertTypes")
        guidance_enabled = body.get("guidanceEnabled")
        guidance_day = body.get("guidanceDay")
        guidance_hour = body.get("guidanceHour")
        guidance_channel = body.get("guidanceChannel")
        guidance_language = body.get("guidanceLanguage")

        has_guidance_fields = any(
            v is not None
            for v in (guidance_enabled, guidance_day, guidance_hour, guidance_channel, guidance_language)
        )

        if (
            reminder_opt_in is None
            and monthly_opt_in is None
            and digest_opt_in is None
            and raw_alert_types is None
            and not has_guidance_fields
        ):
            return error_response(400, "INVALID_PREFS", "No recognised preference fields provided.")

        for field_name, val in (
            ("reminderOptIn", reminder_opt_in),
            ("monthlySummaryOptIn", monthly_opt_in),
            ("alertDigestOptIn", digest_opt_in),
            ("guidanceEnabled", guidance_enabled),
        ):
            if val is not None and not isinstance(val, bool):
                return error_response(400, "INVALID_PREFS", f"{field_name} must be a boolean.")

        if guidance_day is not None and str(guidance_day).lower() not in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"):
            return error_response(400, "INVALID_PREFS", "guidanceDay must be one of mon..sun.")
        if guidance_hour is not None:
            if isinstance(guidance_hour, bool) or not isinstance(guidance_hour, int) or not (0 <= guidance_hour <= 23):
                return error_response(400, "INVALID_PREFS", "guidanceHour must be an integer 0-23.")
        if guidance_channel is not None and str(guidance_channel).lower() not in ("auto", "telegram", "email", "in_app"):
            return error_response(400, "INVALID_PREFS", "guidanceChannel must be auto, telegram, email, or in_app.")
        if guidance_language is not None and str(guidance_language).lower() not in ("en", "hinglish"):
            return error_response(400, "INVALID_PREFS", "guidanceLanguage must be en or hinglish.")

        parsed_alert_types: dict[str, bool] | None = None
        if raw_alert_types is not None:
            if not isinstance(raw_alert_types, dict):
                return error_response(400, "INVALID_PREFS", "alertTypes must be an object.")
            invalid_keys = [k for k in raw_alert_types if k not in DIGEST_ALERT_TYPES]
            if invalid_keys:
                return error_response(
                    400,
                    "INVALID_PREFS",
                    f"Unsupported alertTypes keys: {', '.join(invalid_keys)}.",
                )
            for k, v in raw_alert_types.items():
                if not isinstance(v, bool):
                    return error_response(400, "INVALID_PREFS", f"alertTypes.{k} must be a boolean.")
            current_prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)
            parsed_alert_types = {
                **dict(current_prefs.get("alertTypes") or {}),
                **{k: v for k, v in raw_alert_types.items()},
            }

        prefs = update_user_prefs(
            table_name,
            user_id,
            reminder_opt_in=reminder_opt_in,
            monthly_summary_opt_in=monthly_opt_in,
            alert_digest_opt_in=digest_opt_in,
            alert_types=parsed_alert_types,
            email=email,
            now_iso=now,
        )
        if has_guidance_fields:
            set_parts = ["updatedAt = :now"]
            expr_vals: dict[str, Any] = {":now": now}
            if guidance_enabled is not None:
                set_parts.append("guidanceEnabled = :ge")
                expr_vals[":ge"] = guidance_enabled
                prefs["guidanceEnabled"] = guidance_enabled
            if guidance_day is not None:
                set_parts.append("guidanceDay = :gd")
                expr_vals[":gd"] = str(guidance_day).lower()
                prefs["guidanceDay"] = str(guidance_day).lower()
            if guidance_hour is not None:
                set_parts.append("guidanceHour = :gh")
                expr_vals[":gh"] = guidance_hour
                prefs["guidanceHour"] = guidance_hour
            if guidance_channel is not None:
                set_parts.append("guidanceChannel = :gc")
                expr_vals[":gc"] = str(guidance_channel).lower()
                prefs["guidanceChannel"] = str(guidance_channel).lower()
            if guidance_language is not None:
                set_parts.append("guidanceLanguage = :gl")
                expr_vals[":gl"] = str(guidance_language).lower()
                prefs["guidanceLanguage"] = str(guidance_language).lower()
            get_dynamodb_resource().Table(table_name).update_item(
                Key={"userId": user_id},
                UpdateExpression="SET " + ", ".join(set_parts),
                ExpressionAttributeValues=expr_vals,
            )
        logger.info(
            "Updated user preferences",
            extra={
                "requestId": request_id,
                "userId": user_id,
                "monthlySummaryOptIn": prefs.get("monthlySummaryOptIn"),
                "alertDigestOptIn": prefs.get("alertDigestOptIn"),
            },
        )
        return json_response(200, {"prefs": prefs, "emailConfig": _email_config_payload(prefs)})

    if http_method == "GET" and path == "/me/setup":
        prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)
        raw_profile = prefs.get("setupProfile") if isinstance(prefs.get("setupProfile"), dict) else None
        is_existing_without_setup = raw_profile is None and not prefs.get("setupCompletedAt")
        if raw_profile is None:
            acct = str((prefs.get("autopilotSettings") or {}).get("accountType") or "PERSONAL").upper()
            raw_profile = default_setup_profile(acct)
        presets = compute_setup_presets(raw_profile)
        summary = build_setup_summary(prefs)
        enable_tg = str(os.environ.get("ENABLE_TELEGRAM", "false")).strip().lower() == "true"
        return json_response(
            200,
            {
                "setup": presets["setup"],
                "presets": {
                    "autopilotSettings": presets["autopilotSettings"],
                    "enabledFeatures": presets["enabledFeatures"],
                    "reminderDefaults": presets["reminderDefaults"],
                    "summaryChecklist": presets["summaryChecklist"],
                },
                "summary": summary,
                "gstinCheck": soft_check_gstin(presets["setup"].get("gstin")),
                "emailConfig": _email_config_payload(prefs),
                "enableTelegram": enable_tg,
                "setupCompleted": bool(prefs.get("setupCompletedAt")),
                "setupCompletedAt": prefs.get("setupCompletedAt"),
                "setupWizardStep": int(prefs.get("setupWizardStep") or presets["setup"].get("setupWizardStep") or 1),
                "setupDismissCount": int(prefs.get("setupDismissCount") or 0),
                "isLegacyUser": is_existing_without_setup,
            },
        )

    if http_method == "PUT" and path == "/me/setup":
        try:
            body = parse_json_body(event)
            cleaned = validate_setup_payload(body)
        except ValueError as exc:
            return error_response(400, "INVALID_SETUP", str(exc))

        prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)
        existing_profile = prefs.get("setupProfile") if isinstance(prefs.get("setupProfile"), dict) else {}
        is_skip = bool(cleaned.pop("skip", False))
        is_complete = bool(cleaned.pop("complete", False)) or is_skip

        if is_skip:
            chosen_type = cleaned.get("accountType") or existing_profile.get("accountType") or "PERSONAL"
            next_profile = {**default_setup_profile(chosen_type), **cleaned, "accountType": chosen_type}
        else:
            base_type = cleaned.get("accountType") or existing_profile.get("accountType") or "PERSONAL"
            next_profile = {**default_setup_profile(base_type), **existing_profile, **cleaned}

        presets = compute_setup_presets(next_profile)
        ap_settings = presets["autopilotSettings"]
        rem = presets["reminderDefaults"]
        completed_at = prefs.get("setupCompletedAt")
        if is_complete and not completed_at:
            completed_at = now
        elif is_complete:
            completed_at = prefs.get("setupCompletedAt") or now

        before_snap = {
            "setupProfile": prefs.get("setupProfile"),
            "autopilotSettings": prefs.get("autopilotSettings"),
            "setupCompletedAt": prefs.get("setupCompletedAt"),
            "reminderOptIn": prefs.get("reminderOptIn"),
            "monthlySummaryOptIn": prefs.get("monthlySummaryOptIn"),
            "alertDigestOptIn": prefs.get("alertDigestOptIn"),
            "alertTypes": prefs.get("alertTypes"),
            "guidanceChannel": prefs.get("guidanceChannel"),
            "guidanceLanguage": prefs.get("guidanceLanguage"),
        }

        ddb = get_dynamodb_resource()
        set_parts = [
            "setupProfile = :sp",
            "setupVersion = :sv",
            "setupWizardStep = :sws",
            "autopilotSettings = :ap",
            "reminderOptIn = :ro",
            "monthlySummaryOptIn = :mo",
            "alertDigestOptIn = :ad",
            "alertTypes = :at",
            "guidanceEnabled = :ge",
            "guidanceChannel = :gc",
            "guidanceLanguage = :gl",
            "guidanceDay = :gd",
            "guidanceHour = :gh",
            "accountantPackReminder = :apr",
            "updatedAt = :now",
        ]
        expr_vals: dict[str, Any] = {
            ":sp": sanitize_for_dynamodb(presets["setup"]),
            ":sv": SETUP_VERSION,
            ":sws": int(next_profile.get("setupWizardStep") or 1),
            ":ap": sanitize_for_dynamodb(ap_settings),
            ":ro": rem["reminderOptIn"],
            ":mo": rem["monthlySummaryOptIn"],
            ":ad": rem["alertDigestOptIn"],
            ":at": rem["alertTypes"],
            ":ge": rem["guidanceEnabled"],
            ":gc": rem["guidanceChannel"],
            ":gl": rem["guidanceLanguage"],
            ":gd": rem["guidanceDay"],
            ":gh": rem["guidanceHour"],
            ":apr": rem["accountantPackReminder"],
            ":now": now,
        }
        if completed_at:
            set_parts.append("setupCompletedAt = :sca")
            expr_vals[":sca"] = completed_at

        resp = ddb.Table(table_name).update_item(
            Key={"userId": user_id},
            UpdateExpression="SET " + ", ".join(set_parts),
            ExpressionAttributeValues=expr_vals,
            ReturnValues="ALL_NEW",
        )
        updated_item = resp["Attributes"]

        audit_id = None
        audit_tbl = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
        if audit_tbl and not is_skip and prefs.get("setupCompletedAt"):
            rec = build_audit_record(
                user_id,
                what="SETUP_UPDATED",
                why=f"Updated My Setup ({ap_settings['accountType']})",
                before=before_snap,
                after={
                    "setupProfile": presets["setup"],
                    "autopilotSettings": ap_settings,
                    "setupCompletedAt": completed_at,
                },
                target_table=table_name,
                target_key={"userId": user_id},
            )
            audit_id = rec["auditId"]
            ddb.Table(audit_tbl).put_item(Item=sanitize_for_dynamodb(rec))

        logger.info(
            "Updated user setup",
            extra={
                "requestId": request_id,
                "userId": user_id,
                "accountType": ap_settings["accountType"],
                "setupCompleted": bool(completed_at),
            },
        )
        return json_response(
            200,
            {
                "setup": presets["setup"],
                "presets": {
                    "autopilotSettings": ap_settings,
                    "enabledFeatures": presets["enabledFeatures"],
                    "reminderDefaults": rem,
                    "summaryChecklist": presets["summaryChecklist"],
                },
                "summary": build_setup_summary(updated_item),
                "gstinCheck": soft_check_gstin(presets["setup"].get("gstin")),
                "setupCompleted": bool(completed_at),
                "setupCompletedAt": completed_at,
                "auditId": audit_id,
            },
        )

    if http_method == "POST" and path == "/me/setup/switch-account-type":
        try:
            body = parse_json_body(event)
        except ValueError as exc:
            return error_response(400, "INVALID_JSON", str(exc))
        target = str(body.get("targetAccountType") or "").strip().upper()
        confirm = bool(body.get("confirm", False))
        prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)
        cur_profile = prefs.get("setupProfile") if isinstance(prefs.get("setupProfile"), dict) else default_setup_profile(
            str((prefs.get("autopilotSettings") or {}).get("accountType") or "PERSONAL")
        )
        saved_profiles = prefs.get("savedSetupProfiles") if isinstance(prefs.get("savedSetupProfiles"), dict) else {}
        try:
            if not confirm:
                preview = preview_account_type_switch(cur_profile, target, saved_profiles)
                return json_response(
                    200,
                    {
                        "preview": {
                            "fromAccountType": preview["fromAccountType"],
                            "toAccountType": preview["toAccountType"],
                            "changes": preview["changes"],
                        }
                    },
                )
            next_setup, next_saved, preview = apply_account_type_switch(cur_profile, target, saved_profiles)
        except ValueError as exc:
            return error_response(400, "INVALID_SETUP", str(exc))

        presets = preview["nextPresets"]
        ap_settings = presets["autopilotSettings"]
        rem = presets["reminderDefaults"]
        before_snap = {
            "setupProfile": prefs.get("setupProfile"),
            "savedSetupProfiles": prefs.get("savedSetupProfiles"),
            "autopilotSettings": prefs.get("autopilotSettings"),
            "alertTypes": prefs.get("alertTypes"),
        }
        ddb = get_dynamodb_resource()
        resp = ddb.Table(table_name).update_item(
            Key={"userId": user_id},
            UpdateExpression=(
                "SET setupProfile = :sp, savedSetupProfiles = :ssp, autopilotSettings = :ap, "
                "alertTypes = :at, accountantPackReminder = :apr, updatedAt = :now"
            ),
            ExpressionAttributeValues={
                ":sp": sanitize_for_dynamodb(next_setup),
                ":ssp": sanitize_for_dynamodb(next_saved),
                ":ap": sanitize_for_dynamodb(ap_settings),
                ":at": rem["alertTypes"],
                ":apr": rem["accountantPackReminder"],
                ":now": now,
            },
            ReturnValues="ALL_NEW",
        )
        audit_id = None
        audit_tbl = os.environ.get("AUTOPILOT_AUDIT_TABLE", "").strip()
        if audit_tbl:
            rec = build_audit_record(
                user_id,
                what="SWITCH_ACCOUNT_TYPE",
                why=f"Switched account type from {preview['fromAccountType']} to {preview['toAccountType']}",
                before=before_snap,
                after={"setupProfile": next_setup, "autopilotSettings": ap_settings},
                target_table=table_name,
                target_key={"userId": user_id},
            )
            audit_id = rec["auditId"]
            ddb.Table(audit_tbl).put_item(Item=sanitize_for_dynamodb(rec))
        return json_response(
            200,
            {
                "switched": True,
                "setup": next_setup,
                "presets": {
                    "autopilotSettings": ap_settings,
                    "enabledFeatures": presets["enabledFeatures"],
                    "reminderDefaults": rem,
                    "summaryChecklist": presets["summaryChecklist"],
                },
                "summary": build_setup_summary(resp["Attributes"]),
                "auditId": audit_id,
            },
        )

    if http_method == "POST" and path == "/me/setup/dismiss":
        prefs = ensure_user_prefs(table_name, user_id, email=email, now_iso=now)
        cur_count = int(prefs.get("setupDismissCount") or 0)
        next_count = min(MAX_DISMISS_COUNT, cur_count + 1)
        get_dynamodb_resource().Table(table_name).update_item(
            Key={"userId": user_id},
            UpdateExpression="SET setupDismissCount = :dc, updatedAt = :now",
            ExpressionAttributeValues={":dc": next_count, ":now": now},
        )
        return json_response(200, {"setupDismissCount": next_count, "maxDismissCount": MAX_DISMISS_COUNT})

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported route or HTTP method.")
