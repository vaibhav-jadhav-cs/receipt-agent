"""Deterministic CSV and Excel (openpyxl) accounting export builders.

All monetary calculations strictly use Decimal math and never mix distinct currencies.
All untrusted text cells in CSV and XLSX are protected against spreadsheet formula injection.
"""

from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

Workbook: Any = None
Alignment: Any = None
Font: Any = None
PatternFill: Any = None
get_column_letter: Any = None


def _ensure_openpyxl() -> None:
    global Workbook, Alignment, Font, PatternFill, get_column_letter
    if Workbook is None:
        from openpyxl import Workbook as _Wb
        from openpyxl.styles import Alignment as _Align, Font as _Font, PatternFill as _Fill
        from openpyxl.utils import get_column_letter as _Gcl

        Workbook = _Wb
        Alignment = _Align
        Font = _Font
        PatternFill = _Fill
        get_column_letter = _Gcl

from analytics import (
    _currency_sort_key,
    fmt_indian_currency,
    fmt_indian_number,
    fmt_money,
    is_credit_document,
    ist_now,
    normalize_currency,
    signed_expense_amount,
    to_decimal,
)
from config import DEFAULT_CURRENCY, EXPORT_DISCLAIMER
from validation import is_missing_gst_breakup

INDIAN_CURRENCY_FORMAT = '[>=100000]##,##,##0.00;#,##0.00'
_FORMULA_TRIGGER_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_QUANT_2DP = Decimal("0.01")
_INVALID_XML_SURROGATE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]")


def _clean_export_str(val: Any) -> str:
    """Strip lone UTF-16 surrogates and illegal XML control chars from untrusted export strings."""
    if val is None:
        return ""
    return _INVALID_XML_SURROGATE_RE.sub("", str(val))


def sanitize_filename_part(raw: str) -> str:
    """Keep strictly letters, digits, hyphens, and underscores for safe download filenames."""
    return re.sub(r"[^A-Za-z0-9_-]", "", raw or "") or "export"


def sanitize_csv_text(val: Any) -> str:
    """
    Neutralize spreadsheet formula injection on text cells only.
    Numeric cells must NOT pass through this helper so negative numbers stay valid.
    """
    if val is None:
        return ""
    text = _clean_export_str(val)
    if text.startswith(_FORMULA_TRIGGER_PREFIXES):
        return f"'{text}"
    return text


def _dec_or_none(val: Any) -> Decimal | None:
    dec = to_decimal(val)
    if dec is None:
        return None
    return dec.quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)


def _money_str_or_empty(val: Any) -> str:
    dec = to_decimal(val)
    if dec is None:
        return ""
    return fmt_money(dec)


def _parse_date_obj(raw: Any) -> date | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return date.fromisoformat(raw.strip()[:10])
    except ValueError:
        return None


def _expense_sort_key(exp: dict[str, Any]) -> tuple[tuple[int, str], str, str, str]:
    cur = normalize_currency(exp.get("currency"))
    return (
        _currency_sort_key(cur),
        str(exp.get("invoiceDate") or ""),
        str(exp.get("createdAt") or ""),
        str(exp.get("expenseId") or ""),
    )


def _signed_dec_or_none(exp: dict[str, Any], field: str) -> Decimal | None:
    dec = signed_expense_amount(exp, field)
    if dec is None:
        return None
    return dec.quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)


def _signed_money_str_or_empty(exp: dict[str, Any], field: str) -> str:
    dec = signed_expense_amount(exp, field)
    if dec is None:
        return ""
    return fmt_money(dec)


def build_expense_flags(exp: dict[str, Any]) -> list[str]:
    """Collect accountant-relevant flags (issue codes + MISSING_GSTIN + taxableValueDerived + documentType)."""
    flags: list[str] = []
    seen: set[str] = set()

    def _add(flag: str) -> None:
        if flag and flag not in seen:
            seen.add(flag)
            flags.append(flag)

    if is_credit_document(exp):
        _add(str(exp.get("documentType") or "CREDIT_NOTE").strip().upper())

    gstin = str(exp.get("gstin") or "").strip()
    if not gstin:
        _add("MISSING_GSTIN")

    for issue in exp.get("issues") or []:
        if isinstance(issue, dict) and issue.get("code"):
            _add(str(issue["code"]))

    if exp.get("taxableValueDerived"):
        _add("taxableValueDerived")

    return flags


def filter_for_export_status(
    items: list[dict[str, Any]],
    status_filter: str,
) -> tuple[list[dict[str, Any]], int, int]:
    """
    Filter expenses by export status ('CONFIRMED' or 'ALL').
    Returns `(matching_items, excluded_needs_review_count, excluded_not_confirmed_count)`.
    """
    normalized_status = status_filter.strip().upper()
    if normalized_status == "ALL":
        return list(items), 0, 0

    matched: list[dict[str, Any]] = []
    excluded_needs_review = 0
    excluded_not_confirmed = 0
    for item in items:
        st = str(item.get("status") or "").upper()
        if st == "CONFIRMED":
            matched.append(item)
        else:
            excluded_not_confirmed += 1
            if st == "NEEDS_REVIEW":
                excluded_needs_review += 1
    return matched, excluded_needs_review, excluded_not_confirmed


def build_export_preview(
    items: list[dict[str, Any]],
    *,
    from_date: str,
    to_date: str,
    status_filter: str,
    excluded_needs_review_count: int,
    excluded_not_confirmed_count: int,
) -> dict[str, Any]:
    """Compute preview totals per currency, missing GST breakup count, and CA Filing Readiness counts."""
    from ca_filing_workbook import compute_filing_readiness

    cur_counts: dict[str, int] = defaultdict(int)
    cur_spend: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_tax: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_taxable: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_cgst: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_sgst: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_igst: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cur_cess: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))

    missing_breakup_count = 0
    for exp in items:
        cur = normalize_currency(exp.get("currency"))
        cur_counts[cur] += 1
        cur_spend[cur] += signed_expense_amount(exp, "total") or Decimal("0")
        cur_tax[cur] += signed_expense_amount(exp, "tax") or Decimal("0")
        cur_taxable[cur] += signed_expense_amount(exp, "taxableValue") or Decimal("0")
        cur_cgst[cur] += signed_expense_amount(exp, "cgst") or Decimal("0")
        cur_sgst[cur] += signed_expense_amount(exp, "sgst") or Decimal("0")
        cur_igst[cur] += signed_expense_amount(exp, "igst") or Decimal("0")
        cur_cess[cur] += signed_expense_amount(exp, "cess") or Decimal("0")

        if is_missing_gst_breakup(exp):
            missing_breakup_count += 1

    currencies = sorted(cur_counts.keys(), key=_currency_sort_key)
    currency_rows = [
        {
            "currency": cur,
            "expenseCount": cur_counts[cur],
            "totalSpend": fmt_money(cur_spend[cur]),
            "totalSpendFormatted": fmt_indian_currency(cur_spend[cur], cur),
            "totalTax": fmt_money(cur_tax[cur]),
            "totalTaxableValue": fmt_money(cur_taxable[cur]),
            "totalCgst": fmt_money(cur_cgst[cur]),
            "totalSgst": fmt_money(cur_sgst[cur]),
            "totalIgst": fmt_money(cur_igst[cur]),
            "totalCess": fmt_money(cur_cess[cur]),
        }
        for cur in currencies
    ]

    return {
        "period": {"from": from_date, "to": to_date},
        "statusFilter": status_filter,
        "expenseCount": len(items),
        "currencies": currency_rows,
        "missingTaxBreakupCount": missing_breakup_count,
        "excludedNeedsReviewCount": excluded_needs_review_count,
        "excludedNotConfirmedCount": excluded_not_confirmed_count,
        "filingReadiness": compute_filing_readiness(items),
        "disclaimer": EXPORT_DISCLAIMER,
    }


def _expense_type_label(exp: dict[str, Any]) -> str:
    raw = str(exp.get("expenseType") or "").strip().upper()
    return raw if raw in ("BUSINESS", "PERSONAL") else "UNSET"


def _tags_csv_string(exp: dict[str, Any]) -> str:
    return ", ".join(str(t).strip() for t in (exp.get("tags") or []) if isinstance(t, str) and t.strip())


def build_csv_bytes(items: list[dict[str, Any]]) -> bytes:
    """Render expenses into UTF-8 with BOM CSV with formula-safe text cells."""
    ordered = sorted(items, key=_expense_sort_key)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "Date",
            "Vendor",
            "GSTIN",
            "Invoice No",
            "Category",
            "Currency",
            "Taxable Value",
            "CGST",
            "SGST",
            "IGST",
            "Cess",
            "Subtotal",
            "Tax",
            "Total",
            "Status",
            "Taxable Derived",
            "Tax Breakup Source",
            "Flags",
            "Type",
            "Tags",
            "Client/Project",
            "Reimbursable",
            "Notes",
            "Document type",
            "Payment method",
            "Refund status",
        ]
    )

    for exp in ordered:
        flags = ", ".join(build_expense_flags(exp))
        category = str(exp.get("category") or "").strip() or "Uncategorised"
        writer.writerow(
            [
                sanitize_csv_text(exp.get("invoiceDate") or ""),
                sanitize_csv_text(exp.get("vendorName") or ""),
                sanitize_csv_text(exp.get("gstin") or ""),
                sanitize_csv_text(exp.get("invoiceNumber") or ""),
                sanitize_csv_text(category),
                sanitize_csv_text(normalize_currency(exp.get("currency"))),
                _signed_money_str_or_empty(exp, "taxableValue"),
                _signed_money_str_or_empty(exp, "cgst"),
                _signed_money_str_or_empty(exp, "sgst"),
                _signed_money_str_or_empty(exp, "igst"),
                _signed_money_str_or_empty(exp, "cess"),
                _signed_money_str_or_empty(exp, "subtotal"),
                _signed_money_str_or_empty(exp, "tax"),
                _signed_money_str_or_empty(exp, "total"),
                sanitize_csv_text(exp.get("status") or ""),
                "true" if exp.get("taxableValueDerived") else "false",
                sanitize_csv_text(exp.get("taxBreakupSource") or "NONE"),
                sanitize_csv_text(flags),
                sanitize_csv_text(_expense_type_label(exp)),
                sanitize_csv_text(_tags_csv_string(exp)),
                sanitize_csv_text(exp.get("clientProject") or ""),
                "true" if bool(exp.get("reimbursable", False)) else "false",
                sanitize_csv_text(exp.get("notes") or ""),
                sanitize_csv_text(str(exp.get("documentType") or "INVOICE")),
                sanitize_csv_text(str(exp.get("paymentMethod") or "UNKNOWN")),
                sanitize_csv_text(str(exp.get("refundStatus") or "NONE")),
            ]
        )

    return ("\ufeff" + buf.getvalue()).encode("utf-8", errors="replace")


def _write_text_cell(ws: Any, row: int, col: int, value: Any, *, bold: bool = False) -> Any:
    cell = ws.cell(row=row, column=col)
    cleaned = _clean_export_str(value)
    if cleaned == "":
        cell.value = None
    else:
        cell.value = cleaned
        # Always force literal string type so values like "=HYPERLINK(...)" never evaluate as formulas.
        cell.data_type = "s"
    if bold:
        cell.font = Font(bold=True)
    return cell


def _write_date_cell(ws: Any, row: int, col: int, raw_date: Any) -> Any:
    cell = ws.cell(row=row, column=col)
    dt = _parse_date_obj(raw_date)
    if dt is not None:
        cell.value = dt
        cell.number_format = "yyyy-mm-dd"
    else:
        _write_text_cell(ws, row, col, raw_date)
    return cell


def _write_money_cell(
    ws: Any,
    row: int,
    col: int,
    raw_val: Any,
    *,
    bold: bool = False,
) -> Any:
    cell = ws.cell(row=row, column=col)
    dec = _dec_or_none(raw_val)
    if dec is None:
        cell.value = None
    else:
        cell.value = dec
        cell.number_format = INDIAN_CURRENCY_FORMAT
    if bold:
        cell.font = Font(bold=True)
    return cell


def _style_header_row(ws: Any, row: int, num_cols: int) -> None:
    fill = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
    font = Font(bold=True, color="111827")
    for col in range(1, num_cols + 1):
        c = ws.cell(row=row, column=col)
        c.fill = fill
        c.font = font
        c.alignment = Alignment(vertical="center")


def _autosize_columns(ws: Any, min_width: int = 11, max_width: int = 42) -> None:
    for col_cells in ws.columns:
        max_len = 0
        col_idx = col_cells[0].column
        for cell in col_cells:
            val = cell.value
            if val is None:
                continue
            text = str(val)
            if text.startswith("="):
                # Approximate displayed width for formula columns
                max_len = max(max_len, 14)
            else:
                max_len = max(max_len, len(text))
        width = max(min_width, min(max_width, max_len + 3))
        ws.column_dimensions[get_column_letter(col_idx)].width = width


def build_xlsx_bytes(
    items: list[dict[str, Any]],
    *,
    from_date: str,
    to_date: str,
    status_filter: str,
    setup_info: dict[str, Any] | None = None,
    bill_archive_paths: dict[str, str] | None = None,
) -> bytes:
    """Build the 11-sheet XlsxWriter Accountant Pack workbook with cached formula values."""
    from ca_workbook import build_ca_xlsx_bytes

    return build_ca_xlsx_bytes(
        items,
        from_date=from_date,
        to_date=to_date,
        status_filter=status_filter,
        setup_info=setup_info,
        bill_archive_paths=bill_archive_paths,
    )


def _legacy_build_xlsx_bytes_unused(
    items: list[dict[str, Any]],
    *,
    from_date: str,
    to_date: str,
    status_filter: str,
) -> bytes:
    _ensure_openpyxl()
    ordered = sorted(items, key=_expense_sort_key)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for exp in ordered:
        grouped[normalize_currency(exp.get("currency"))].append(exp)

    currencies = sorted(grouped.keys(), key=_currency_sort_key)
    wb = Workbook()

    ws_summary = wb.active
    ws_summary.title = "Summary"
    ws_expenses = wb.create_sheet("Expenses")
    ws_gst = wb.create_sheet("GST register")
    ws_items = wb.create_sheet("LineItems")
    ws_cat = wb.create_sheet("CategorySummary")
    ws_attention = wb.create_sheet("Needs attention")

    # ------------------------------------------------------------------
    # 2. Expenses sheet (grouped by currency so ranges never mix currencies)
    # ------------------------------------------------------------------
    expense_headers = [
        "Date",
        "Vendor",
        "GSTIN",
        "Invoice No",
        "Category",
        "Currency",
        "Subtotal",
        "Tax",
        "Total",
        "Status",
        "Flags",
        "Type",
        "Tags",
        "Client/Project",
        "Reimbursable",
        "Notes",
        "Document type",
        "Payment method",
        "Refund status",
    ]
    for c_idx, h in enumerate(expense_headers, start=1):
        _write_text_cell(ws_expenses, 1, c_idx, h, bold=True)
    _style_header_row(ws_expenses, 1, len(expense_headers))

    exp_currency_ranges: dict[str, tuple[int, int]] = {}
    exp_last_data_row = 1
    row_idx = 2
    for cur in currencies:
        start_r = row_idx
        for exp in grouped[cur]:
            category = str(exp.get("category") or "").strip() or "Uncategorised"
            flags = ", ".join(build_expense_flags(exp))
            _write_date_cell(ws_expenses, row_idx, 1, exp.get("invoiceDate"))
            _write_text_cell(ws_expenses, row_idx, 2, exp.get("vendorName") or "Unknown")
            _write_text_cell(ws_expenses, row_idx, 3, exp.get("gstin"))
            _write_text_cell(ws_expenses, row_idx, 4, exp.get("invoiceNumber"))
            _write_text_cell(ws_expenses, row_idx, 5, category)
            _write_text_cell(ws_expenses, row_idx, 6, cur)
            _write_money_cell(ws_expenses, row_idx, 7, _signed_dec_or_none(exp, "subtotal"))
            _write_money_cell(ws_expenses, row_idx, 8, _signed_dec_or_none(exp, "tax"))
            _write_money_cell(ws_expenses, row_idx, 9, _signed_dec_or_none(exp, "total"))
            _write_text_cell(ws_expenses, row_idx, 10, exp.get("status") or "")
            _write_text_cell(ws_expenses, row_idx, 11, flags)
            _write_text_cell(ws_expenses, row_idx, 12, _expense_type_label(exp))
            _write_text_cell(ws_expenses, row_idx, 13, _tags_csv_string(exp) or None)
            _write_text_cell(ws_expenses, row_idx, 14, exp.get("clientProject"))
            _write_text_cell(ws_expenses, row_idx, 15, "Yes" if bool(exp.get("reimbursable", False)) else "No")
            _write_text_cell(ws_expenses, row_idx, 16, exp.get("notes"))
            _write_text_cell(ws_expenses, row_idx, 17, str(exp.get("documentType") or "INVOICE"))
            _write_text_cell(ws_expenses, row_idx, 18, str(exp.get("paymentMethod") or "UNKNOWN"))
            _write_text_cell(ws_expenses, row_idx, 19, str(exp.get("refundStatus") or "NONE"))
            row_idx += 1
        end_r = row_idx - 1
        exp_currency_ranges[cur] = (start_r, end_r)
        exp_last_data_row = max(exp_last_data_row, end_r)

        # Bold currency totals row (Currency col left blank so SUMIFS does not double-count)
        _write_text_cell(ws_expenses, row_idx, 1, f"Total ({cur})", bold=True)
        for col_idx, col_let in ((7, "G"), (8, "H"), (9, "I")):
            tc = ws_expenses.cell(row=row_idx, column=col_idx)
            tc.value = f"=SUM({col_let}{start_r}:{col_let}{end_r})"
            tc.font = Font(bold=True)
            tc.number_format = INDIAN_CURRENCY_FORMAT
        row_idx += 1

    ws_expenses.freeze_panes = "A2"
    if ordered:
        ws_expenses.auto_filter.ref = f"A1:S{exp_last_data_row}"

    # ------------------------------------------------------------------
    # 3. GST register sheet (blank cells for unknown values, never zero)
    # ------------------------------------------------------------------
    gst_headers = [
        "Date",
        "Vendor",
        "GSTIN",
        "Invoice No",
        "Taxable Value",
        "CGST",
        "SGST",
        "IGST",
        "Cess",
        "Total",
        "Category",
        "Flags",
    ]
    for c_idx, h in enumerate(gst_headers, start=1):
        _write_text_cell(ws_gst, 1, c_idx, h, bold=True)
    _style_header_row(ws_gst, 1, len(gst_headers))

    gst_currency_ranges: dict[str, tuple[int, int]] = {}
    gst_row = 2
    multi_currency = len(currencies) > 1
    for cur in currencies:
        if multi_currency:
            _write_text_cell(ws_gst, gst_row, 1, f"Currency: {cur}", bold=True)
            gst_row += 1

        start_r = gst_row
        for exp in grouped[cur]:
            category = str(exp.get("category") or "").strip() or "Uncategorised"
            flags = ", ".join(build_expense_flags(exp))
            _write_date_cell(ws_gst, gst_row, 1, exp.get("invoiceDate"))
            _write_text_cell(ws_gst, gst_row, 2, exp.get("vendorName") or "Unknown")
            _write_text_cell(ws_gst, gst_row, 3, exp.get("gstin"))
            _write_text_cell(ws_gst, gst_row, 4, exp.get("invoiceNumber"))
            _write_money_cell(ws_gst, gst_row, 5, _signed_dec_or_none(exp, "taxableValue"))
            _write_money_cell(ws_gst, gst_row, 6, _signed_dec_or_none(exp, "cgst"))
            _write_money_cell(ws_gst, gst_row, 7, _signed_dec_or_none(exp, "sgst"))
            _write_money_cell(ws_gst, gst_row, 8, _signed_dec_or_none(exp, "igst"))
            _write_money_cell(ws_gst, gst_row, 9, _signed_dec_or_none(exp, "cess"))
            _write_money_cell(ws_gst, gst_row, 10, _signed_dec_or_none(exp, "total"))
            _write_text_cell(ws_gst, gst_row, 11, category)
            _write_text_cell(ws_gst, gst_row, 12, flags)
            gst_row += 1
        end_r = gst_row - 1
        gst_currency_ranges[cur] = (start_r, end_r)

        _write_text_cell(ws_gst, gst_row, 1, f"Total ({cur})", bold=True)
        for col_idx, col_let in ((5, "E"), (6, "F"), (7, "G"), (8, "H"), (9, "I"), (10, "J")):
            tc = ws_gst.cell(row=gst_row, column=col_idx)
            tc.value = f"=SUM({col_let}{start_r}:{col_let}{end_r})"
            tc.font = Font(bold=True)
            tc.number_format = INDIAN_CURRENCY_FORMAT
        gst_row += 1

    ws_gst.freeze_panes = "A2"
    if not multi_currency and ordered:
        last_single_gst = gst_currency_ranges[currencies[0]][1]
        ws_gst.auto_filter.ref = f"A1:L{last_single_gst}"

    # ------------------------------------------------------------------
    # 4. LineItems sheet
    # ------------------------------------------------------------------
    item_headers = ["Date", "Vendor", "Description", "Quantity", "Unit price", "Amount"]
    for c_idx, h in enumerate(item_headers, start=1):
        _write_text_cell(ws_items, 1, c_idx, h, bold=True)
    _style_header_row(ws_items, 1, len(item_headers))

    li_row = 2
    for exp in ordered:
        for line_item in exp.get("lineItems") or []:
            if not isinstance(line_item, dict):
                continue
            _write_date_cell(ws_items, li_row, 1, exp.get("invoiceDate"))
            _write_text_cell(ws_items, li_row, 2, exp.get("vendorName") or "Unknown")
            _write_text_cell(ws_items, li_row, 3, line_item.get("description"))
            qty_dec = to_decimal(line_item.get("quantity"))
            qty_cell = ws_items.cell(row=li_row, column=4)
            qty_cell.value = qty_dec if qty_dec is not None else None
            _write_money_cell(ws_items, li_row, 5, line_item.get("unitPrice"))
            _write_money_cell(ws_items, li_row, 6, line_item.get("price"))
            li_row += 1

    ws_items.freeze_panes = "A2"
    if li_row > 2:
        ws_items.auto_filter.ref = f"A1:F{li_row - 1}"

    # ------------------------------------------------------------------
    # 5. CategorySummary sheet (SUMIFS / COUNTIFS per currency & category)
    # ------------------------------------------------------------------
    cat_headers = ["Currency", "Category", "Count", "Tax", "Total"]
    for c_idx, h in enumerate(cat_headers, start=1):
        _write_text_cell(ws_cat, 1, c_idx, h, bold=True)
    _style_header_row(ws_cat, 1, len(cat_headers))

    cat_row = 2
    for cur in currencies:
        cats_for_cur = sorted(
            {
                (str(exp.get("category") or "").strip() or "Uncategorised")
                for exp in grouped[cur]
            },
            key=lambda s: s.lower(),
        )
        cat_start = cat_row
        for cat in cats_for_cur:
            _write_text_cell(ws_cat, cat_row, 1, cur)
            _write_text_cell(ws_cat, cat_row, 2, cat)

            c_cell = ws_cat.cell(row=cat_row, column=3)
            c_cell.value = (
                f"=COUNTIFS(Expenses!$F$2:$F${exp_last_data_row},A{cat_row},"
                f"Expenses!$E$2:$E${exp_last_data_row},B{cat_row})"
            )

            tax_cell = ws_cat.cell(row=cat_row, column=4)
            tax_cell.value = (
                f"=SUMIFS(Expenses!$H$2:$H${exp_last_data_row},Expenses!$F$2:$F${exp_last_data_row},A{cat_row},"
                f"Expenses!$E$2:$E${exp_last_data_row},B{cat_row})"
            )
            tax_cell.number_format = INDIAN_CURRENCY_FORMAT

            tot_cell = ws_cat.cell(row=cat_row, column=5)
            tot_cell.value = (
                f"=SUMIFS(Expenses!$I$2:$I${exp_last_data_row},Expenses!$F$2:$F${exp_last_data_row},A{cat_row},"
                f"Expenses!$E$2:$E${exp_last_data_row},B{cat_row})"
            )
            tot_cell.number_format = INDIAN_CURRENCY_FORMAT
            cat_row += 1

        cat_end = cat_row - 1
        _write_text_cell(ws_cat, cat_row, 1, f"Total ({cur})", bold=True)
        for col_idx, col_let, is_money in ((3, "C", False), (4, "D", True), (5, "E", True)):
            tc = ws_cat.cell(row=cat_row, column=col_idx)
            tc.value = f"=SUM({col_let}{cat_start}:{col_let}{cat_end})"
            tc.font = Font(bold=True)
            if is_money:
                tc.number_format = INDIAN_CURRENCY_FORMAT
        cat_row += 1

    ws_cat.freeze_panes = "A2"

    # ------------------------------------------------------------------
    # 6. Needs attention sheet
    # ------------------------------------------------------------------
    att_headers = [
        "Date",
        "Vendor",
        "GSTIN",
        "Invoice No",
        "Category",
        "Currency",
        "Total",
        "Status",
        "Reasons",
    ]
    for c_idx, h in enumerate(att_headers, start=1):
        _write_text_cell(ws_attention, 1, c_idx, h, bold=True)
    _style_header_row(ws_attention, 1, len(att_headers))

    att_row = 2
    for exp in ordered:
        reasons: list[str] = []
        status = str(exp.get("status") or "").upper()
        if status in ("NEEDS_REVIEW", "PENDING_VALIDATION"):
            reasons.append("UNREVIEWED")
        if not str(exp.get("gstin") or "").strip():
            reasons.append("MISSING_GSTIN")
        for issue in exp.get("issues") or []:
            if isinstance(issue, dict) and issue.get("severity") in ("ERROR", "WARNING"):
                reasons.append(str(issue.get("code") or "ISSUE"))
        if not reasons:
            continue

        dedup_reasons = ", ".join(dict.fromkeys(reasons))
        category = str(exp.get("category") or "").strip() or "Uncategorised"
        _write_date_cell(ws_attention, att_row, 1, exp.get("invoiceDate"))
        _write_text_cell(ws_attention, att_row, 2, exp.get("vendorName") or "Unknown")
        _write_text_cell(ws_attention, att_row, 3, exp.get("gstin"))
        _write_text_cell(ws_attention, att_row, 4, exp.get("invoiceNumber"))
        _write_text_cell(ws_attention, att_row, 5, category)
        _write_text_cell(ws_attention, att_row, 6, normalize_currency(exp.get("currency")))
        _write_money_cell(ws_attention, att_row, 7, _signed_dec_or_none(exp, "total"))
        _write_text_cell(ws_attention, att_row, 8, status)
        _write_text_cell(ws_attention, att_row, 9, dedup_reasons)
        att_row += 1

    ws_attention.freeze_panes = "A2"
    if att_row > 2:
        ws_attention.auto_filter.ref = f"A1:I{att_row - 1}"

    # ------------------------------------------------------------------
    # 1. Summary sheet (populate metadata & SUM references into data sheets)
    # ------------------------------------------------------------------
    title_cell = _write_text_cell(ws_summary, 1, 1, "Receipt Agent - Expense & GST Export", bold=True)
    title_cell.font = Font(bold=True, size=14)
    _write_text_cell(ws_summary, 2, 1, "Period", bold=True)
    _write_text_cell(ws_summary, 2, 2, f"{from_date} to {to_date}")
    _write_text_cell(ws_summary, 3, 1, "Generated At (Asia/Kolkata)", bold=True)
    _write_text_cell(ws_summary, 3, 2, ist_now().strftime("%Y-%m-%d %H:%M:%S IST"))
    _write_text_cell(ws_summary, 4, 1, "Status Filter", bold=True)
    _write_text_cell(ws_summary, 4, 2, status_filter)
    _write_text_cell(ws_summary, 5, 1, "Disclaimer", bold=True)
    _write_text_cell(ws_summary, 5, 2, EXPORT_DISCLAIMER)

    sum_headers = [
        "Currency",
        "Expense Count",
        "Subtotal",
        "Tax",
        "Total",
        "Taxable Value",
        "CGST",
        "SGST",
        "IGST",
        "Cess",
    ]
    for c_idx, h in enumerate(sum_headers, start=1):
        _write_text_cell(ws_summary, 7, c_idx, h, bold=True)
    _style_header_row(ws_summary, 7, len(sum_headers))

    if not currencies:
        _write_text_cell(ws_summary, 8, 1, DEFAULT_CURRENCY)
        ws_summary.cell(row=8, column=2).value = 0
        for col_idx in range(3, 11):
            _write_money_cell(ws_summary, 8, col_idx, Decimal("0.00"))
    else:
        sum_row = 8
        for cur in currencies:
            exp_start, exp_end = exp_currency_ranges[cur]
            gst_start, gst_end = gst_currency_ranges[cur]
            _write_text_cell(ws_summary, sum_row, 1, cur, bold=True)

            cnt_cell = ws_summary.cell(row=sum_row, column=2)
            cnt_cell.value = f"=COUNTA(Expenses!F{exp_start}:F{exp_end})"

            formula_specs = [
                (3, f"=SUM(Expenses!G{exp_start}:G{exp_end})"),
                (4, f"=SUM(Expenses!H{exp_start}:H{exp_end})"),
                (5, f"=SUM(Expenses!I{exp_start}:I{exp_end})"),
                (6, f"=SUM('GST register'!E{gst_start}:E{gst_end})"),
                (7, f"=SUM('GST register'!F{gst_start}:F{gst_end})"),
                (8, f"=SUM('GST register'!G{gst_start}:G{gst_end})"),
                (9, f"=SUM('GST register'!H{gst_start}:H{gst_end})"),
                (10, f"=SUM('GST register'!I{gst_start}:I{gst_end})"),
            ]
            for col_idx, formula in formula_specs:
                fc = ws_summary.cell(row=sum_row, column=col_idx)
                fc.value = formula
                fc.number_format = INDIAN_CURRENCY_FORMAT
            sum_row += 1
    else_row = (sum_row if currencies else 9)

    # By type summary block (references Expenses col L)
    type_hdr_row = else_row + 1
    _write_text_cell(ws_summary, type_hdr_row, 1, "By type", bold=True)
    for c_idx, h in enumerate(["Currency", "Type", "Expense Count", "Total"], start=1):
        _write_text_cell(ws_summary, type_hdr_row + 1, c_idx, h, bold=True)
    _style_header_row(ws_summary, type_hdr_row + 1, 4)

    t_row = type_hdr_row + 2
    if ordered:
        for cur in currencies:
            for tp in ("BUSINESS", "PERSONAL", "UNSET"):
                _write_text_cell(ws_summary, t_row, 1, cur)
                _write_text_cell(ws_summary, t_row, 2, tp)
                c_cell = ws_summary.cell(row=t_row, column=3)
                c_cell.value = (
                    f"=COUNTIFS(Expenses!$F$2:$F${exp_last_data_row},A{t_row},"
                    f"Expenses!$L$2:$L${exp_last_data_row},B{t_row})"
                )
                tot_cell = ws_summary.cell(row=t_row, column=4)
                tot_cell.value = (
                    f"=SUMIFS(Expenses!$I$2:$I${exp_last_data_row},Expenses!$F$2:$F${exp_last_data_row},A{t_row},"
                    f"Expenses!$L$2:$L${exp_last_data_row},B{t_row})"
                )
                tot_cell.number_format = INDIAN_CURRENCY_FORMAT
                t_row += 1
    else:
        _write_text_cell(ws_summary, t_row, 1, DEFAULT_CURRENCY)
        _write_text_cell(ws_summary, t_row, 2, "UNSET")
        ws_summary.cell(row=t_row, column=3).value = 0
        _write_money_cell(ws_summary, t_row, 4, Decimal("0.00"))
        t_row += 1

    # By tag summary block (multi-tagged expenses count in each tag)
    tag_hdr_row = t_row + 1
    _write_text_cell(
        ws_summary,
        tag_hdr_row,
        1,
        "By tag (multi-tagged expenses count in each tag)",
        bold=True,
    )
    for c_idx, h in enumerate(["Currency", "Tag", "Expense Count", "Total"], start=1):
        _write_text_cell(ws_summary, tag_hdr_row + 1, c_idx, h, bold=True)
    _style_header_row(ws_summary, tag_hdr_row + 1, 4)

    tag_row = tag_hdr_row + 2
    tag_totals: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    tag_counts: dict[tuple[str, str], int] = defaultdict(int)
    for exp in ordered:
        cur = normalize_currency(exp.get("currency"))
        amt = signed_expense_amount(exp, "total") or Decimal("0")
        seen_t: set[str] = set()
        for raw_t in exp.get("tags") or []:
            if isinstance(raw_t, str) and raw_t.strip():
                t = raw_t.strip()
                if t not in seen_t:
                    seen_t.add(t)
                    tag_totals[(cur, t)] += amt
                    tag_counts[(cur, t)] += 1

    if tag_totals:
        for (cur, tag), tot_dec in sorted(
            tag_totals.items(),
            key=lambda kv: (_currency_sort_key(kv[0][0]), -kv[1], kv[0][1]),
        ):
            _write_text_cell(ws_summary, tag_row, 1, cur)
            _write_text_cell(ws_summary, tag_row, 2, tag)
            ws_summary.cell(row=tag_row, column=3).value = tag_counts[(cur, tag)]
            _write_money_cell(ws_summary, tag_row, 4, tot_dec)
            tag_row += 1
    else:
        _write_text_cell(ws_summary, tag_row, 1, "No tagged expenses in period")

    ws_summary.freeze_panes = "A8"

    for ws in (ws_summary, ws_expenses, ws_gst, ws_items, ws_cat, ws_attention):
        _autosize_columns(ws)

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
