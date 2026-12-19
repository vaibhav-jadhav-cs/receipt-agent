"""Unified notification module supporting always-on in-app Insights and optional SES email digests."""

from __future__ import annotations

import html
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

from analytics import fmt_indian_currency, ist_today, to_decimal
from config import (
    DIGEST_ALERT_TYPES,
    get_alert_price_increase_min_inr,
    get_frontend_base_url,
    get_sender_email,
    get_ses_region,
)
from db import (
    get_user_prefs,
    increment_daily_digest_counter,
    mark_insights_notified,
    query_user_insights,
    record_user_email_status,
)
from utils import get_logger

logger = get_logger(__name__)

_THROTTLE_CODES = frozenset({"Throttling", "ThrottlingException", "TooManyRequestsException"})


def get_ses_client(region: str | None = None) -> Any:
    return boto3.client("ses", region_name=region or get_ses_region())


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def send_ses_email_safe(
    *,
    sender: str,
    recipient: str,
    subject: str,
    body_text: str,
    body_html: str | None = None,
    ses_region: str | None = None,
    ses_client: Any | None = None,
) -> str:
    """
    Send an email via Amazon SES without endless retries.
    Handles MessageRejected (sandbox/unverified) and throttling cleanly and returns status string.
    """
    if not sender or not recipient:
        return "NOT_CONFIGURED"

    client = ses_client or get_ses_client(ses_region)
    body_payload: dict[str, Any] = {
        "Text": {"Data": body_text, "Charset": "UTF-8"},
    }
    if body_html:
        body_payload["Html"] = {"Data": body_html, "Charset": "UTF-8"}

    try:
        client.send_email(
            Source=sender,
            Destination={"ToAddresses": [recipient]},
            Message={
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": body_payload,
            },
        )
        return "SENT"
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code") or "")
        if code == "MessageRejected":
            return "SES_REJECTED"
        if code in _THROTTLE_CODES:
            return "SES_THROTTLED"
        return f"SES_ERROR:{code or 'UNKNOWN'}"
    except Exception:
        return "SES_ERROR"


def _settings_link() -> str:
    return f"{get_frontend_base_url()}/?page=settings"


def filter_digest_eligible_insights(
    insights: list[dict[str, Any]],
    prefs: dict[str, Any] | None,
    *,
    price_increase_min_inr: Decimal | None = None,
) -> list[dict[str, Any]]:
    """
    Return active, unnotified insights eligible for today's email digest according to user prefs:
    - WARRANTY_EXPIRING: urgent (daysLeft <= 7 or WARNING)
    - REFUND_OVERDUE
    - BUDGET_EXCEEDED
    - POSSIBLE_DUPLICATE_PAYMENT
    - PRICE_INCREASE: rupeeImpact >= threshold
    """
    alert_types_cfg = (prefs or {}).get("alertTypes") or {}
    min_impact = (
        price_increase_min_inr
        if price_increase_min_inr is not None
        else get_alert_price_increase_min_inr()
    )

    eligible: list[dict[str, Any]] = []
    for ins in insights:
        if bool(ins.get("dismissed", False)):
            continue
        if ins.get("notifiedAt"):
            continue
        itype = str(ins.get("type") or "").upper()
        if itype not in DIGEST_ALERT_TYPES:
            continue
        if itype in alert_types_cfg and not bool(alert_types_cfg.get(itype, True)):
            continue

        data = ins.get("data") or {}
        if itype == "WARRANTY_EXPIRING":
            days_left = data.get("daysLeft")
            try:
                days_int = int(days_left) if days_left is not None else 999
            except (TypeError, ValueError):
                days_int = 999
            if days_int > 7 and str(ins.get("severity") or "").upper() != "WARNING":
                continue
        elif itype == "PRICE_INCREASE":
            impact = to_decimal(data.get("rupeeImpact")) or Decimal("0")
            if impact < min_impact:
                continue

        eligible.append(ins)

    return eligible


def render_alert_digest_email(
    insights: list[dict[str, Any]],
    *,
    today_str: str,
) -> tuple[str, str, str]:
    """Render subject, plain-text, and escaped inline-CSS table HTML for the daily alert digest."""
    subject = f"Receipt Agent daily alert digest ({len(insights)} update{'s' if len(insights) != 1 else ''})"
    settings_url = _settings_link()

    text_lines = [
        f"Receipt Agent Daily Alert Digest - {today_str}",
        "",
        f"You have {len(insights)} new alert(s):",
        "",
    ]
    rows_html: list[str] = []

    for ins in insights:
        itype = str(ins.get("type") or "ALERT")
        sev = str(ins.get("severity") or "INFO")
        data = ins.get("data") or {}
        title = str(data.get("title") or itype)
        msg = str(data.get("message") or "")
        text_lines.append(f"- [{sev}] {title}: {msg}")

        badge_bg = "#fee2e2" if sev == "WARNING" else "#dbeafe"
        badge_fg = "#991b1b" if sev == "WARNING" else "#1e40af"
        rows_html.append(
            f"""
            <tr>
              <td style="padding:12px 14px;border-bottom:1px solid #e5e7eb;vertical-align:top;">
                <span style="display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;background:{badge_bg};color:{badge_fg};margin-bottom:6px;">
                  {_esc(sev)} &middot; {_esc(itype.replace('_', ' '))}
                </span>
                <div style="font-size:14px;font-weight:600;color:#111827;margin-bottom:4px;">{_esc(title)}</div>
                <div style="font-size:13px;color:#374151;line-height:1.45;">{_esc(msg)}</div>
              </td>
            </tr>"""
        )

    text_lines.extend(
        [
            "",
            "You received this digest because Daily Alert Digest emails are enabled in Receipt Agent.",
            f"Manage your notification preferences in Settings: {settings_url}",
        ]
    )

    body_html = f"""<!doctype html>
<html lang="en">
<body style="margin:0;padding:0;background:#f3f4f6;font-family:Arial,Helvetica,sans-serif;color:#111827;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f3f4f6;padding:20px 10px;">
    <tr>
      <td align="center">
        <table role="presentation" width="600" cellspacing="0" cellpadding="0" style="max-width:600px;width:100%;background:#ffffff;border-radius:10px;border:1px solid #e5e7eb;overflow:hidden;">
          <tr>
            <td style="background:#1d4ed8;color:#ffffff;padding:18px 20px;">
              <div style="font-size:18px;font-weight:700;">Receipt Agent</div>
              <div style="font-size:13px;opacity:0.9;margin-top:4px;">Daily Alert Digest &middot; {_esc(today_str)}</div>
            </td>
          </tr>
          {''.join(rows_html)}
          <tr>
            <td style="padding:14px 20px;background:#f9fafb;font-size:12px;color:#6b7280;line-height:1.5;">
              You received this digest because daily alert digest emails are enabled for your verified Receipt Agent account.<br />
              <a href="{_esc(settings_url)}" style="color:#1d4ed8;text-decoration:underline;">Manage notification preferences in Settings</a>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    return subject, "\n".join(text_lines), body_html


def send_daily_alert_digest_for_user(
    user_id: str,
    *,
    now_iso: str,
    insights_table: str,
    prefs_table: str,
    usage_counters_table: str = "",
    sender_email: str | None = None,
    ses_region: str | None = None,
    ses_client: Any | None = None,
    price_increase_min_inr: Decimal | None = None,
) -> dict[str, Any]:
    """
    Send at most ONE consolidated alert digest email per user per IST day, containing
    only active unnotified insights. Marks included insights with `notifiedAt`.
    """
    today_ist = ist_today()
    today_str = today_ist.isoformat()
    sender = sender_email if sender_email is not None else get_sender_email()
    if not sender:
        return {"status": "EMAIL_DISABLED", "insightCount": 0}

    prefs = get_user_prefs(prefs_table, user_id)
    if not prefs:
        return {"status": "NO_PREFS", "insightCount": 0}
    if not bool(prefs.get("alertDigestOptIn", prefs.get("reminderOptIn", True))):
        return {"status": "OPTED_OUT", "insightCount": 0}

    recipient = str(prefs.get("email") or "").strip()
    if not recipient:
        return {"status": "NO_EMAIL", "insightCount": 0}

    if prefs.get("lastDigestDate") == today_str:
        return {"status": "ALREADY_SENT_TODAY", "insightCount": 0}

    all_insights = query_user_insights(insights_table, user_id, include_dismissed=False)
    eligible = filter_digest_eligible_insights(
        all_insights,
        prefs,
        price_increase_min_inr=price_increase_min_inr,
    )
    if not eligible:
        return {"status": "EMPTY_SKIPPED", "insightCount": 0}

    counters_tbl = usage_counters_table or os.environ.get("USAGE_COUNTERS_TABLE", "").strip()
    if counters_tbl:
        ttl = int((datetime.now(timezone.utc) + timedelta(days=3)).timestamp())
        allowed = increment_daily_digest_counter(
            counters_tbl,
            user_id,
            today_str,
            max_per_day=1,
            ttl_epoch=ttl,
        )
        if not allowed:
            return {"status": "ALREADY_SENT_TODAY", "insightCount": 0}

    subject, body_text, body_html = render_alert_digest_email(eligible, today_str=today_str)
    status = send_ses_email_safe(
        sender=sender,
        recipient=recipient,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        ses_region=ses_region,
        ses_client=ses_client,
    )

    record_user_email_status(
        prefs_table,
        user_id,
        status=status,
        sent_at=now_iso,
        last_digest_date=today_str,
    )
    if status == "SENT":
        mark_insights_notified(
            insights_table,
            user_id,
            [str(ins.get("insightId") or "") for ins in eligible],
            now_iso,
        )

    logger.info(
        "Processed daily alert digest",
        extra={
            "userId": user_id,
            "emailStatus": status,
            "insightCount": len(eligible),
        },
    )
    return {"status": status, "insightCount": len(eligible)}


def _format_month_label(ym: str) -> str:
    try:
        dt = datetime.strptime(f"{ym}-01", "%Y-%m-%d")
        return dt.strftime("%B %Y")
    except ValueError:
        return ym


def render_monthly_summary_email(report: dict[str, Any]) -> tuple[str, str, str]:
    """
    Build subject (zero amount digits), plain-text, and escaped inline-CSS table HTML
    for the monthly expense & tax summary email.
    """
    ym = str(report.get("month") or "")
    month_label = _format_month_label(ym)
    subject = f"Your Receipt Agent summary for {month_label}"
    settings_url = _settings_link()

    narrative = str(report.get("narrative") or "")
    currencies = list(report.get("currencies") or [])
    review_backlog = int(report.get("reviewBacklogCount") or 0)
    uncategorised = int(report.get("uncategorisedCount") or 0)
    missing_breakup = int(report.get("missingTaxBreakupCount") or 0)
    refunds = report.get("refundsSummary") or {}
    warranties_30d = list(report.get("warrantiesExpiringNext30Days") or [])
    price_changes = list(report.get("topPriceChanges") or [])
    budgets_alerts = list(report.get("budgetsNearOrExceeded") or [])
    insights = list(report.get("topInsights") or [])

    text_lines: list[str] = [
        f"Receipt Agent Monthly Summary - {month_label} ({ym})",
        "",
        narrative,
        "",
        "SPEND SUMMARY (per currency):",
    ]
    currency_rows_html: list[str] = []
    for c in currencies:
        cur = str(c.get("currency") or "INR")
        net_fmt = str(c.get("netSpendFormatted") or fmt_indian_currency(c.get("netSpend"), cur))
        gross_fmt = str(c.get("grossSpendFormatted") or fmt_indian_currency(c.get("grossSpend"), cur))
        cn_fmt = str(c.get("creditNotesTotalFormatted") or fmt_indian_currency(c.get("creditNotesTotal"), cur))
        gst_fmt = str(c.get("totalTaxFormatted") or fmt_indian_currency(c.get("totalTax"), cur))
        chg_pct = c.get("changePercent")
        chg_txt = f"{chg_pct}% vs prior month" if chg_pct is not None else "No prior month spend"
        text_lines.append(
            f"- {cur}: Net {net_fmt} (Gross {gross_fmt}, Credits {cn_fmt}, GST/Tax {gst_fmt}) - {chg_txt}"
        )
        currency_rows_html.append(
            f"""
            <tr>
              <td style="padding:8px;border-bottom:1px solid #e5e7eb;font-weight:700;">{_esc(cur)}</td>
              <td style="padding:8px;border-bottom:1px solid #e5e7eb;">{_esc(net_fmt)}</td>
              <td style="padding:8px;border-bottom:1px solid #e5e7eb;">{_esc(gross_fmt)}</td>
              <td style="padding:8px;border-bottom:1px solid #e5e7eb;">{_esc(cn_fmt)}</td>
              <td style="padding:8px;border-bottom:1px solid #e5e7eb;">{_esc(gst_fmt)}</td>
              <td style="padding:8px;border-bottom:1px solid #e5e7eb;color:#4b5563;">{_esc(chg_txt)}</td>
            </tr>"""
        )

    cat_rows_html: list[str] = []
    top_categories = list(report.get("topCategories") or [])
    if top_categories:
        text_lines.append("\nTOP CATEGORIES:")
    for row in top_categories[:5]:
        cur = str(row.get("currency") or "INR")
        amt_fmt = fmt_indian_currency(row.get("total"), cur)
        text_lines.append(f"- {row.get('category')}: {amt_fmt} ({row.get('count')} bills)")
        cat_rows_html.append(
            f"<tr><td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;'>{_esc(row.get('category'))}</td>"
            f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;text-align:right;'>{_esc(amt_fmt)}</td></tr>"
        )

    vendor_rows_html: list[str] = []
    top_vendors = list(report.get("topVendors") or [])
    if top_vendors:
        text_lines.append("\nTOP VENDORS:")
    for row in top_vendors[:5]:
        cur = str(row.get("currency") or "INR")
        amt_fmt = fmt_indian_currency(row.get("total"), cur)
        text_lines.append(f"- {row.get('vendorName')}: {amt_fmt} ({row.get('count')} bills)")
        vendor_rows_html.append(
            f"<tr><td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;'>{_esc(row.get('vendorName'))}</td>"
            f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;text-align:right;'>{_esc(amt_fmt)}</td></tr>"
        )

    text_lines.extend(
        [
            "",
            f"Needs review backlog: {review_backlog} | Uncategorised: {uncategorised} | Missing GST breakup: {missing_breakup}",
            f"Pending refunds: {refunds.get('pendingCount', 0)} (Overdue: {refunds.get('overdueCount', 0)})",
            f"Warranties expiring in next 30 days: {len(warranties_30d)}",
        ]
    )

    if budgets_alerts:
        text_lines.append("\nBUDGET ALERTS:")
        for b in budgets_alerts:
            text_lines.append(
                f"- {b.get('label')}: {b.get('percent')}% used ({fmt_indian_currency(b.get('spent'), b.get('currency', 'INR'))} of {fmt_indian_currency(b.get('limit'), b.get('currency', 'INR'))}) [{b.get('status')}]"
            )

    if price_changes:
        text_lines.append("\nTOP PRICE CHANGES:")
        for p in price_changes[:3]:
            text_lines.append(
                f"- {p.get('displayName')}: {fmt_indian_currency(p.get('latestUnitPrice'), p.get('currency', 'INR'))} ({p.get('changePercent')}%, {p.get('baseUnitLabel')})"
            )

    if insights:
        text_lines.append("\nTOP ACTIVE INSIGHTS:")
        for ins in insights[:5]:
            text_lines.append(f"- {ins.get('title')}: {ins.get('message')}")

    text_lines.extend(
        [
            "",
            "You received this summary because Monthly Summary emails are enabled in Receipt Agent.",
            f"Manage preferences in Settings: {settings_url}",
        ]
    )

    extra_blocks: list[str] = []
    if budgets_alerts:
        b_items = "".join(
            f"<li><strong>{_esc(b.get('label'))}</strong> ({_esc(b.get('status'))}): {_esc(b.get('percent'))}% used</li>"
            for b in budgets_alerts
        )
        extra_blocks.append(f"<h3 style='font-size:15px;margin:14px 0 6px;'>Budgets Near / Exceeded</h3><ul style='margin:0;padding-left:18px;font-size:13px;'>{b_items}</ul>")

    if warranties_30d:
        w_items = "".join(
            f"<li><strong>{_esc(w.get('itemDescription'))}</strong> &middot; expires {_esc(w.get('expiresOn'))}</li>"
            for w in warranties_30d[:5]
        )
        extra_blocks.append(f"<h3 style='font-size:15px;margin:14px 0 6px;'>Warranties Expiring (Next 30 Days)</h3><ul style='margin:0;padding-left:18px;font-size:13px;'>{w_items}</ul>")

    if price_changes:
        p_items = "".join(
            f"<li><strong>{_esc(p.get('displayName'))}</strong>: {_esc(fmt_indian_currency(p.get('latestUnitPrice'), p.get('currency', 'INR')))} ({_esc(p.get('changePercent'))}%)</li>"
            for p in price_changes[:3]
        )
        extra_blocks.append(f"<h3 style='font-size:15px;margin:14px 0 6px;'>Notable Price Changes</h3><ul style='margin:0;padding-left:18px;font-size:13px;'>{p_items}</ul>")

    if insights:
        i_items = "".join(
            f"<li><strong>{_esc(ins.get('title'))}</strong>: {_esc(ins.get('message'))}</li>"
            for ins in insights[:5]
        )
        extra_blocks.append(f"<h3 style='font-size:15px;margin:14px 0 6px;'>Top Active Insights</h3><ul style='margin:0;padding-left:18px;font-size:13px;'>{i_items}</ul>")

    body_html = f"""<!doctype html>
<html lang="en">
<body style="margin:0;padding:0;background:#f3f4f6;font-family:Arial,Helvetica,sans-serif;color:#111827;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f3f4f6;padding:20px 10px;">
    <tr>
      <td align="center">
        <table role="presentation" width="640" cellspacing="0" cellpadding="0" style="max-width:640px;width:100%;background:#ffffff;border-radius:10px;border:1px solid #e5e7eb;overflow:hidden;">
          <tr>
            <td style="background:#1e3a8a;color:#ffffff;padding:18px 20px;">
              <div style="font-size:18px;font-weight:700;">Receipt Agent</div>
              <div style="font-size:14px;opacity:0.92;margin-top:4px;">Monthly Summary &middot; {_esc(month_label)}</div>
            </td>
          </tr>
          <tr>
            <td style="padding:18px 20px;">
              <p style="margin:0 0 14px;font-size:14px;line-height:1.5;color:#1f2937;background:#eff6ff;padding:12px;border-radius:6px;">
                {_esc(narrative)}
              </p>

              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;font-size:13px;margin-bottom:14px;">
                <thead>
                  <tr style="background:#f9fafb;text-align:left;">
                    <th style="padding:8px;border-bottom:1px solid #d1d5db;">Currency</th>
                    <th style="padding:8px;border-bottom:1px solid #d1d5db;">Net Spend</th>
                    <th style="padding:8px;border-bottom:1px solid #d1d5db;">Gross</th>
                    <th style="padding:8px;border-bottom:1px solid #d1d5db;">Credits</th>
                    <th style="padding:8px;border-bottom:1px solid #d1d5db;">GST/Tax</th>
                    <th style="padding:8px;border-bottom:1px solid #d1d5db;">vs Prior Month</th>
                  </tr>
                </thead>
                <tbody>
                  {''.join(currency_rows_html)}
                </tbody>
              </table>

              <p style="margin:0 0 12px;font-size:12px;color:#4b5563;">
                Review backlog: <strong>{review_backlog}</strong> &middot;
                Uncategorised: <strong>{uncategorised}</strong> &middot;
                Missing GST breakup: <strong>{missing_breakup}</strong> &middot;
                Pending refunds: <strong>{int(refunds.get('pendingCount', 0))}</strong> (Overdue: <strong>{int(refunds.get('overdueCount', 0))}</strong>)
              </p>

              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin-bottom:10px;">
                <tr>
                  <td width="49%" valign="top" style="padding-right:8px;">
                    <h3 style="font-size:14px;margin:0 0 6px;">Top Categories</h3>
                    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;font-size:12px;">
                      {''.join(cat_rows_html) or '<tr><td style="color:#6b7280;">None</td></tr>'}
                    </table>
                  </td>
                  <td width="49%" valign="top" style="padding-left:8px;">
                    <h3 style="font-size:14px;margin:0 0 6px;">Top Vendors</h3>
                    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;font-size:12px;">
                      {''.join(vendor_rows_html) or '<tr><td style="color:#6b7280;">None</td></tr>'}
                    </table>
                  </td>
                </tr>
              </table>

              {''.join(extra_blocks)}
            </td>
          </tr>
          <tr>
            <td style="padding:14px 20px;background:#f9fafb;font-size:12px;color:#6b7280;line-height:1.5;">
              You received this email because Monthly Summary emails are enabled for your verified Receipt Agent account.<br />
              <a href="{_esc(settings_url)}" style="color:#1d4ed8;text-decoration:underline;">Manage preferences in Settings</a>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    return subject, "\n".join(text_lines), body_html
