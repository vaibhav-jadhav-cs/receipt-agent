"""Cognito PostConfirmation trigger to send a welcome email via Amazon SES."""

from __future__ import annotations

import os
from typing import Any

import boto3
from botocore.exceptions import ClientError

from utils import get_logger, safe_log

logger = get_logger(__name__)


def _build_welcome_bodies(bot_username: str, frontend_url: str) -> tuple[str, str]:
    bot_link = f"https://t.me/{bot_username}"
    app_line = f"Open Receipt Agent: {frontend_url}\n\n" if frontend_url else ""
    text_body = (
        "Welcome to Receipt Agent!\n\n"
        "Your account is confirmed and ready. Here is what you can do:\n"
        "1. Receipt Scanning & Upload — Snap or upload photos/PDFs and let AI extract them automatically.\n"
        "2. Dashboard & Expense Tracking — Review, categorize, and teach vendor rules.\n"
        "3. GST & Analytics — GST breakdowns, summaries, and accountant-ready exports.\n"
        "4. Subscriptions, Budgets & Warranties — Track recurring payments, monthly budgets, and warranties.\n"
        "5. Smart Chat Assistant — Ask natural-language questions and get insights from your data.\n\n"
        f"{app_line}"
        "Connect Telegram Bot:\n"
        "Link your Telegram account from Settings -> Connect Telegram Bot in the web app, "
        f"or open @{bot_username} directly at {bot_link}\n"
        "Available commands: /summary, /subscriptions, /warranties, /help\n"
    )

    app_cta = (
        f'<p><a href="{frontend_url}" style="color:#4F46E5;font-weight:600;">Open Receipt Agent</a></p>'
        if frontend_url
        else ""
    )
    html_body = (
        '<div style="font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:600px;margin:0 auto;color:#111827;line-height:1.5;">'
        '<h2 style="color:#4F46E5;margin-bottom:8px;">Welcome to Receipt Agent!</h2>'
        "<p>Your account is confirmed and ready. Here is what you can do:</p>"
        "<ol>"
        "<li><strong>Receipt Scanning &amp; Upload</strong> &mdash; Photos and PDFs are automatically extracted.</li>"
        "<li><strong>Dashboard &amp; Expense Tracking</strong> &mdash; Review, categorize, and teach learned vendor rules.</li>"
        "<li><strong>GST &amp; Analytics</strong> &mdash; GST breakdowns, summaries, and accountant-ready exports.</li>"
        "<li><strong>Subscriptions, Budgets &amp; Warranties</strong> &mdash; Track recurring payments, budgets, and warranties.</li>"
        "<li><strong>Smart Chat Assistant</strong> &mdash; Ask questions and get insights from your data.</li>"
        "</ol>"
        f"{app_cta}"
        '<div style="background:#EEF2FF;border-radius:10px;padding:14px 16px;margin-top:16px;">'
        "<strong>Connect Telegram Bot</strong><br/>"
        "Link your account from <strong>Settings &rarr; Connect Telegram Bot</strong> in the web app, or open "
        f'<a href="{bot_link}" style="color:#4F46E5;font-weight:600;">@{bot_username}</a>.<br/>'
        '<span style="font-size:13px;color:#4B5563;">Available commands: <code>/summary</code>, <code>/subscriptions</code>, <code>/warranties</code>, <code>/help</code></span>'
        "</div>"
        "</div>"
    )
    return text_body, html_body


def lambda_handler(
    event: dict[str, Any],
    context: Any,
    *,
    ses_client: Any | None = None,
) -> dict[str, Any]:
    """Send welcome email on PostConfirmation_ConfirmSignUp; always return event."""
    del context

    trigger_source = str(event.get("triggerSource") or "")
    if trigger_source != "PostConfirmation_ConfirmSignUp":
        return event

    from_address = (
        os.environ.get("WELCOME_EMAIL_FROM_ADDRESS", "").strip()
        or os.environ.get("SENDER_EMAIL", "").strip()
    )
    if not from_address:
        safe_log(logger, "INFO", "welcome_email_disabled_no_sender")
        return event

    user_attrs = (event.get("request") or {}).get("userAttributes") or {}
    recipient = str(user_attrs.get("email") or "").strip()
    if not recipient:
        safe_log(logger, "WARNING", "welcome_email_missing_recipient")
        return event

    ses_region = os.environ.get("SES_REGION", "us-east-1").strip() or "us-east-1"
    bot_username = os.environ.get("TELEGRAM_BOT_USERNAME", "ReceiptAgentBot").strip().lstrip("@") or "ReceiptAgentBot"
    frontend_url = os.environ.get("FRONTEND_BASE_URL", "").strip()

    text_body, html_body = _build_welcome_bodies(bot_username, frontend_url)
    client = ses_client or boto3.client("ses", region_name=ses_region)

    try:
        client.send_email(
            Source=from_address,
            Destination={"ToAddresses": [recipient]},
            Message={
                "Subject": {"Data": "Welcome to Receipt Agent!", "Charset": "UTF-8"},
                "Body": {
                    "Text": {"Data": text_body, "Charset": "UTF-8"},
                    "Html": {"Data": html_body, "Charset": "UTF-8"},
                },
            },
        )
        safe_log(logger, "INFO", "welcome_email_sent")
    except ClientError as exc:
        code = (exc.response or {}).get("Error", {}).get("Code") or "ClientError"
        if code == "MessageRejected":
            safe_log(logger, "WARNING", "welcome_email_ses_rejected", extra={"errorCode": code})
        else:
            safe_log(logger, "WARNING", "welcome_email_ses_failed", extra={"errorCode": code})
    except Exception:
        safe_log(logger, "WARNING", "welcome_email_unexpected_error")

    return event
