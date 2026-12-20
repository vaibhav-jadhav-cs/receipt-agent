"""Proactive Telegram notifications: quiet hours, idempotency, Snooze/Mute, and digest formatters."""

from __future__ import annotations

from typing import Any

from autopilot_policy import format_inr_indian
from telegram_cards import escape_telegram_html


def is_quiet_hours(pref: dict[str, Any], hour_ist: int) -> bool:
    """Return True if current IST hour falls inside user's quiet hours (default 22:00-08:00)."""
    if pref.get("quietHoursEnabled") is False:
        return False
    start = int(pref.get("quietHoursStart") if pref.get("quietHoursStart") is not None else 22)
    end = int(pref.get("quietHoursEnd") if pref.get("quietHoursEnd") is not None else 8)
    if start == end:
        return False
    if start > end:
        return hour_ist >= start or hour_ist < end
    return start <= hour_ist < end


def is_proactive_allowed(
    pref: dict[str, Any],
    kind: str,
    today_iso: str,
    *,
    hour_ist: int = 9,
) -> bool:
    """Check channel opt-in, quiet hours, mute/snooze state, and daily idempotency."""
    channels = pref.get("channels") or pref.get("notificationChannels") or ["IN_APP", "TELEGRAM"]
    if isinstance(channels, list) and "TELEGRAM" not in [str(c).upper() for c in channels]:
        return False
    if pref.get("telegramNotificationsEnabled") is False:
        return False
    if is_quiet_hours(pref, hour_ist):
        return False

    muted = [str(m).lower() for m in (pref.get("mutedReminders") or [])]
    if kind.lower() in muted:
        return False

    snoozed = pref.get("snoozedReminders") or {}
    if isinstance(snoozed, dict) and str(snoozed.get(kind) or "") > today_iso:
        return False

    last_sent = pref.get("lastProactiveSent") or {}
    if isinstance(last_sent, dict) and str(last_sent.get(kind) or "") == today_iso:
        return False

    return True


def _snooze_mute_row(kind: str) -> list[dict[str, str]]:
    return [
        {"text": "Snooze 1 day", "callback_data": f"p:snz:{kind}"},
        {"text": "Don't remind me about this", "callback_data": f"p:mute:{kind}"},
    ]


def build_proactive_digest_message(
    *,
    due_count: int = 0,
    overdue_count: int = 0,
    expiring_warranties: int = 0,
    needs_review_count: int = 0,
    renewals_tomorrow: int = 0,
    language: str = "en",
) -> tuple[str, dict[str, Any]] | None:
    """Build morning digest ONLY when there is at least one actionable item."""
    if not any([due_count, overdue_count, expiring_warranties, needs_review_count, renewals_tomorrow]):
        return None

    is_hi = str(language or "en").lower() == "hinglish"
    header = "☀️ <b>Subah ka update:</b>" if is_hi else "☀️ <b>Morning update:</b>"
    lines = [header]
    if overdue_count:
        lines.append(f"• {overdue_count} overdue supplier bill(s)")
    if due_count:
        lines.append(f"• {due_count} supplier bill(s) due soon")
    if needs_review_count:
        lines.append(f"• {needs_review_count} bill(s) waiting for review")
    if expiring_warranties:
        lines.append(f"• {expiring_warranties} warranty item(s) expiring soon")
    if renewals_tomorrow:
        lines.append(f"• {renewals_tomorrow} subscription renewal(s) tomorrow")

    rows: list[list[dict[str, str]]] = []
    if needs_review_count or due_count:
        rows.append([
            {"text": "Recent bills", "callback_data": "p:rec:0"},
            {"text": "Due bills", "callback_data": "m:due"},
        ])
    rows.append(_snooze_mute_row("digest"))
    return "\n".join(lines), {"inline_keyboard": rows}


def build_warranty_reminder_message(item: dict[str, Any], days_left: int) -> tuple[str, dict[str, Any]]:
    name = escape_telegram_html(item.get("itemName") or "Item", max_len=50)
    exp = escape_telegram_html(item.get("expiresOn") or item.get("warrantyExpiresAt") or "", max_len=20)
    urgency = "⚠️ Expiring in 7 days" if days_left <= 7 else f"🛡️ Expiring in {days_left} days"
    text = f"{urgency}: <b>{name}</b> (expires {exp})."
    return text, {"inline_keyboard": [_snooze_mute_row("warranty")]}


def build_subscription_renewal_message(sub_item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    name = escape_telegram_html(sub_item.get("vendorName") or sub_item.get("name") or "Subscription", max_len=50)
    amt = format_inr_indian(sub_item.get("amount") or "0")
    text = f"🔔 Renewal tomorrow: <b>{name}</b> ({amt})."
    return text, {"inline_keyboard": [_snooze_mute_row("subscription")]}


def build_monthly_ca_pack_message(month_label: str) -> tuple[str, dict[str, Any]]:
    safe_m = escape_telegram_html(month_label, max_len=24)
    text = f"📦 Your CA GST pack for <b>{safe_m}</b> is ready to download."
    markup = {
        "inline_keyboard": [
            [{"text": "Get CA pack", "callback_data": "m:pack"}],
            _snooze_mute_row("pack"),
        ]
    }
    return text, markup
