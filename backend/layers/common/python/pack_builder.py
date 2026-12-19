"""Deterministic Accountant Pack builder (ZIP streaming to /tmp, ReportLab PDF, CSV index, README, and XLSX reuse)."""

from __future__ import annotations

import concurrent.futures
import csv
import html
import io
import os
import tempfile
import zipfile
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable

from botocore.exceptions import ClientError

from analytics import (
    _currency_sort_key,
    fmt_indian_currency,
    fmt_money,
    is_credit_document,
    ist_now,
    month_range,
    normalize_currency,
    parse_iso_date,
    resolve_relative_period,
    signed_expense_amount,
    to_decimal,
)
from config import DEFAULT_CURRENCY, EXPORT_DISCLAIMER
from export_workbook import build_xlsx_bytes, sanitize_csv_text
from filename_sanitize import (
    DeduplicatedPathAllocator,
    normalize_zip_extension,
    sanitize_pack_segment,
)
from validation import is_missing_gst_breakup

MAX_PACK_RANGE_DAYS = 366


class ZipSizeLimitError(RuntimeError):
    """Raised cleanly when an archive exceeds ExportMaxZipMB."""


def parse_accountant_pack_params(payload: dict[str, Any]) -> tuple[str, str, str, bool]:
    """
    Validate `{month | (from, to), status, includeImages}` for POST /exports/accountant-pack.
    Enforces max 366 days range and valid status ('CONFIRMED' | 'ALL').
    """
    if not isinstance(payload, dict):
        raise ValueError("Request body must be a JSON object.")

    raw_month = str(payload.get("month") or "").strip()
    raw_from = str(payload.get("from") or "").strip()
    raw_to = str(payload.get("to") or "").strip()

    if raw_month:
        if raw_from or raw_to:
            raise ValueError("Provide either 'month' or ('from' and 'to'), not both.")
        from_date, to_date = month_range(raw_month)
        d_from = parse_iso_date(from_date)
        d_to = parse_iso_date(to_date)
    elif raw_from or raw_to:
        if not (raw_from and raw_to):
            raise ValueError("Both 'from' and 'to' dates are required when specifying a range.")
        d_from = parse_iso_date(raw_from)
        d_to = parse_iso_date(raw_to)
        if d_to < d_from:
            raise ValueError("'to' date must be on or after 'from' date.")
        from_date, to_date = d_from.isoformat(), d_to.isoformat()
    else:
        period = resolve_relative_period("this month")
        from_date, to_date = period["from"], period["to"]
        d_from = parse_iso_date(from_date)
        d_to = parse_iso_date(to_date)

    if (d_to - d_from).days + 1 > MAX_PACK_RANGE_DAYS:
        raise ValueError(f"Date range cannot exceed {MAX_PACK_RANGE_DAYS} days.")

    status_filter = str(payload.get("status") or "CONFIRMED").strip().upper()
    if status_filter not in ("CONFIRMED", "ALL"):
        raise ValueError("status must be 'CONFIRMED' or 'ALL'.")

    raw_inc = payload.get("includeImages", True)
    if not isinstance(raw_inc, bool):
        raise ValueError("includeImages must be a boolean.")

    return from_date, to_date, status_filter, raw_inc


def sanitize_pdf_text(raw: Any) -> tuple[str, int]:
    """
    Replace characters that built-in Type1 Helvetica (WinAnsi/Latin-1) cannot render
    (e.g. Devanagari, emoji) with '?', returning `(sanitized_text, replacement_count)`.
    """
    text = "" if raw is None else str(raw)
    out_chars: list[str] = []
    replaced = 0
    for ch in text:
        code = ord(ch)
        if ch in ("\n", "\r", "\t"):
            out_chars.append(" ")
            continue
        if (0x20 <= code <= 0x7E) or (0xA0 <= code <= 0xFF):
            out_chars.append(ch)
        else:
            out_chars.append("?")
            replaced += 1
    return "".join(out_chars), replaced


def compute_pack_summary(
    items: list[dict[str, Any]],
    *,
    from_date: str,
    to_date: str,
    status_filter: str,
) -> dict[str, Any]:
    """
    Compute deterministic Decimal summary matching Dashboard & Feature 1 Excel totals:
    grossSpend, creditNotesTotal, netSpend, categories, GST breakup, missing breakup & needs attention.
    """
    cur_gross: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_credit: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_net: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_taxable: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_cgst: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_sgst: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_igst: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_cess: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_tax: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_counts: dict[str, int] = defaultdict(int)
    cat_net: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    cat_counts: dict[tuple[str, str], int] = defaultdict(int)
    vendor_net: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    vendor_counts: dict[tuple[str, str], int] = defaultdict(int)

    missing_breakup_count = 0
    needs_attention: list[dict[str, Any]] = []

    for exp in items:
        cur = normalize_currency(exp.get("currency"))
        cur_counts[cur] += 1
        amt_abs = abs(to_decimal(exp.get("total")) or Decimal("0"))
        signed_tot = signed_expense_amount(exp, "total") or Decimal("0")
        if is_credit_document(exp):
            cur_credit[cur] += amt_abs
        else:
            cur_gross[cur] += amt_abs
        cur_net[cur] += signed_tot

        cur_taxable[cur] += signed_expense_amount(exp, "taxableValue") or Decimal("0")
        cur_cgst[cur] += signed_expense_amount(exp, "cgst") or Decimal("0")
        cur_sgst[cur] += signed_expense_amount(exp, "sgst") or Decimal("0")
        cur_igst[cur] += signed_expense_amount(exp, "igst") or Decimal("0")
        cur_cess[cur] += signed_expense_amount(exp, "cess") or Decimal("0")
        cur_tax[cur] += signed_expense_amount(exp, "tax") or Decimal("0")

        cat = str(exp.get("category") or "").strip() or "Uncategorised"
        cat_net[(cur, cat)] += signed_tot
        cat_counts[(cur, cat)] += 1

        vname = str(exp.get("vendorName") or "Unknown").strip() or "Unknown"
        vendor_net[(cur, vname)] += signed_tot
        vendor_counts[(cur, vname)] += 1

        if is_missing_gst_breakup(exp):
            missing_breakup_count += 1

        issues = exp.get("issues") or []
        has_warn_err = any(
            isinstance(i, dict) and i.get("severity") in ("WARNING", "ERROR")
            for i in issues
        )
        missing_gstin = not (isinstance(exp.get("gstin"), str) and exp["gstin"].strip())
        if has_warn_err or missing_gstin or str(exp.get("status") or "") == "NEEDS_REVIEW":
            reasons = [str(i.get("code")) for i in issues if isinstance(i, dict) and i.get("code")]
            if missing_gstin and "MISSING_GSTIN" not in reasons:
                reasons.append("MISSING_GSTIN")
            if str(exp.get("status") or "") == "NEEDS_REVIEW" and "NEEDS_REVIEW" not in reasons:
                reasons.append("NEEDS_REVIEW")
            needs_attention.append(
                {
                    "expenseId": str(exp.get("expenseId") or ""),
                    "date": str(exp.get("invoiceDate") or ""),
                    "vendor": str(exp.get("vendorName") or "Unknown"),
                    "currency": cur,
                    "total": fmt_money(signed_tot),
                    "reasons": ", ".join(reasons[:4]),
                }
            )

    currencies = sorted(cur_counts.keys(), key=_currency_sort_key) or [DEFAULT_CURRENCY]
    currency_summaries = [
        {
            "currency": cur,
            "expenseCount": cur_counts[cur],
            "grossSpend": fmt_money(cur_gross[cur]),
            "grossSpendFormatted": fmt_indian_currency(cur_gross[cur], cur),
            "creditNotesTotal": fmt_money(cur_credit[cur]),
            "creditNotesFormatted": fmt_indian_currency(cur_credit[cur], cur),
            "netSpend": fmt_money(cur_net[cur]),
            "netSpendFormatted": fmt_indian_currency(cur_net[cur], cur),
            "taxableValue": fmt_money(cur_taxable[cur]),
            "cgst": fmt_money(cur_cgst[cur]),
            "sgst": fmt_money(cur_sgst[cur]),
            "igst": fmt_money(cur_igst[cur]),
            "cess": fmt_money(cur_cess[cur]),
            "totalTax": fmt_money(cur_tax[cur]),
            "totalTaxFormatted": fmt_indian_currency(cur_tax[cur], cur),
        }
        for cur in currencies
    ]

    categories_out = [
        {
            "currency": cur,
            "category": cat,
            "count": cat_counts[(cur, cat)],
            "netSpend": fmt_money(val),
            "netSpendFormatted": fmt_indian_currency(val, cur),
        }
        for (cur, cat), val in sorted(
            cat_net.items(),
            key=lambda kv: (_currency_sort_key(kv[0][0]), -kv[1], kv[0][1]),
        )
    ]

    vendors_out = [
        {
            "currency": cur,
            "vendor": ven,
            "count": vendor_counts[(cur, ven)],
            "netSpend": fmt_money(val),
            "netSpendFormatted": fmt_indian_currency(val, cur),
        }
        for (cur, ven), val in sorted(
            vendor_net.items(),
            key=lambda kv: (_currency_sort_key(kv[0][0]), -kv[1], kv[0][1]),
        )
    ]

    return {
        "period": {"from": from_date, "to": to_date},
        "statusFilter": status_filter,
        "expenseCount": len(items),
        "currencies": currency_summaries,
        "categories": categories_out,
        "topVendors": vendors_out[:15],
        "missingTaxBreakupCount": missing_breakup_count,
        "needsAttention": needs_attention,
        "disclaimer": EXPORT_DISCLAIMER,
    }


def render_summary_pdf_bytes(
    items: list[dict[str, Any]],
    *,
    from_date: str,
    to_date: str,
    status_filter: str,
    summary_data: dict[str, Any] | None = None,
) -> tuple[bytes, int]:
    """
    Generate a clean 1-2 page A4 Summary.pdf using ReportLab built-in Helvetica fonts.
    Returns `(pdf_bytes, non_latin_replaced_char_count)`.
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    data = summary_data or compute_pack_summary(
        items,
        from_date=from_date,
        to_date=to_date,
        status_filter=status_filter,
    )
    replaced_total = 0

    def _p_text(raw: Any) -> str:
        nonlocal replaced_total
        cleaned, cnt = sanitize_pdf_text(raw)
        replaced_total += cnt
        return cleaned

    def _para(raw: Any, style: Any) -> Paragraph:
        return Paragraph(html.escape(_p_text(raw)), style)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"Receipt Agent Accountant Pack {from_date} to {to_date}",
    )
    styles = getSampleStyleSheet()
    h1 = styles["Heading1"]
    h1.fontName = "Helvetica-Bold"
    h1.fontSize = 15
    h2 = styles["Heading2"]
    h2.fontName = "Helvetica-Bold"
    h2.fontSize = 11
    body = styles["BodyText"]
    body.fontName = "Helvetica"
    body.fontSize = 9
    body.leading = 12

    story: list[Any] = [
        _para("Receipt Agent - Accountant Pack Summary", h1),
        _para(
            f"Period: {from_date} to {to_date} | Status: {status_filter} | Expenses: {data['expenseCount']} | "
            f"Missing GST Breakup: {data['missingTaxBreakupCount']}",
            body,
        ),
        _para(f"Generated: {ist_now().strftime('%Y-%m-%d %H:%M IST')}", body),
        Spacer(1, 5 * mm),
        _para(f"Disclaimer: {EXPORT_DISCLAIMER}", body),
        Spacer(1, 5 * mm),
        _para("Currency & GST Summary", h2),
    ]

    cur_rows = [
        ["Currency", "Count", "Gross Spend", "Credit Notes", "Net Spend", "Extracted Tax"]
    ]
    for c in data["currencies"]:
        cur_rows.append(
            [
                _p_text(c["currency"]),
                str(c["expenseCount"]),
                _p_text(c["grossSpendFormatted"]),
                _p_text(c["creditNotesFormatted"]),
                _p_text(c["netSpendFormatted"]),
                _p_text(c["totalTaxFormatted"]),
            ]
        )
    t_cur = Table(cur_rows, repeatRows=1)
    t_cur.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EFF6FF")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
            ]
        )
    )
    story.extend([t_cur, Spacer(1, 5 * mm), _para("GST Breakup Totals", h2)])

    gst_rows = [["Currency", "Taxable Value", "CGST", "SGST", "IGST", "Cess", "Total Tax"]]
    for c in data["currencies"]:
        gst_rows.append(
            [
                _p_text(c["currency"]),
                _p_text(fmt_indian_currency(c["taxableValue"], c["currency"])),
                _p_text(fmt_indian_currency(c["cgst"], c["currency"])),
                _p_text(fmt_indian_currency(c["sgst"], c["currency"])),
                _p_text(fmt_indian_currency(c["igst"], c["currency"])),
                _p_text(fmt_indian_currency(c["cess"], c["currency"])),
                _p_text(c["totalTaxFormatted"]),
            ]
        )
    t_gst = Table(gst_rows, repeatRows=1)
    t_gst.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EFF6FF")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
            ]
        )
    )
    story.extend([t_gst, Spacer(1, 5 * mm), _para("Category Breakdown", h2)])

    cat_rows = [["Currency", "Category", "Count", "Net Spend"]]
    for row in data["categories"][:25]:
        cat_rows.append(
            [
                _p_text(row["currency"]),
                _p_text(row["category"][:36]),
                str(row["count"]),
                _p_text(row["netSpendFormatted"]),
            ]
        )
    if len(cat_rows) == 1:
        cat_rows.append(["-", "No expenses in period", "0", "0.00"])
    t_cat = Table(cat_rows, repeatRows=1)
    t_cat.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EFF6FF")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
            ]
        )
    )
    story.append(t_cat)

    top_vendors = data.get("topVendors") or []
    if top_vendors:
        story.extend([Spacer(1, 5 * mm), _para("Top Vendors", h2)])
        ven_rows = [["Currency", "Vendor", "Count", "Net Spend"]]
        for vr in top_vendors[:12]:
            ven_rows.append(
                [
                    _p_text(vr["currency"]),
                    _p_text(str(vr["vendor"])[:36]),
                    str(vr["count"]),
                    _p_text(vr["netSpendFormatted"]),
                ]
            )
        t_ven = Table(ven_rows, repeatRows=1)
        t_ven.setStyle(
            TableStyle(
                [
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EFF6FF")),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                    ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
                ]
            )
        )
        story.append(t_ven)

    attn = data.get("needsAttention") or []
    if attn:
        story.extend([Spacer(1, 5 * mm), _para(f"Needs Attention ({len(attn)} item(s))", h2)])
        attn_rows = [["Date", "Vendor", "Amount", "Flags"]]
        for item in attn[:20]:
            attn_rows.append(
                [
                    _p_text(item["date"] or "-"),
                    _p_text(str(item["vendor"])[:28]),
                    _p_text(f"{item['currency']} {item['total']}"),
                    _p_text(str(item["reasons"])[:38]),
                ]
            )
        t_attn = Table(attn_rows, repeatRows=1)
        t_attn.setStyle(
            TableStyle(
                [
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                    ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#FEF3C7")),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                ]
            )
        )
        story.append(t_attn)

    doc.build(story)
    return buf.getvalue(), replaced_total


def build_pack_index_csv_bytes(index_rows: list[dict[str, Any]]) -> bytes:
    """Build formula-injection-safe UTF-8 BOM index.csv mapping expenses to ZIP file paths."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["expenseId", "zipPath", "date", "vendor", "documentType", "currency", "total"])
    for r in index_rows:
        writer.writerow(
            [
                sanitize_csv_text(r.get("expenseId")),
                sanitize_csv_text(r.get("zipPath")),
                sanitize_csv_text(r.get("date")),
                sanitize_csv_text(r.get("vendor")),
                sanitize_csv_text(r.get("documentType")),
                sanitize_csv_text(r.get("currency")),
                r.get("total") if r.get("total") is not None else "",
            ]
        )
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _build_pack_readme_text(
    *,
    summary: dict[str, Any],
    included_images: int,
    missing_files: list[str],
    pdf_replaced_chars: int,
    include_images: bool,
) -> str:
    gen_ist = ist_now().strftime("%Y-%m-%d %H:%M:%S IST")
    lines = [
        "RECEIPT AGENT - ACCOUNTANT PACK",
        "================================",
        f"Period         : {summary['period']['from']} to {summary['period']['to']}",
        f"Status Filter  : {summary['statusFilter']}",
        f"Generated At   : {gen_ist}",
        f"Total Expenses : {summary['expenseCount']}",
        f"Images Included: {included_images}" if include_images else "Images Included: 0 (includeImages=false)",
        f"Missing Files  : {len(missing_files)}",
        f"Missing GST Breakup Count: {summary['missingTaxBreakupCount']}",
        "",
        "TOTALS BY CURRENCY",
    ]
    for cur in summary["currencies"]:
        lines.append(
            f"- {cur['currency']}: Gross {cur['grossSpendFormatted']} | "
            f"Credit Notes {cur['creditNotesFormatted']} | "
            f"Net {cur['netSpendFormatted']} | "
            f"Extracted Tax {cur['totalTaxFormatted']}"
        )
    lines.extend(
        [
            "",
            "CONTENTS",
            "- README.txt        : Pack overview, counts, and disclaimer.",
            "- GST_register.xlsx : Full Unicode Excel workbook (Summary, Expenses, GST register, LineItems, CategorySummary, Needs attention).",
            "- Summary.pdf       : Printable 1-2 page financial & GST summary.",
            "- index.csv         : Expense ID to ZIP file path mapping.",
            "- receipts/         : Original uploaded receipt files grouped by YYYY-MM/Category (CN_ prefix on credit notes).",
        ]
    )
    if missing_files:
        lines.append("- missing_files.txt : Receipts whose original files could not be retrieved from S3.")
    if pdf_replaced_chars > 0:
        lines.append(
            f"\nNote: Summary.pdf replaced {pdf_replaced_chars} non-Latin character(s) (such as Devanagari or emoji) "
            "with '?' due to built-in PDF font limits. GST_register.xlsx and index.csv retain full Unicode."
        )
    lines.extend(["", f"DISCLAIMER: {EXPORT_DISCLAIMER}", ""])
    return "\n".join(lines)


def build_accountant_pack_zip_to_path(
    *,
    output_zip_path: str,
    user_id: str,
    expenses: list[dict[str, Any]],
    receipts_by_id: dict[str, dict[str, Any]],
    bucket: str,
    s3_client: Any,
    from_date: str,
    to_date: str,
    status_filter: str,
    include_images: bool = True,
    max_zip_mb: int = 200,
    progress_cb: Callable[[int, str], None] | None = None,
) -> dict[str, Any]:
    """
    Build the Accountant Pack ZIP incrementally on disk at `output_zip_path` inside `/tmp`.
    Never loads all downloaded images or the full ZIP into RAM.
    """
    max_zip_bytes = max(1, int(max_zip_mb)) * 1024 * 1024
    summary = compute_pack_summary(
        expenses,
        from_date=from_date,
        to_date=to_date,
        status_filter=status_filter,
    )

    if progress_cb:
        progress_cb(15, "Generating GST_register.xlsx")
    xlsx_bytes = build_xlsx_bytes(
        expenses,
        from_date=from_date,
        to_date=to_date,
        status_filter=status_filter,
    )

    if progress_cb:
        progress_cb(25, "Generating Summary.pdf")
    pdf_bytes, pdf_replaced_chars = render_summary_pdf_bytes(
        expenses,
        from_date=from_date,
        to_date=to_date,
        status_filter=status_filter,
        summary_data=summary,
    )

    allocator = DeduplicatedPathAllocator()
    ordered = sorted(
        expenses,
        key=lambda e: (str(e.get("invoiceDate") or ""), str(e.get("expenseId") or "")),
    )

    index_rows: list[dict[str, Any]] = []
    missing_files: list[str] = []
    included_images = 0
    total_raw_bytes = len(xlsx_bytes) + len(pdf_bytes)

    def _check_budget(extra_bytes: int = 0) -> None:
        if total_raw_bytes + extra_bytes > max_zip_bytes:
            raise ZipSizeLimitError(f"Archive exceeds ExportMaxZipMB limit ({max_zip_mb} MB).")
        if os.path.exists(output_zip_path) and os.path.getsize(output_zip_path) > max_zip_bytes:
            raise ZipSizeLimitError(f"Archive exceeds ExportMaxZipMB limit ({max_zip_mb} MB).")

    _check_budget(0)

    def _download_original_to_temp(s3_key: str, tmp_dir: str, idx: int) -> tuple[str | None, str | None]:
        dest = os.path.join(tmp_dir, f"dl_{idx}.bin")
        try:
            obj = s3_client.get_object(Bucket=bucket, Key=s3_key)
            body = obj["Body"]
            with open(dest, "wb") as fh:
                while True:
                    chunk = body.read(256 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
            return dest, None
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code") or "S3_ERROR")
            return None, code
        except Exception as exc:
            return None, type(exc).__name__

    with tempfile.TemporaryDirectory(dir=os.path.dirname(output_zip_path) or None) as dl_tmp:
        with zipfile.ZipFile(
            output_zip_path,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
            allowZip64=True,
        ) as zf:
            zf.writestr("GST_register.xlsx", xlsx_bytes)
            zf.writestr("Summary.pdf", pdf_bytes)

            if include_images and ordered:
                if progress_cb:
                    progress_cb(35, f"Packaging {len(ordered)} original receipt(s)")

                # Process in small concurrent batches so at most 4 temp files exist on disk at once.
                batch_size = 4
                for start in range(0, len(ordered), batch_size):
                    chunk_items = ordered[start : start + batch_size]
                    futures: dict[int, tuple[dict[str, Any], str, Any]] = {}

                    with concurrent.futures.ThreadPoolExecutor(max_workers=batch_size) as pool:
                        for offset, exp in enumerate(chunk_items):
                            global_idx = start + offset
                            rec_id = str(exp.get("receiptId") or "").strip()
                            exp_id = str(exp.get("expenseId") or "")
                            if not rec_id:
                                index_rows.append(
                                    {
                                        "expenseId": exp_id,
                                        "zipPath": "",
                                        "date": str(exp.get("invoiceDate") or ""),
                                        "vendor": str(exp.get("vendorName") or ""),
                                        "documentType": str(exp.get("documentType") or "INVOICE"),
                                        "currency": normalize_currency(exp.get("currency")),
                                        "total": fmt_money(signed_expense_amount(exp, "total") or Decimal("0")),
                                    }
                                )
                                continue

                            rec = receipts_by_id.get(rec_id) or {}
                            s3_key = str(rec.get("s3Key") or "").strip()
                            # Strictly archive ORIGINAL uploads/ file (never processed/preprocessed).
                            if not s3_key or not s3_key.startswith(f"uploads/{user_id}/"):
                                missing_files.append(f"{exp_id} | {rec_id} | {s3_key or 'MISSING_KEY'} | ORIGINAL_KEY_UNAVAILABLE")
                                index_rows.append(
                                    {
                                        "expenseId": exp_id,
                                        "zipPath": "",
                                        "date": str(exp.get("invoiceDate") or ""),
                                        "vendor": str(exp.get("vendorName") or ""),
                                        "documentType": str(exp.get("documentType") or "INVOICE"),
                                        "currency": normalize_currency(exp.get("currency")),
                                        "total": fmt_money(signed_expense_amount(exp, "total") or Decimal("0")),
                                    }
                                )
                                continue

                            fut = pool.submit(_download_original_to_temp, s3_key, dl_tmp, global_idx)
                            futures[global_idx] = (exp, s3_key, fut)

                        for g_idx in sorted(futures.keys()):
                            exp, s3_key, fut = futures[g_idx]
                            exp_id = str(exp.get("expenseId") or "")
                            rec_id = str(exp.get("receiptId") or "")
                            rec = receipts_by_id.get(rec_id) or {}
                            local_path, err_code = fut.result()
                            if not local_path:
                                missing_files.append(f"{exp_id} | {rec_id} | {s3_key} | {err_code or 'READ_FAILED'}")
                                index_rows.append(
                                    {
                                        "expenseId": exp_id,
                                        "zipPath": "",
                                        "date": str(exp.get("invoiceDate") or ""),
                                        "vendor": str(exp.get("vendorName") or ""),
                                        "documentType": str(exp.get("documentType") or "INVOICE"),
                                        "currency": normalize_currency(exp.get("currency")),
                                        "total": fmt_money(signed_expense_amount(exp, "total") or Decimal("0")),
                                    }
                                )
                                continue

                            try:
                                file_size = os.path.getsize(local_path)
                                _check_budget(file_size)
                                total_raw_bytes += file_size

                                inv_date = str(exp.get("invoiceDate") or "undated")[:10]
                                month_seg = inv_date[:7] if len(inv_date) >= 7 and inv_date[4] == "-" else "undated"
                                cat_seg = str(exp.get("category") or "Uncategorised")
                                prefix = "CN_" if is_credit_document(exp) else ""
                                vendor_seg = sanitize_pack_segment(exp.get("vendorName"), fallback="vendor", max_len=50)
                                inv_seg = sanitize_pack_segment(exp.get("invoiceNumber"), fallback=exp_id[:12] or "noinv", max_len=30)
                                stem = f"{prefix}{inv_date}_{vendor_seg}_{inv_seg}"
                                ext = normalize_zip_extension(rec.get("contentType"), s3_key)
                                zip_path = allocator.allocate(["receipts", month_seg, cat_seg], stem, ext)

                                zf.write(local_path, arcname=zip_path)
                                _check_budget(0)
                                included_images += 1
                                index_rows.append(
                                    {
                                        "expenseId": exp_id,
                                        "zipPath": zip_path,
                                        "date": str(exp.get("invoiceDate") or ""),
                                        "vendor": str(exp.get("vendorName") or ""),
                                        "documentType": str(exp.get("documentType") or "INVOICE"),
                                        "currency": normalize_currency(exp.get("currency")),
                                        "total": fmt_money(signed_expense_amount(exp, "total") or Decimal("0")),
                                    }
                                )
                            finally:
                                if os.path.exists(local_path):
                                    os.remove(local_path)

                    if progress_cb:
                        pct = 35 + int(50 * min(1.0, (start + len(chunk_items)) / max(1, len(ordered))))
                        progress_cb(pct, f"Packaged {min(len(ordered), start + len(chunk_items))}/{len(ordered)} receipts")
            else:
                for exp in ordered:
                    index_rows.append(
                        {
                            "expenseId": str(exp.get("expenseId") or ""),
                            "zipPath": "",
                            "date": str(exp.get("invoiceDate") or ""),
                            "vendor": str(exp.get("vendorName") or ""),
                            "documentType": str(exp.get("documentType") or "INVOICE"),
                            "currency": normalize_currency(exp.get("currency")),
                            "total": fmt_money(signed_expense_amount(exp, "total") or Decimal("0")),
                        }
                    )

            index_csv_bytes = build_pack_index_csv_bytes(index_rows)
            _check_budget(len(index_csv_bytes))
            zf.writestr("index.csv", index_csv_bytes)

            if missing_files:
                missing_txt = (
                    "The following receipt originals could not be archived into this pack:\n"
                    "expenseId | receiptId | expectedKey | reason\n"
                    + "\n".join(missing_files)
                    + "\n"
                ).encode("utf-8")
                zf.writestr("missing_files.txt", missing_txt)

            readme_bytes = _build_pack_readme_text(
                summary=summary,
                included_images=included_images,
                missing_files=missing_files,
                pdf_replaced_chars=pdf_replaced_chars,
                include_images=include_images,
            ).encode("utf-8")
            zf.writestr("README.txt", readme_bytes)

    _check_budget(0)
    return {
        "expenseCount": len(expenses),
        "includedImagesCount": included_images,
        "missingFilesCount": len(missing_files),
        "pdfReplacedChars": pdf_replaced_chars,
        "sizeBytes": os.path.getsize(output_zip_path),
    }
