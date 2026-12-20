"""Single source of truth for Setup Wizard & My Setup presets, validation, and plain-language summaries."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from autopilot_policy import (
    ACCOUNT_TYPE_DEFAULTS,
    format_inr_indian,
    normalize_autopilot_settings,
)
from config import DIGEST_ALERT_TYPES
from validation import classify_gstin_issue

SETUP_VERSION = 1

ACCOUNT_TYPES = ("PERSONAL", "BUSINESS")
BUSINESS_TYPES = ("KIRANA", "WHOLESALE", "RESTAURANT", "SERVICES", "OTHER")
BUYS_ON_CREDIT_OPTIONS = ("YES", "SOMETIMES", "NO")
BILL_SIZE_BANDS = ("SMALL", "MEDIUM", "LARGE")
PERSONAL_TRACK_GOALS = ("HOUSEHOLD", "WORK_CLAIMS", "WARRANTIES", "SUBSCRIPTIONS")
BUDGET_MODES = ("AUTO", "MANUAL")
CHANNELS = ("IN_APP", "TELEGRAM", "EMAIL")
LANGUAGES = ("en", "hinglish")
DIGEST_FREQUENCIES = ("DAILY", "WEEKLY")
VALID_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# All numeric preset constants live exclusively here.
BILL_SIZE_PRESETS: dict[str, dict[str, Decimal]] = {
    "SMALL": {
        "safetyLimitInr": Decimal("10000.00"),
        "firstTimeVendorLimitInr": Decimal("3000.00"),
    },
    "MEDIUM": {
        "safetyLimitInr": Decimal("100000.00"),
        "firstTimeVendorLimitInr": Decimal("25000.00"),
    },
    "LARGE": {
        "safetyLimitInr": Decimal("500000.00"),
        "firstTimeVendorLimitInr": Decimal("50000.00"),
    },
}

DEFAULT_QUIET_HOURS: dict[str, str] = {
    "start": "21:00",
    "end": "08:00",
    "timezone": "Asia/Kolkata",
}

DEFAULT_DIGEST_FREQUENCY = "WEEKLY"
DEFAULT_DIGEST_DAY = "sun"
DEFAULT_DIGEST_HOUR = 9

MAX_SHOP_NAME_LEN = 100
MAX_EMAIL_LEN = 120
MAX_TIMEZONE_LEN = 64
MAX_WIZARD_STEP = 7
MAX_DISMISS_COUNT = 3

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

ALLOWED_SETUP_FIELDS = frozenset(
    {
        "accountType",
        "businessType",
        "shopName",
        "gstin",
        "buysOnCredit",
        "billSizeBand",
        "hasAccountant",
        "accountantEmail",
        "trackGoals",
        "budgetMode",
        "channels",
        "language",
        "quietHours",
        "digestFrequency",
        "digestDay",
        "digestHour",
        "autopilotEnabled",
        "setupCompletedAt",
        "setupVersion",
        "setupWizardStep",
        "setupDismissCount",
        "showAllFeatures",
        "complete",
        "skip",
    }
)

_VENDOR_PROFILE_KEYS = (
    "businessType",
    "shopName",
    "gstin",
    "buysOnCredit",
    "billSizeBand",
    "hasAccountant",
    "accountantEmail",
)

_PERSONAL_PROFILE_KEYS = (
    "trackGoals",
    "budgetMode",
)


def default_setup_profile(account_type: str = "PERSONAL") -> dict[str, Any]:
    """Return safe default setup answers for the given accountType."""
    acct = account_type if account_type in ACCOUNT_TYPES else "PERSONAL"
    base: dict[str, Any] = {
        "accountType": acct,
        "businessType": "KIRANA" if acct == "BUSINESS" else None,
        "shopName": None,
        "gstin": None,
        "buysOnCredit": "SOMETIMES" if acct == "BUSINESS" else "NO",
        "billSizeBand": "MEDIUM" if acct == "BUSINESS" else "SMALL",
        "hasAccountant": acct == "BUSINESS",
        "accountantEmail": None,
        "trackGoals": ["HOUSEHOLD", "WARRANTIES", "SUBSCRIPTIONS"] if acct == "PERSONAL" else [],
        "budgetMode": "AUTO",
        "channels": ["IN_APP"],
        "language": "en",
        "quietHours": dict(DEFAULT_QUIET_HOURS),
        "digestFrequency": DEFAULT_DIGEST_FREQUENCY,
        "digestDay": DEFAULT_DIGEST_DAY,
        "digestHour": DEFAULT_DIGEST_HOUR,
        "autopilotEnabled": True,
        "setupVersion": SETUP_VERSION,
        "setupWizardStep": 1,
        "setupDismissCount": 0,
        "showAllFeatures": False,
    }
    return base


def validate_setup_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """
    Strictly validate incoming setup wizard / My Setup payload.
    Rejects unknown fields and invalid types/values.
    """
    if not isinstance(payload, dict):
        raise ValueError("Setup payload must be a JSON object.")

    unknown = [k for k in payload.keys() if k not in ALLOWED_SETUP_FIELDS]
    if unknown:
        raise ValueError(f"Unknown setup field(s): {', '.join(sorted(unknown))}")

    cleaned: dict[str, Any] = {}

    if "accountType" in payload:
        at = str(payload["accountType"] or "").strip().upper()
        if at not in ACCOUNT_TYPES:
            raise ValueError("accountType must be PERSONAL or BUSINESS.")
        cleaned["accountType"] = at

    if "businessType" in payload:
        bt = payload["businessType"]
        if bt is None or bt == "":
            cleaned["businessType"] = None
        else:
            bt_up = str(bt).strip().upper()
            if bt_up not in BUSINESS_TYPES:
                raise ValueError(f"businessType must be one of {', '.join(BUSINESS_TYPES)}.")
            cleaned["businessType"] = bt_up

    if "shopName" in payload:
        sn = payload["shopName"]
        if sn is None or str(sn).strip() == "":
            cleaned["shopName"] = None
        else:
            sn_s = str(sn).strip()
            if len(sn_s) > MAX_SHOP_NAME_LEN:
                raise ValueError(f"shopName must be at most {MAX_SHOP_NAME_LEN} characters.")
            cleaned["shopName"] = sn_s

    if "gstin" in payload:
        g = payload["gstin"]
        if g is None or str(g).strip() == "":
            cleaned["gstin"] = None
        else:
            g_s = str(g).strip().upper()
            if len(g_s) > 15:
                raise ValueError("gstin must be at most 15 characters.")
            cleaned["gstin"] = g_s

    if "buysOnCredit" in payload:
        boc = str(payload["buysOnCredit"] or "").strip().upper()
        if boc not in BUYS_ON_CREDIT_OPTIONS:
            raise ValueError("buysOnCredit must be YES, SOMETIMES, or NO.")
        cleaned["buysOnCredit"] = boc

    if "billSizeBand" in payload:
        bsb = str(payload["billSizeBand"] or "").strip().upper()
        if bsb not in BILL_SIZE_BANDS:
            raise ValueError("billSizeBand must be SMALL, MEDIUM, or LARGE.")
        cleaned["billSizeBand"] = bsb

    if "hasAccountant" in payload:
        if not isinstance(payload["hasAccountant"], bool):
            raise ValueError("hasAccountant must be a boolean.")
        cleaned["hasAccountant"] = payload["hasAccountant"]

    if "accountantEmail" in payload:
        ae = payload["accountantEmail"]
        if ae is None or str(ae).strip() == "":
            cleaned["accountantEmail"] = None
        else:
            ae_s = str(ae).strip()
            if len(ae_s) > MAX_EMAIL_LEN or not _EMAIL_RE.match(ae_s):
                raise ValueError("accountantEmail must be a valid email address.")
            cleaned["accountantEmail"] = ae_s

    if "trackGoals" in payload:
        raw_goals = payload["trackGoals"]
        if not isinstance(raw_goals, list):
            raise ValueError("trackGoals must be a list.")
        goals: list[str] = []
        for g in raw_goals:
            g_up = str(g or "").strip().upper()
            if g_up not in PERSONAL_TRACK_GOALS:
                raise ValueError(f"Unsupported trackGoal: {g}")
            if g_up not in goals:
                goals.append(g_up)
        cleaned["trackGoals"] = goals

    if "budgetMode" in payload:
        bm = str(payload["budgetMode"] or "").strip().upper()
        if bm not in BUDGET_MODES:
            raise ValueError("budgetMode must be AUTO or MANUAL.")
        cleaned["budgetMode"] = bm

    if "channels" in payload:
        raw_ch = payload["channels"]
        if not isinstance(raw_ch, list):
            raise ValueError("channels must be a list.")
        chs: list[str] = []
        for ch in raw_ch:
            ch_up = str(ch or "").strip().upper()
            if ch_up not in CHANNELS:
                raise ValueError(f"Unsupported channel: {ch}")
            if ch_up not in chs:
                chs.append(ch_up)
        cleaned["channels"] = chs or ["IN_APP"]

    if "language" in payload:
        lang = str(payload["language"] or "").strip().lower()
        if lang not in LANGUAGES:
            raise ValueError("language must be en or hinglish.")
        cleaned["language"] = lang

    if "quietHours" in payload:
        qh = payload["quietHours"]
        if not isinstance(qh, dict):
            raise ValueError("quietHours must be an object.")
        start = str(qh.get("start") or DEFAULT_QUIET_HOURS["start"]).strip()
        end = str(qh.get("end") or DEFAULT_QUIET_HOURS["end"]).strip()
        tz = str(qh.get("timezone") or DEFAULT_QUIET_HOURS["timezone"]).strip()
        if not _HHMM_RE.match(start) or not _HHMM_RE.match(end):
            raise ValueError("quietHours start and end must be HH:MM (24-hour).")
        if not tz or len(tz) > MAX_TIMEZONE_LEN:
            raise ValueError("quietHours timezone is invalid.")
        cleaned["quietHours"] = {"start": start, "end": end, "timezone": tz}

    if "digestFrequency" in payload:
        df = str(payload["digestFrequency"] or "").strip().upper()
        if df not in DIGEST_FREQUENCIES:
            raise ValueError("digestFrequency must be DAILY or WEEKLY.")
        cleaned["digestFrequency"] = df

    if "digestDay" in payload:
        dd = str(payload["digestDay"] or "").strip().lower()
        if dd not in VALID_DAYS:
            raise ValueError("digestDay must be one of mon..sun.")
        cleaned["digestDay"] = dd

    if "digestHour" in payload:
        dh = payload["digestHour"]
        if isinstance(dh, bool) or not isinstance(dh, int) or not (0 <= dh <= 23):
            raise ValueError("digestHour must be an integer 0..23.")
        cleaned["digestHour"] = dh

    for bool_key in ("autopilotEnabled", "showAllFeatures", "complete", "skip"):
        if bool_key in payload:
            if not isinstance(payload[bool_key], bool):
                raise ValueError(f"{bool_key} must be a boolean.")
            cleaned[bool_key] = payload[bool_key]

    if "setupWizardStep" in payload:
        step = payload["setupWizardStep"]
        if isinstance(step, bool) or not isinstance(step, int) or not (1 <= step <= MAX_WIZARD_STEP):
            raise ValueError(f"setupWizardStep must be an integer 1..{MAX_WIZARD_STEP}.")
        cleaned["setupWizardStep"] = step

    if "setupDismissCount" in payload:
        dc = payload["setupDismissCount"]
        if isinstance(dc, bool) or not isinstance(dc, int) or dc < 0 or dc > MAX_DISMISS_COUNT + 10:
            raise ValueError("setupDismissCount must be a non-negative integer.")
        cleaned["setupDismissCount"] = dc

    if "setupVersion" in payload:
        sv = payload["setupVersion"]
        if isinstance(sv, bool) or not isinstance(sv, int) or sv < 1:
            raise ValueError("setupVersion must be a positive integer.")
        cleaned["setupVersion"] = sv

    return cleaned


def soft_check_gstin(gstin: str | None) -> dict[str, Any]:
    """Softly validate GSTIN format and checksum without rejecting setup saves."""
    raw = str(gstin or "").strip().upper()
    if not raw:
        return {"provided": False, "status": "NONE", "message": None}
    code, msg = classify_gstin_issue(raw)
    if code is None:
        return {"provided": True, "status": "VALID", "message": "GSTIN checksum verified."}
    return {"provided": True, "status": code, "message": msg}


def compute_setup_presets(setup_data: dict[str, Any] | None) -> dict[str, Any]:
    """
    Map setup answers to concrete Autopilot settings, enabled navigation features,
    reminder defaults, and a plain-language summary checklist.
    """
    raw = setup_data if isinstance(setup_data, dict) else {}
    acct = str(raw.get("accountType") or "PERSONAL").upper()
    if acct not in ACCOUNT_TYPES:
        acct = "PERSONAL"

    defaults = default_setup_profile(acct)
    merged = {**defaults, **{k: v for k, v in raw.items() if v is not None}}
    merged["accountType"] = acct

    autopilot_on = bool(merged.get("autopilotEnabled", True))

    if acct == "BUSINESS":
        band = str(merged.get("billSizeBand") or "MEDIUM").upper()
        if band not in BILL_SIZE_BANDS:
            band = "MEDIUM"
        limits = BILL_SIZE_PRESETS[band]
        buys_credit = str(merged.get("buysOnCredit") or "SOMETIMES").upper()
        has_accountant = bool(merged.get("hasAccountant", True))
        enabled_features = {
            "payables": buys_credit in ("YES", "SOMETIMES"),
            "gst": True,
            "budgets": False,
            "warranty": False,
            "subscriptions": False,
            "prices": True,
            "reports": True,
            "batches": True,
        }
        rule_flags = {
            "dueDateDraft": buys_credit in ("YES", "SOMETIMES"),
            "warrantyAuto": False,
            "subscriptionTrack": False,
            "budgetAlert": False,
            "monthlyClose": True,
        }
    else:
        limits = ACCOUNT_TYPE_DEFAULTS["PERSONAL"]
        goals = set(str(g).upper() for g in (merged.get("trackGoals") or []))
        has_accountant = False
        enabled_features = {
            "payables": False,
            "gst": "WORK_CLAIMS" in goals,
            "budgets": ("HOUSEHOLD" in goals) or (str(merged.get("budgetMode") or "AUTO").upper() == "AUTO"),
            "warranty": "WARRANTIES" in goals,
            "subscriptions": "SUBSCRIPTIONS" in goals,
            "prices": True,
            "reports": True,
            "batches": True,
        }
        rule_flags = {
            "dueDateDraft": False,
            "warrantyAuto": enabled_features["warranty"],
            "subscriptionTrack": enabled_features["subscriptions"],
            "budgetAlert": enabled_features["budgets"],
            "monthlyClose": True,
        }

    ap_settings = normalize_autopilot_settings(
        {
            "accountType": acct,
            "accountTypeSet": True,
            "autopilotEnabled": autopilot_on,
            "optedIn": autopilot_on,
            "level": "SAFE" if autopilot_on else "OFF",
            "safetyLimitInr": str(limits["safetyLimitInr"]),
            "firstTimeVendorLimitInr": str(limits["firstTimeVendorLimitInr"]),
            "rules": rule_flags,
        }
    )

    channels = list(merged.get("channels") or ["IN_APP"])
    digest_freq = str(merged.get("digestFrequency") or DEFAULT_DIGEST_FREQUENCY).upper()
    primary_channel = "in_app"
    if "TELEGRAM" in channels:
        primary_channel = "telegram"
    elif "EMAIL" in channels:
        primary_channel = "email"

    alert_types = {k: True for k in DIGEST_ALERT_TYPES}
    if not enabled_features["warranty"]:
        alert_types["WARRANTY_EXPIRING"] = False
    if not enabled_features["budgets"]:
        alert_types["BUDGET_EXCEEDED"] = False

    reminder_defaults = {
        "reminderOptIn": ("EMAIL" in channels or "TELEGRAM" in channels),
        "monthlySummaryOptIn": True,
        "alertDigestOptIn": ("EMAIL" in channels or "TELEGRAM" in channels),
        "alertTypes": alert_types,
        "guidanceEnabled": True,
        "guidanceChannel": primary_channel,
        "guidanceLanguage": str(merged.get("language") or "en").lower(),
        "guidanceDay": str(merged.get("digestDay") or DEFAULT_DIGEST_DAY).lower(),
        "guidanceHour": int(merged.get("digestHour") if merged.get("digestHour") is not None else DEFAULT_DIGEST_HOUR),
        "digestFrequency": digest_freq,
        "accountantPackReminder": bool(acct == "BUSINESS" and has_accountant),
    }

    checklist: list[str] = []
    if autopilot_on:
        checklist.append(
            f"Approve routine bills under {format_inr_indian(limits['safetyLimitInr'])} from known suppliers automatically"
        )
    else:
        checklist.append("Ask you before approving any bill (Autopilot paused)")

    if acct == "BUSINESS":
        if enabled_features["payables"]:
            checklist.append("Track supplier credit and payment due dates")
        if has_accountant:
            checklist.append("Prepare your monthly GST pack and remind you before filing")
        else:
            checklist.append("Keep GST breakup and ITC-ready reports organized")
    else:
        if enabled_features["budgets"]:
            mode_txt = "automatically from your history" if str(merged.get("budgetMode") or "AUTO").upper() == "AUTO" else "using your custom limits"
            checklist.append(f"Track household spending budgets ({mode_txt})")
        if enabled_features["warranty"]:
            checklist.append("Save warranties and remind you before they expire")
        if enabled_features["subscriptions"]:
            checklist.append("Watch recurring subscriptions and renewal dates")

    ch_labels = [c.replace("_", "-").title() for c in channels]
    checklist.append(f"Reach you via {', '.join(ch_labels)} (quiet hours {merged['quietHours']['start']}–{merged['quietHours']['end']} IST)")

    return {
        "setup": merged,
        "autopilotSettings": ap_settings,
        "enabledFeatures": enabled_features,
        "reminderDefaults": reminder_defaults,
        "summaryChecklist": checklist,
    }


def build_setup_summary(prefs: dict[str, Any] | None) -> dict[str, Any]:
    """Return a clean, non-PII-leaking setup summary for UI, chat tool `my_setup`, and Telegram `/settings`."""
    p = prefs if isinstance(prefs, dict) else {}
    setup_raw = p.get("setupProfile") if isinstance(p.get("setupProfile"), dict) else {}
    if not setup_raw:
        # Backward-compatible synthesis from legacy autopilotSettings / prefs
        ap = normalize_autopilot_settings(p.get("autopilotSettings"))
        acct = ap["accountType"]
        setup_raw = {
            **default_setup_profile(acct),
            "accountType": acct,
            "autopilotEnabled": ap["autopilotEnabled"],
            "language": str(p.get("guidanceLanguage") or "en"),
        }
        ap_effective = ap
        presets = compute_setup_presets(setup_raw)
    else:
        presets = compute_setup_presets(setup_raw)
        # Respect any explicit user edits in stored autopilotSettings
        if isinstance(p.get("autopilotSettings"), dict):
            ap_effective = normalize_autopilot_settings(p.get("autopilotSettings"))
        else:
            ap_effective = presets["autopilotSettings"]

    return {
        "accountType": ap_effective["accountType"],
        "setupCompletedAt": p.get("setupCompletedAt"),
        "setupCompleted": bool(p.get("setupCompletedAt")),
        "autopilotEnabled": ap_effective["autopilotEnabled"],
        "safetyLimitInr": ap_effective["safetyLimitInr"],
        "firstTimeVendorLimitInr": ap_effective["firstTimeVendorLimitInr"],
        "enabledFeatures": presets["enabledFeatures"],
        "showAllFeatures": bool(setup_raw.get("showAllFeatures", False)),
        "language": setup_raw.get("language", "en"),
        "channels": setup_raw.get("channels", ["IN_APP"]),
        "quietHours": setup_raw.get("quietHours", dict(DEFAULT_QUIET_HOURS)),
        "digestFrequency": setup_raw.get("digestFrequency", DEFAULT_DIGEST_FREQUENCY),
        "summaryChecklist": presets["summaryChecklist"],
    }


def preview_account_type_switch(
    current_setup: dict[str, Any] | None,
    target_account_type: str,
    saved_profiles: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Preview exact changes when switching between PERSONAL and BUSINESS without deleting anything."""
    target = str(target_account_type or "").strip().upper()
    if target not in ACCOUNT_TYPES:
        raise ValueError("targetAccountType must be PERSONAL or BUSINESS.")

    cur_presets = compute_setup_presets(current_setup)
    cur_setup = cur_presets["setup"]
    cur_type = cur_setup["accountType"]

    restored = dict((saved_profiles or {}).get(target) or {})
    next_setup = {
        **default_setup_profile(target),
        **restored,
        "accountType": target,
        "channels": cur_setup.get("channels", ["IN_APP"]),
        "language": cur_setup.get("language", "en"),
        "quietHours": cur_setup.get("quietHours", dict(DEFAULT_QUIET_HOURS)),
        "digestFrequency": cur_setup.get("digestFrequency", DEFAULT_DIGEST_FREQUENCY),
        "digestDay": cur_setup.get("digestDay", DEFAULT_DIGEST_DAY),
        "digestHour": cur_setup.get("digestHour", DEFAULT_DIGEST_HOUR),
        "autopilotEnabled": cur_setup.get("autopilotEnabled", True),
    }
    next_presets = compute_setup_presets(next_setup)

    changes: list[str] = []
    if cur_type != target:
        changes.append(
            f"Account type: {cur_type.title()} -> {'Shop / Business' if target == 'BUSINESS' else 'Personal'}"
        )
    cur_lim = cur_presets["autopilotSettings"]["safetyLimitInr"]
    nxt_lim = next_presets["autopilotSettings"]["safetyLimitInr"]
    if cur_lim != nxt_lim:
        changes.append(
            f"Autopilot safety limit: {format_inr_indian(cur_lim)} -> {format_inr_indian(nxt_lim)}"
        )
    cur_first = cur_presets["autopilotSettings"]["firstTimeVendorLimitInr"]
    nxt_first = next_presets["autopilotSettings"]["firstTimeVendorLimitInr"]
    if cur_first != nxt_first:
        changes.append(
            f"New-supplier limit: {format_inr_indian(cur_first)} -> {format_inr_indian(nxt_first)}"
        )
    for feat, nxt_val in next_presets["enabledFeatures"].items():
        if cur_presets["enabledFeatures"].get(feat) != nxt_val:
            changes.append(f"{feat.title()}: {'Shown' if nxt_val else 'Hidden'}")

    return {
        "fromAccountType": cur_type,
        "toAccountType": target,
        "changes": changes,
        "nextSetup": next_setup,
        "nextPresets": next_presets,
    }


def apply_account_type_switch(
    current_setup: dict[str, Any] | None,
    target_account_type: str,
    saved_profiles: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """
    Switch accountType while preserving the previous type's choices inside `savedProfiles`.
    Returns `(next_setup, next_saved_profiles, preview)`.
    """
    cur_setup = compute_setup_presets(current_setup)["setup"]
    cur_type = cur_setup["accountType"]
    profiles = dict(saved_profiles or {})

    keys_to_save = _VENDOR_PROFILE_KEYS if cur_type == "BUSINESS" else _PERSONAL_PROFILE_KEYS
    profiles[cur_type] = {k: cur_setup.get(k) for k in keys_to_save if k in cur_setup}

    preview = preview_account_type_switch(cur_setup, target_account_type, profiles)
    return preview["nextSetup"], profiles, preview
