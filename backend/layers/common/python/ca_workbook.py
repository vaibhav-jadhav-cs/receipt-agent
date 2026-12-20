"""Professional 11-sheet Accountant Pack workbook builder using XlsxWriter with cached formula values."""

from __future__ import annotations

import io
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from analytics import (
    fmt_indian_currency,
    is_credit_document,
    ist_now,
    ist_today,
    signed_expense_amount,
    to_decimal,
)
from config import EXPORT_DISCLAIMER
from validation import is_missing_gst_breakup, is_valid_gstin

_Q2 = Decimal("0.01")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
INDIAN_NUM_FMT = r"[>=10000000]##\,##\,##\,##0.00;[>=100000]##\,##\,##0.00;##,##0.00"
DATE_FMT = "dd-mmm-yyyy"

SHEET_NAMES: tuple[str, ...] = (
    "Cover",
    "Summary",
    "GST Register",
    "Rate-wise Tax",
    "HSN Summary",
    "Suppliers",
    "Categories",
    "Payables",
    "Needs Checking",
    "Checks",
    "Bill Index",
)


def _d(val: Any) -> Decimal:
    dec = to_decimal(val)
    if dec is None:
        return Decimal("0.00")
    return dec.quantize(_Q2, rounding=ROUND_HALF_UP)


def _f(val: Decimal | Any) -> float:
    return float(_d(val))


def _sdec(exp: dict[str, Any], field: str) -> Decimal:
    dec = signed_expense_amount(exp, field)
    if dec is None:
        return Decimal("0.00")
    return dec.quantize(_Q2, rounding=ROUND_HALF_UP)


def _safe_text(val: Any, *, max_len: int = 200) -> str:
    if val is None:
        return ""
    s = _CTRL_RE.sub(" ", str(val)).strip()
    if max_len > 0 and len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    if s.startswith(_FORMULA_PREFIXES):
        return f"'{s}"
    return s


def _parse_date(raw: Any) -> date | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return date.fromisoformat(raw.strip()[:10])
    except ValueError:
        return None


def _gstin_status_and_state(exp: dict[str, Any]) -> tuple[str, str]:
    gstin = str(exp.get("gstin") or "").strip().upper()
    if not gstin:
        return "missing", ""
    state = gstin[:2] if len(gstin) >= 2 and gstin[:2].isdigit() else ""
    if exp.get("gstinWarning") or exp.get("gstinIssueCode") == "GSTIN_CHECKSUM_MISMATCH":
        return "checksum unverified", state
    ok, _code = is_valid_gstin(gstin)
    if not ok:
        return "checksum unverified" if "checksum" in str(_code or "").lower() else "invalid", state
    return "valid", state


def _plain_flag_reasons(exp: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    gst_st, _ = _gstin_status_and_state(exp)
    if gst_st == "missing":
        reasons.append("Supplier GSTIN missing")
    elif gst_st != "valid":
        reasons.append("Supplier GSTIN could not be verified")

    if is_missing_gst_breakup(exp):
        reasons.append("Tax split incomplete")
    if not str(exp.get("invoiceDate") or "").strip():
        reasons.append("Missing bill date")
    if not str(exp.get("invoiceNumber") or "").strip():
        reasons.append("Missing invoice number")
    if str(exp.get("status") or "").upper() == "NEEDS_REVIEW":
        reasons.append(str(exp.get("autopilotReason") or "Needs review"))

    for iss in exp.get("issues") or []:
        if isinstance(iss, dict):
            code = str(iss.get("code") or "")
            if code in ("SUBTOTAL_TAX_TOTAL_MISMATCH", "TAX_COMPONENT_SUM_MISMATCH"):
                reasons.append("Totals do not match")
            elif code == "DUPLICATE_SUSPECTED":
                reasons.append("Possible duplicate")
            elif code in ("LOW_CONFIDENCE", "LOW_CONFIDENCE_FIELD"):
                reasons.append("Low OCR confidence")

    # Deduplicate while preserving order
    out: list[str] = []
    for r in reasons:
        if r not in out:
            out.append(r)
    return out


def _rate_bucket(rate_val: Any) -> str:
    r = to_decimal(rate_val)
    if r is None:
        return "Other"
    if r == Decimal("0"):
        return "0%"
    if r == Decimal("5"):
        return "5%"
    if r == Decimal("12"):
        return "12%"
    if r == Decimal("18"):
        return "18%"
    if r == Decimal("28"):
        return "28%"
    return "Other"


def _extract_slabs_for_bill(exp: dict[str, Any]) -> list[dict[str, Any]]:
    sign = Decimal("-1") if is_credit_document(exp) else Decimal("1")
    raw_slabs = exp.get("gstSlabs") or []
    rows: list[dict[str, Any]] = []
    if isinstance(raw_slabs, list) and raw_slabs:
        for s in raw_slabs:
            if not isinstance(s, dict):
                continue
            cgst = _d(s.get("cgst")) * sign
            sgst = _d(s.get("sgst")) * sign
            igst = _d(s.get("igst")) * sign
            cess = _d(s.get("cess")) * sign
            taxable = _d(s.get("taxableValue")) * sign
            rate = to_decimal(s.get("rate"))
            if taxable == Decimal("0.00") and rate and rate > 0:
                tax_sum = abs(cgst + sgst + igst)
                if tax_sum > 0:
                    taxable = ((tax_sum * Decimal("100")) / rate).quantize(_Q2, rounding=ROUND_HALF_UP) * sign
            rows.append({
                "rate": float(rate) if rate is not None else 0.0,
                "bucket": _rate_bucket(rate),
                "taxable": taxable,
                "cgst": cgst,
                "sgst": sgst,
                "igst": igst,
                "cess": cess,
                "totalTax": cgst + sgst + igst + cess,
            })
    if not rows:
        taxable = _sdec(exp, "taxableValue")
        if taxable == Decimal("0.00"):
            taxable = _sdec(exp, "subtotal")
        cgst = _sdec(exp, "cgst")
        sgst = _sdec(exp, "sgst")
        igst = _sdec(exp, "igst")
        cess = _sdec(exp, "cess")
        tot_tax = cgst + sgst + igst + cess
        if tot_tax == Decimal("0.00"):
            tot_tax = _sdec(exp, "tax")
        inferred_rate = Decimal("0")
        if taxable != Decimal("0.00") and tot_tax != Decimal("0.00"):
            pct = (abs(tot_tax) * Decimal("100") / abs(taxable)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            if pct in (Decimal("5"), Decimal("12"), Decimal("18"), Decimal("28")):
                inferred_rate = pct
        rows.append({
            "rate": float(inferred_rate),
            "bucket": _rate_bucket(inferred_rate),
            "taxable": taxable,
            "cgst": cgst,
            "sgst": sgst,
            "igst": igst,
            "cess": cess,
            "totalTax": tot_tax,
        })
    return rows


def _apply_print_setup(ws: Any, period_label: str, *, repeat_header: bool = True) -> None:
    ws.set_landscape()
    ws.set_paper(9)  # A4
    ws.fit_to_pages(1, 0)
    if repeat_header:
        ws.repeat_rows(0)
    ws.set_header(f"&LReceipt Agent&R{period_label}")
    ws.set_footer("&CReceipt Agent, page &P of &N")


def build_ca_xlsx_bytes(
    items: list[dict[str, Any]],
    *,
    from_date: str,
    to_date: str,
    status_filter: str,
    setup_info: dict[str, Any] | None = None,
    bill_archive_paths: dict[str, str] | None = None,
) -> bytes:
    """Build the 11-sheet XlsxWriter Accountant Pack workbook with cached formula values."""
    import xlsxwriter  # lazy import

    setup = setup_info or {}
    biz_name = _safe_text(setup.get("shopName") or setup.get("businessName") or "", max_len=80)
    user_gstin = _safe_text(setup.get("gstin") or "", max_len=20)
    archive_map = bill_archive_paths or {}

    ordered = sorted(
        items,
        key=lambda e: (str(e.get("invoiceDate") or ""), str(e.get("createdAt") or ""), str(e.get("expenseId") or "")),
    )

    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False})
    wb.set_properties({
        "title": f"Receipt Agent Accountant Pack ({from_date} to {to_date})",
        "author": "Receipt Agent",
        "company": biz_name or "Receipt Agent",
    })

    # Shared styles
    f_title = wb.add_format({"font_name": "Calibri", "font_size": 15, "bold": True, "font_color": "#FFFFFF", "bg_color": "#1F2A5C", "valign": "vcenter"})
    f_hdr = wb.add_format({"font_name": "Calibri", "font_size": 10, "bold": True, "font_color": "#FFFFFF", "bg_color": "#1F2A5C", "border": 1, "border_color": "#CBD5E1", "valign": "vcenter", "text_wrap": True})
    f_subhdr = wb.add_format({"font_name": "Calibri", "font_size": 11, "bold": True, "font_color": "#1F2A5C", "bottom": 1, "bottom_color": "#1F2A5C"})
    f_text = wb.add_format({"font_name": "Calibri", "font_size": 10, "border": 1, "border_color": "#E2E8F0", "valign": "vcenter"})
    f_wrap = wb.add_format({"font_name": "Calibri", "font_size": 10, "border": 1, "border_color": "#E2E8F0", "valign": "vcenter", "text_wrap": True})
    f_bold = wb.add_format({"font_name": "Calibri", "font_size": 10, "bold": True, "border": 1, "border_color": "#CBD5E1", "bg_color": "#F8FAFC", "valign": "vcenter"})
    f_num = wb.add_format({"font_name": "Calibri", "font_size": 10, "num_format": INDIAN_NUM_FMT, "align": "right", "border": 1, "border_color": "#E2E8F0", "valign": "vcenter"})
    f_num_bold = wb.add_format({"font_name": "Calibri", "font_size": 10, "bold": True, "num_format": INDIAN_NUM_FMT, "align": "right", "top": 2, "bottom": 2, "left": 1, "right": 1, "border_color": "#94A3B8", "bg_color": "#F1F5F9", "valign": "vcenter"})
    f_int = wb.add_format({"font_name": "Calibri", "font_size": 10, "num_format": "#,##0", "align": "right", "border": 1, "border_color": "#E2E8F0", "valign": "vcenter"})
    f_int_bold = wb.add_format({"font_name": "Calibri", "font_size": 10, "bold": True, "num_format": "#,##0", "align": "right", "top": 2, "bottom": 2, "left": 1, "right": 1, "bg_color": "#F1F5F9"})
    f_pct = wb.add_format({"font_name": "Calibri", "font_size": 10, "num_format": "0.0%", "align": "right", "border": 1, "border_color": "#E2E8F0"})
    f_date = wb.add_format({"font_name": "Calibri", "font_size": 10, "num_format": DATE_FMT, "border": 1, "border_color": "#E2E8F0", "valign": "vcenter"})
    f_kpi_lbl = wb.add_format({"font_name": "Calibri", "font_size": 9, "bold": True, "font_color": "#475569", "bg_color": "#F8FAFC", "top": 1, "left": 1, "right": 1, "border_color": "#CBD5E1"})
    f_kpi_val = wb.add_format({"font_name": "Calibri", "font_size": 13, "bold": True, "font_color": "#1F2A5C", "num_format": INDIAN_NUM_FMT, "bg_color": "#F8FAFC", "bottom": 1, "left": 1, "right": 1, "border_color": "#CBD5E1"})
    f_kpi_int = wb.add_format({"font_name": "Calibri", "font_size": 13, "bold": True, "font_color": "#1F2A5C", "num_format": "#,##0", "bg_color": "#F8FAFC", "bottom": 1, "left": 1, "right": 1, "border_color": "#CBD5E1"})
    f_note = wb.add_format({"font_name": "Calibri", "font_size": 9, "italic": True, "font_color": "#334155", "bg_color": "#F1F5F9", "border": 1, "border_color": "#CBD5E1", "text_wrap": True})
    f_red = wb.add_format({"font_name": "Calibri", "font_size": 10, "bg_color": "#FEE2E2", "font_color": "#991B1B", "border": 1, "border_color": "#FECACA"})
    f_amber = wb.add_format({"font_name": "Calibri", "font_size": 10, "bg_color": "#FEF3C7", "font_color": "#92400E", "border": 1, "border_color": "#FDE68A"})
    f_green = wb.add_format({"font_name": "Calibri", "font_size": 10, "bold": True, "bg_color": "#DCFCE7", "font_color": "#166534", "border": 1, "border_color": "#BBF7D0"})
    f_link = wb.add_format({"font_name": "Calibri", "font_size": 10, "font_color": "#2563EB", "underline": 1, "border": 1, "border_color": "#E2E8F0"})

    sheets = {name: wb.add_worksheet(name) for name in SHEET_NAMES}
    sheets["Cover"].set_tab_color("#1F2A5C")
    sheets["Summary"].set_tab_color("#1F2A5C")
    for n in ("GST Register", "Rate-wise Tax", "HSN Summary", "Suppliers", "Categories", "Payables", "Bill Index"):
        sheets[n].set_tab_color("#2563EB")
    sheets["Needs Checking"].set_tab_color("#D97706")
    sheets["Checks"].set_tab_color("#16A34A")

    period_str = f"{from_date} to {to_date}"
    for ws in sheets.values():
        _apply_print_setup(ws, period_str, repeat_header=(ws not in (sheets["Cover"], sheets["Summary"])))

    # ------------------------------------------------------------------
    # Precompute aggregates in Decimal
    # ------------------------------------------------------------------
    tot_taxable = Decimal("0.00")
    tot_cgst = Decimal("0.00")
    tot_sgst = Decimal("0.00")
    tot_igst = Decimal("0.00")
    tot_cess = Decimal("0.00")
    tot_tax = Decimal("0.00")
    tot_round = Decimal("0.00")
    tot_grand = Decimal("0.00")
    itc_eligible = Decimal("0.00")
    blocked_tax = Decimal("0.00")
    confirmed_cnt = 0
    needs_check_cnt = 0

    rate_rows: list[dict[str, Any]] = []
    rate_bucket_agg: dict[str, dict[str, Decimal]] = {
        b: {"taxable": Decimal("0"), "cgst": Decimal("0"), "sgst": Decimal("0"), "igst": Decimal("0")}
        for b in ("0%", "5%", "12%", "18%", "28%", "Other")
    }
    needs_checking_rows: list[dict[str, Any]] = []
    supplier_agg: dict[str, dict[str, Any]] = {}
    cat_agg: dict[str, dict[str, Any]] = {}
    cat_month_agg: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    months_seen: set[str] = set()
    pay_mode_agg: dict[str, dict[str, Any]] = {}
    payables_ageing: dict[str, dict[str, Decimal]] = {}
    hsn_agg: dict[tuple[str, str, float], dict[str, Any]] = {}
    hsn_missing_bills = 0
    biz_personal_agg: dict[str, dict[str, Any]] = defaultdict(lambda: {"count": 0, "total": Decimal("0")})

    today_d = ist_today()
    register_rows: list[dict[str, Any]] = []

    for idx, exp in enumerate(ordered, start=1):
        eid = str(exp.get("expenseId") or exp.get("receiptId") or f"row-{idx}")
        dt_obj = _parse_date(exp.get("invoiceDate"))
        if dt_obj:
            months_seen.add(dt_obj.strftime("%Y-%m"))
        vendor = _safe_text(exp.get("vendorName") or "Unknown vendor", max_len=80)
        inv_no = _safe_text(exp.get("invoiceNumber") or "", max_len=40)
        gstin = _safe_text(exp.get("gstin") or "", max_len=20).upper()
        gst_st, state_code = _gstin_status_and_state(exp)
        doc_type = "credit note" if is_credit_document(exp) else "invoice"
        taxable = _sdec(exp, "taxableValue")
        if taxable == Decimal("0.00"):
            taxable = _sdec(exp, "subtotal")
        cgst = _sdec(exp, "cgst")
        sgst = _sdec(exp, "sgst")
        igst = _sdec(exp, "igst")
        cess = _sdec(exp, "cess")
        tax = cgst + sgst + igst + cess
        if tax == Decimal("0.00"):
            tax = _sdec(exp, "tax")
        round_off = _sdec(exp, "roundOff")
        total = _sdec(exp, "total")
        if taxable == Decimal("0.00") and total != Decimal("0.00"):
            taxable = total - tax - round_off

        pay_mode = _safe_text(exp.get("paymentMethod") or "UNKNOWN", max_len=24)
        cat = _safe_text(exp.get("category") or "Uncategorised", max_len=40)
        flags = _plain_flag_reasons(exp)
        st_label = "needs checking" if flags or str(exp.get("status") or "").upper() != "CONFIRMED" else "confirmed"
        itc_ok = (gst_st == "valid") and not flags
        itc_flag = "Eligible (CA review)" if itc_ok else "Blocked / Verify"

        if st_label == "confirmed":
            confirmed_cnt += 1
        else:
            needs_check_cnt += 1
        if itc_ok:
            itc_eligible += tax
        else:
            blocked_tax += tax

        tot_taxable += taxable
        tot_cgst += cgst
        tot_sgst += sgst
        tot_igst += igst
        tot_cess += cess
        tot_tax += tax
        tot_round += round_off
        tot_grand += total

        slabs = _extract_slabs_for_bill(exp)
        rate_labels = sorted({f"{int(s['rate']) if float(s['rate']).is_integer() else s['rate']}%" for s in slabs if s["rate"] > 0})
        rates_text = ", ".join(rate_labels) if rate_labels else "0%"
        for s in slabs:
            rate_rows.append({
                "sr": idx,
                "date": dt_obj,
                "rawDate": _safe_text(exp.get("invoiceDate") or ""),
                "inv": inv_no,
                "vendor": vendor,
                **s,
            })
            bkt = s["bucket"]
            rate_bucket_agg[bkt]["taxable"] += s["taxable"]
            rate_bucket_agg[bkt]["cgst"] += s["cgst"]
            rate_bucket_agg[bkt]["sgst"] += s["sgst"]
            rate_bucket_agg[bkt]["igst"] += s["igst"]

        if flags:
            needs_checking_rows.append({
                "date": dt_obj,
                "rawDate": _safe_text(exp.get("invoiceDate") or ""),
                "inv": inv_no,
                "vendor": vendor,
                "total": total,
                "reason": "; ".join(flags),
            })

        sup_key = vendor.lower()
        sup = supplier_agg.setdefault(sup_key, {
            "vendor": vendor,
            "gstin": gstin,
            "count": 0,
            "taxable": Decimal("0"),
            "tax": Decimal("0"),
            "total": Decimal("0"),
            "firstDate": dt_obj,
            "lastDate": dt_obj,
            "bal": Decimal("0"),
            "oldestDue": None,
        })
        sup["count"] += 1
        sup["taxable"] += taxable
        sup["tax"] += tax
        sup["total"] += total
        if not sup["gstin"] and gstin:
            sup["gstin"] = gstin
        if dt_obj:
            if sup["firstDate"] is None or dt_obj < sup["firstDate"]:
                sup["firstDate"] = dt_obj
            if sup["lastDate"] is None or dt_obj > sup["lastDate"]:
                sup["lastDate"] = dt_obj

        pay_st = str(exp.get("paymentStatus") or "PAID").upper()
        bal = _d(exp.get("balanceDue"))
        if pay_st in ("UNPAID", "PARTIAL") and bal == Decimal("0.00"):
            bal = abs(total)
        if pay_st in ("UNPAID", "PARTIAL") and bal > Decimal("0.00"):
            sup["bal"] += bal
            due_d = _parse_date(exp.get("dueDate"))
            if due_d and (sup["oldestDue"] is None or due_d < sup["oldestDue"]):
                sup["oldestDue"] = due_d
            age_days = (today_d - (due_d or dt_obj or today_d)).days
            ag = payables_ageing.setdefault(vendor, {"0-7": Decimal("0"), "8-30": Decimal("0"), "31-60": Decimal("0"), "60+": Decimal("0"), "total": Decimal("0")})
            if age_days <= 7:
                ag["0-7"] += bal
            elif age_days <= 30:
                ag["8-30"] += bal
            elif age_days <= 60:
                ag["31-60"] += bal
            else:
                ag["60+"] += bal
            ag["total"] += bal

        c_rec = cat_agg.setdefault(cat, {"count": 0, "taxable": Decimal("0"), "tax": Decimal("0"), "total": Decimal("0")})
        c_rec["count"] += 1
        c_rec["taxable"] += taxable
        c_rec["tax"] += tax
        c_rec["total"] += total
        if dt_obj:
            cat_month_agg[cat][dt_obj.strftime("%Y-%m")] += total

        pm_key = "CREDIT" if pay_st in ("UNPAID", "PARTIAL") else pay_mode
        pm_rec = pay_mode_agg.setdefault(pm_key, {"count": 0, "total": Decimal("0")})
        pm_rec["count"] += 1
        pm_rec["total"] += total

        etype = str(exp.get("expenseType") or "").upper()
        if etype in ("BUSINESS", "PERSONAL"):
            biz_personal_agg[etype]["count"] += 1
            biz_personal_agg[etype]["total"] += total

        # HSN grouping
        li_list = exp.get("lineItems") or []
        bill_has_hsn = False
        if isinstance(li_list, list):
            for li in li_list:
                if not isinstance(li, dict):
                    continue
                hsn = _safe_text(li.get("hsn") or li.get("sac") or "", max_len=16)
                if not hsn:
                    continue
                bill_has_hsn = True
                desc = _safe_text(li.get("description") or "Item", max_len=50)
                r_f = float(to_decimal(li.get("gstRate") or li.get("rate")) or 0)
                hk = (hsn, desc, r_f)
                hrec = hsn_agg.setdefault(hk, {"uqc": _safe_text(li.get("uqc") or "NOS", max_len=10), "qty": Decimal("0"), "taxable": Decimal("0"), "cgst": Decimal("0"), "sgst": Decimal("0"), "igst": Decimal("0"), "cess": Decimal("0")})
                hrec["qty"] += _d(li.get("quantity") or 1)
                hrec["taxable"] += _d(li.get("price") or li.get("totalPrice") or li.get("amount"))
        if not bill_has_hsn:
            hsn_missing_bills += 1

        register_rows.append({
            "sr": idx,
            "eid": eid,
            "date": dt_obj,
            "rawDate": _safe_text(exp.get("invoiceDate") or ""),
            "inv": inv_no,
            "vendor": vendor,
            "gstin": gstin,
            "gstStatus": gst_st,
            "state": state_code,
            "docType": doc_type,
            "rates": rates_text,
            "taxable": taxable,
            "cgst": cgst,
            "sgst": sgst,
            "igst": igst,
            "cess": cess,
            "tax": tax,
            "roundOff": round_off,
            "total": total,
            "payMode": pay_mode,
            "category": cat,
            "status": st_label,
            "itcFlag": itc_flag,
            "rcm": "",
            "notes": _safe_text(exp.get("notes") or "", max_len=120),
            "origFile": _safe_text(archive_map.get(eid) or exp.get("fileName") or "", max_len=80),
        })

    # ------------------------------------------------------------------
    # Sheet 3: GST Register (write first so row numbers are exact for formulas)
    # ------------------------------------------------------------------
    ws_reg = sheets["GST Register"]
    reg_headers = [
        "Sr No", "Bill Date", "Invoice Number", "Supplier Name", "Supplier GSTIN",
        "GSTIN Status", "State Code", "Document Type", "Tax Rates", "Taxable Value",
        "CGST", "SGST", "IGST", "Cess", "Total Tax", "Round-off", "Invoice Total",
        "Payment Mode", "Category", "Status", "ITC Flag", "Reverse-charge", "Notes", "Original File",
    ]
    for c, h in enumerate(reg_headers):
        ws_reg.write(0, c, h, f_hdr)
    ws_reg.set_row(0, 24)

    n_reg = len(register_rows)
    for r_idx, row in enumerate(register_rows, start=1):
        ws_reg.write_number(r_idx, 0, row["sr"], f_int)
        if row["date"] is not None:
            ws_reg.write_datetime(r_idx, 1, datetime.combine(row["date"], datetime.min.time()), f_date)
        else:
            ws_reg.write_string(r_idx, 1, row["rawDate"], f_text)
        ws_reg.write_string(r_idx, 2, row["inv"], f_text)
        ws_reg.write_string(r_idx, 3, row["vendor"], f_text)
        ws_reg.write_string(r_idx, 4, row["gstin"], f_text)
        ws_reg.write_string(r_idx, 5, row["gstStatus"], f_text)
        ws_reg.write_string(r_idx, 6, row["state"], f_text)
        ws_reg.write_string(r_idx, 7, row["docType"], f_text)
        ws_reg.write_string(r_idx, 8, row["rates"], f_text)
        ws_reg.write_number(r_idx, 9, _f(row["taxable"]), f_num)
        ws_reg.write_number(r_idx, 10, _f(row["cgst"]), f_num)
        ws_reg.write_number(r_idx, 11, _f(row["sgst"]), f_num)
        ws_reg.write_number(r_idx, 12, _f(row["igst"]), f_num)
        ws_reg.write_number(r_idx, 13, _f(row["cess"]), f_num)
        ws_reg.write_number(r_idx, 14, _f(row["tax"]), f_num)
        ws_reg.write_number(r_idx, 15, _f(row["roundOff"]), f_num)
        ws_reg.write_number(r_idx, 16, _f(row["total"]), f_num)
        ws_reg.write_string(r_idx, 17, row["payMode"], f_text)
        ws_reg.write_string(r_idx, 18, row["category"], f_text)
        ws_reg.write_string(r_idx, 19, row["status"], f_text)
        ws_reg.write_string(r_idx, 20, row["itcFlag"], f_text)
        ws_reg.write_string(r_idx, 21, "", f_text)
        ws_reg.write_string(r_idx, 22, row["notes"], f_wrap)
        ws_reg.write_string(r_idx, 23, row["origFile"], f_text)

    reg_last_data_row = max(2, n_reg + 1)  # 1-based Excel row
    reg_tot_row_0 = n_reg + 1 if n_reg > 0 else 1  # 0-based
    reg_tot_excel = reg_tot_row_0 + 1

    if n_reg > 0:
        ws_reg.add_table(0, 0, n_reg, len(reg_headers) - 1, {"name": "GstRegisterTbl", "style": "Table Style Light 9", "header_row": True, "columns": [{"header": h, "header_format": f_hdr} for h in reg_headers]})
    ws_reg.write_string(reg_tot_row_0, 0, "Total", f_bold)
    for col_idx, col_let, cached in (
        (9, "J", tot_taxable), (10, "K", tot_cgst), (11, "L", tot_sgst),
        (12, "M", tot_igst), (13, "N", tot_cess), (14, "O", tot_tax),
        (15, "P", tot_round), (16, "Q", tot_grand),
    ):
        formula = f"=SUBTOTAL(9,{col_let}2:{col_let}{reg_last_data_row})" if n_reg > 0 else "=0"
        ws_reg.write_formula(reg_tot_row_0, col_idx, formula, f_num_bold, _f(cached))

    ws_reg.freeze_panes(1, 4)
    ws_reg.conditional_format(1, 5, reg_last_data_row, 5, {"type": "cell", "criteria": "!=", "value": '"valid"', "format": f_red})
    ws_reg.conditional_format(1, 19, reg_last_data_row, 19, {"type": "cell", "criteria": "==", "value": '"needs checking"', "format": f_amber})
    for c, w in enumerate((7, 13, 16, 26, 18, 18, 10, 12, 12, 14, 12, 12, 12, 10, 13, 11, 15, 14, 18, 15, 18, 14, 24, 26)):
        ws_reg.set_column(c, c, w)
    wb.define_name("RegisterTotal", f"='GST Register'!$Q${reg_tot_excel}")

    # ------------------------------------------------------------------
    # Sheet 4: Rate-wise Tax
    # ------------------------------------------------------------------
    ws_rate = sheets["Rate-wise Tax"]
    rate_hdrs = ["Sr No", "Bill Date", "Invoice Number", "Supplier Name", "Rate %", "Rate Bucket", "Taxable Value", "CGST", "SGST", "IGST", "Cess", "Total Tax"]
    for c, h in enumerate(rate_hdrs):
        ws_rate.write(0, c, h, f_hdr)
    n_rate = len(rate_rows)
    for r_i, rr in enumerate(rate_rows, start=1):
        ws_rate.write_number(r_i, 0, rr["sr"], f_int)
        if rr["date"]:
            ws_rate.write_datetime(r_i, 1, datetime.combine(rr["date"], datetime.min.time()), f_date)
        else:
            ws_rate.write_string(r_i, 1, rr["rawDate"], f_text)
        ws_rate.write_string(r_i, 2, rr["inv"], f_text)
        ws_rate.write_string(r_i, 3, rr["vendor"], f_text)
        ws_rate.write_number(r_i, 4, rr["rate"], f_num)
        ws_rate.write_string(r_i, 5, rr["bucket"], f_text)
        ws_rate.write_number(r_i, 6, _f(rr["taxable"]), f_num)
        ws_rate.write_number(r_i, 7, _f(rr["cgst"]), f_num)
        ws_rate.write_number(r_i, 8, _f(rr["sgst"]), f_num)
        ws_rate.write_number(r_i, 9, _f(rr["igst"]), f_num)
        ws_rate.write_number(r_i, 10, _f(rr["cess"]), f_num)
        ws_rate.write_number(r_i, 11, _f(rr["totalTax"]), f_num)
    if n_rate > 0:
        ws_rate.add_table(0, 0, n_rate, len(rate_hdrs) - 1, {"name": "RateWiseTbl", "style": "Table Style Light 9", "columns": [{"header": h, "header_format": f_hdr} for h in rate_hdrs]})
    rate_tot_0 = n_rate + 1 if n_rate > 0 else 1
    rate_tot_excel = rate_tot_0 + 1
    rate_last = max(2, n_rate + 1)
    ws_rate.write_string(rate_tot_0, 0, "Total", f_bold)
    for col_i, col_l, val in ((6, "G", tot_taxable), (7, "H", tot_cgst), (8, "I", tot_sgst), (9, "J", tot_igst), (10, "K", tot_cess), (11, "L", tot_tax)):
        ws_rate.write_formula(rate_tot_0, col_i, f"=SUM({col_l}2:{col_l}{rate_last})" if n_rate > 0 else "=0", f_num_bold, _f(val))
    ws_rate.freeze_panes(1, 0)
    for c, w in enumerate((8, 13, 16, 26, 10, 12, 15, 13, 13, 13, 11, 14)):
        ws_rate.set_column(c, c, w)

    # ------------------------------------------------------------------
    # Sheet 5: HSN Summary
    # ------------------------------------------------------------------
    ws_hsn = sheets["HSN Summary"]
    hsn_hdrs = ["HSN/SAC", "Description", "UQC", "Total Qty", "Taxable Value", "Rate %", "CGST", "SGST", "IGST", "Cess", "Total Tax"]
    for c, h in enumerate(hsn_hdrs):
        ws_hsn.write(0, c, h, f_hdr)
    hsn_list = sorted(hsn_agg.items(), key=lambda kv: kv[1]["taxable"], reverse=True)
    for r_i, ((hsn_code, desc, r_f), hv) in enumerate(hsn_list, start=1):
        ws_hsn.write_string(r_i, 0, hsn_code, f_text)
        ws_hsn.write_string(r_i, 1, desc, f_text)
        ws_hsn.write_string(r_i, 2, hv["uqc"], f_text)
        ws_hsn.write_number(r_i, 3, _f(hv["qty"]), f_num)
        ws_hsn.write_number(r_i, 4, _f(hv["taxable"]), f_num)
        ws_hsn.write_number(r_i, 5, r_f, f_num)
        ws_hsn.write_number(r_i, 6, _f(hv["cgst"]), f_num)
        ws_hsn.write_number(r_i, 7, _f(hv["sgst"]), f_num)
        ws_hsn.write_number(r_i, 8, _f(hv["igst"]), f_num)
        ws_hsn.write_number(r_i, 9, _f(hv["cess"]), f_num)
        ws_hsn.write_number(r_i, 10, _f(hv["cgst"] + hv["sgst"] + hv["igst"] + hv["cess"]), f_num)
    if hsn_list:
        ws_hsn.add_table(0, 0, len(hsn_list), len(hsn_hdrs) - 1, {"name": "HsnTbl", "style": "Table Style Light 9", "columns": [{"header": h, "header_format": f_hdr} for h in hsn_hdrs]})
    ws_hsn.write_string(len(hsn_list) + 2, 0, "Bills without HSN/SAC:", f_bold)
    ws_hsn.write_number(len(hsn_list) + 2, 1, hsn_missing_bills, f_int_bold)
    ws_hsn.freeze_panes(1, 0)
    for c, w in enumerate((14, 30, 8, 12, 15, 10, 12, 12, 12, 10, 13)):
        ws_hsn.set_column(c, c, w)

    # ------------------------------------------------------------------
    # Sheet 6: Suppliers
    # ------------------------------------------------------------------
    ws_sup = sheets["Suppliers"]
    sup_hdrs = ["Supplier Name", "GSTIN", "Bills", "Taxable Value", "Total Tax", "Grand Total", "First Bill", "Last Bill", "Outstanding", "Oldest Due"]
    for c, h in enumerate(sup_hdrs):
        ws_sup.write(0, c, h, f_hdr)
    sup_sorted = sorted(supplier_agg.values(), key=lambda x: x["total"], reverse=True)
    for r_i, srow in enumerate(sup_sorted, start=1):
        fmt_name = f_amber if r_i <= 5 else f_text
        ws_sup.write_string(r_i, 0, srow["vendor"], fmt_name)
        ws_sup.write_string(r_i, 1, srow["gstin"], f_text)
        ws_sup.write_number(r_i, 2, srow["count"], f_int)
        ws_sup.write_number(r_i, 3, _f(srow["taxable"]), f_num)
        ws_sup.write_number(r_i, 4, _f(srow["tax"]), f_num)
        ws_sup.write_number(r_i, 5, _f(srow["total"]), f_num)
        if srow["firstDate"]:
            ws_sup.write_datetime(r_i, 6, datetime.combine(srow["firstDate"], datetime.min.time()), f_date)
        else:
            ws_sup.write_string(r_i, 6, "", f_text)
        if srow["lastDate"]:
            ws_sup.write_datetime(r_i, 7, datetime.combine(srow["lastDate"], datetime.min.time()), f_date)
        else:
            ws_sup.write_string(r_i, 7, "", f_text)
        ws_sup.write_number(r_i, 8, _f(srow["bal"]), f_num)
        if srow["oldestDue"]:
            ws_sup.write_datetime(r_i, 9, datetime.combine(srow["oldestDue"], datetime.min.time()), f_date)
        else:
            ws_sup.write_string(r_i, 9, "", f_text)
    if sup_sorted:
        ws_sup.add_table(0, 0, len(sup_sorted), len(sup_hdrs) - 1, {"name": "SuppliersTbl", "style": "Table Style Light 9", "columns": [{"header": h, "header_format": f_hdr} for h in sup_hdrs]})
    sup_tot_0 = len(sup_sorted) + 1 if sup_sorted else 1
    sup_tot_excel = sup_tot_0 + 1
    sup_last = max(2, len(sup_sorted) + 1)
    ws_sup.write_string(sup_tot_0, 0, "Total", f_bold)
    ws_sup.write_formula(sup_tot_0, 2, f"=SUM(C2:C{sup_last})" if sup_sorted else "=0", f_int_bold, len(ordered))
    ws_sup.write_formula(sup_tot_0, 3, f"=SUM(D2:D{sup_last})" if sup_sorted else "=0", f_num_bold, _f(tot_taxable))
    ws_sup.write_formula(sup_tot_0, 4, f"=SUM(E2:E{sup_last})" if sup_sorted else "=0", f_num_bold, _f(tot_tax))
    ws_sup.write_formula(sup_tot_0, 5, f"=SUM(F2:F{sup_last})" if sup_sorted else "=0", f_num_bold, _f(tot_grand))
    ws_sup.freeze_panes(1, 0)
    for c, w in enumerate((28, 18, 9, 15, 13, 15, 13, 13, 14, 13)):
        ws_sup.set_column(c, c, w)

    # ------------------------------------------------------------------
    # Sheet 7: Categories
    # ------------------------------------------------------------------
    ws_cat = sheets["Categories"]
    cat_hdrs = ["Category", "Bills", "Taxable Value", "Total Tax", "Grand Total", "% of Total"]
    for c, h in enumerate(cat_hdrs):
        ws_cat.write(0, c, h, f_hdr)
    cat_sorted = sorted(cat_agg.items(), key=lambda kv: kv[1]["total"], reverse=True)
    cat_tot_0 = len(cat_sorted) + 1 if cat_sorted else 1
    cat_tot_excel = cat_tot_0 + 1
    for r_i, (cname, cv) in enumerate(cat_sorted, start=1):
        ws_cat.write_string(r_i, 0, cname, f_text)
        ws_cat.write_number(r_i, 1, cv["count"], f_int)
        ws_cat.write_number(r_i, 2, _f(cv["taxable"]), f_num)
        ws_cat.write_number(r_i, 3, _f(cv["tax"]), f_num)
        ws_cat.write_number(r_i, 4, _f(cv["total"]), f_num)
        pct = float(cv["total"] / tot_grand) if tot_grand != Decimal("0.00") else 0.0
        ws_cat.write_formula(r_i, 5, f"=IF($E${cat_tot_excel}=0,0,E{r_i+1}/$E${cat_tot_excel})", f_pct, round(pct, 4))
    if cat_sorted:
        ws_cat.add_table(0, 0, len(cat_sorted), len(cat_hdrs) - 1, {"name": "CategoriesTbl", "style": "Table Style Light 9", "columns": [{"header": h, "header_format": f_hdr} for h in cat_hdrs]})
    cat_last = max(2, len(cat_sorted) + 1)
    ws_cat.write_string(cat_tot_0, 0, "Total", f_bold)
    ws_cat.write_formula(cat_tot_0, 4, f"=SUM(E2:E{cat_last})" if cat_sorted else "=0", f_num_bold, _f(tot_grand))
    if len(months_seen) > 1 and cat_sorted:
        m_sorted = sorted(months_seen)
        m_start = cat_tot_0 + 3
        ws_cat.write_string(m_start, 0, "Month-wise Category Matrix", f_subhdr)
        ws_cat.write_string(m_start + 1, 0, "Category", f_hdr)
        for m_i, m_str in enumerate(m_sorted, start=1):
            ws_cat.write_string(m_start + 1, m_i, m_str, f_hdr)
        for c_i, (cname, _) in enumerate(cat_sorted, start=m_start + 2):
            ws_cat.write_string(c_i, 0, cname, f_text)
            for m_i, m_str in enumerate(m_sorted, start=1):
                ws_cat.write_number(c_i, m_i, _f(cat_month_agg[cname].get(m_str, Decimal("0"))), f_num)
    ws_cat.freeze_panes(1, 0)
    for c, w in enumerate((26, 9, 15, 13, 15, 12)):
        ws_cat.set_column(c, c, w)

    # ------------------------------------------------------------------
    # Sheet 8: Payables
    # ------------------------------------------------------------------
    ws_pay = sheets["Payables"]
    ws_pay.write_string(0, 0, "Payment Mode", f_hdr)
    ws_pay.write_string(0, 1, "Bills", f_hdr)
    ws_pay.write_string(0, 2, "Total Amount", f_hdr)
    pm_list = sorted(pay_mode_agg.items(), key=lambda kv: kv[1]["total"], reverse=True)
    for r_i, (pm, pv) in enumerate(pm_list, start=1):
        ws_pay.write_string(r_i, 0, pm, f_text)
        ws_pay.write_number(r_i, 1, pv["count"], f_int)
        ws_pay.write_number(r_i, 2, _f(pv["total"]), f_num)
    if payables_ageing:
        ag_r = len(pm_list) + 3
        ws_pay.write_string(ag_r, 0, "Supplier Payables Ageing", f_subhdr)
        for c, h in enumerate(("Supplier", "0-7 Days", "8-30 Days", "31-60 Days", "60+ Days", "Total Due")):
            ws_pay.write_string(ag_r + 1, c, h, f_hdr)
        for idx_a, (sname, av) in enumerate(sorted(payables_ageing.items(), key=lambda kv: kv[1]["total"], reverse=True), start=ag_r + 2):
            ws_pay.write_string(idx_a, 0, sname, f_text)
            ws_pay.write_number(idx_a, 1, _f(av["0-7"]), f_num)
            ws_pay.write_number(idx_a, 2, _f(av["8-30"]), f_num)
            ws_pay.write_number(idx_a, 3, _f(av["31-60"]), f_num)
            ws_pay.write_number(idx_a, 4, _f(av["60+"]), f_num)
            ws_pay.write_number(idx_a, 5, _f(av["total"]), f_num)
    ws_pay.freeze_panes(1, 0)
    for c, w in enumerate((26, 12, 16, 14, 14, 15)):
        ws_pay.set_column(c, c, w)

    # ------------------------------------------------------------------
    # Sheet 9: Needs Checking
    # ------------------------------------------------------------------
    ws_nc = sheets["Needs Checking"]
    nc_hdrs = ["Bill Date", "Invoice Number", "Supplier Name", "Invoice Total", "Flag Reason", "Resolved?"]
    for c, h in enumerate(nc_hdrs):
        ws_nc.write(0, c, h, f_hdr)
    nc_sorted = sorted(needs_checking_rows, key=lambda x: abs(x["total"]), reverse=True)
    for r_i, ncr in enumerate(nc_sorted, start=1):
        if ncr["date"]:
            ws_nc.write_datetime(r_i, 0, datetime.combine(ncr["date"], datetime.min.time()), f_date)
        else:
            ws_nc.write_string(r_i, 0, ncr["rawDate"], f_text)
        ws_nc.write_string(r_i, 1, ncr["inv"], f_text)
        ws_nc.write_string(r_i, 2, ncr["vendor"], f_text)
        ws_nc.write_number(r_i, 3, _f(ncr["total"]), f_num)
        ws_nc.write_string(r_i, 4, ncr["reason"], f_amber)
        ws_nc.write_string(r_i, 5, "", f_text)
    if nc_sorted:
        ws_nc.add_table(0, 0, len(nc_sorted), len(nc_hdrs) - 1, {"name": "NeedsCheckingTbl", "style": "Table Style Light 9", "columns": [{"header": h, "header_format": f_hdr} for h in nc_hdrs]})
        ws_nc.data_validation(1, 5, len(nc_sorted), 5, {"validate": "list", "source": ["Yes", "No"]})
    ws_nc.freeze_panes(1, 0)
    for c, w in enumerate((13, 16, 28, 15, 44, 12)):
        ws_nc.set_column(c, c, w)

    # ------------------------------------------------------------------
    # Sheet 2: Summary (KPIs, Rate-wise SUMIFS, Top 5 Suppliers, Category Share, Native Charts)
    # ------------------------------------------------------------------
    ws_sum = sheets["Summary"]
    ws_sum.hide_gridlines(2)
    ws_sum.merge_range(0, 0, 0, 6, f"Receipt Agent — Accounting Summary ({period_str})", f_title)
    ws_sum.set_row(0, 28)

    if n_reg == 0:
        ws_sum.write_string(2, 0, "No confirmed bills in this period.", f_bold)
        sum_grand_cell = "Summary!B5"
        ws_sum.write_number(4, 1, 0.0, f_num_bold)
        ws_sum.write_number(5, 1, 0.0, f_num_bold)
        ws_sum.write_number(6, 1, 0.0, f_num_bold)
        ws_sum.write_number(7, 1, 0, f_int_bold)
        ws_sum.write_number(8, 1, 0, f_int_bold)
    else:
        sum_grand_cell = "Summary!B11"
        ws_sum.write_string(2, 0, "Metric", f_hdr)
        ws_sum.write_string(2, 1, "Amount / Count", f_hdr)
        kpi_rows = [
            ("Total Purchases (Taxable)", f"='GST Register'!J{reg_tot_excel}", _f(tot_taxable), f_num),
            ("CGST", f"='GST Register'!K{reg_tot_excel}", _f(tot_cgst), f_num),
            ("SGST", f"='GST Register'!L{reg_tot_excel}", _f(tot_sgst), f_num),
            ("IGST", f"='GST Register'!M{reg_tot_excel}", _f(tot_igst), f_num),
            ("Cess", f"='GST Register'!N{reg_tot_excel}", _f(tot_cess), f_num),
            ("Total Tax", f"='GST Register'!O{reg_tot_excel}", _f(tot_tax), f_num),
            ("Round-off", f"='GST Register'!P{reg_tot_excel}", _f(tot_round), f_num),
            ("Grand Total", f"='GST Register'!Q{reg_tot_excel}", _f(tot_grand), f_num_bold),
            ("ITC-Eligible Tax (for CA review)", f"=SUMIFS('GST Register'!O2:O{reg_last_data_row},'GST Register'!U2:U{reg_last_data_row},\"Eligible (CA review)\")", _f(itc_eligible), f_num),
            ("Blocked / Unverified Tax", f"=SUMIFS('GST Register'!O2:O{reg_last_data_row},'GST Register'!U2:U{reg_last_data_row},\"Blocked / Verify\")", _f(blocked_tax), f_num),
            ("Confirmed Bills", f"=COUNTIF('GST Register'!T2:T{reg_last_data_row},\"confirmed\")", confirmed_cnt, f_int),
            ("Bills Needing Checking", f"=COUNTIF('GST Register'!T2:T{reg_last_data_row},\"needs checking\")", needs_check_cnt, f_int),
        ]
        for off, (lbl, form, cval, fmt) in enumerate(kpi_rows, start=3):
            ws_sum.write_string(off, 0, lbl, f_bold if lbl == "Grand Total" else f_text)
            ws_sum.write_formula(off, 1, form, fmt, cval)

        # Rate-wise tax table (SUMIFS against Rate-wise Tax)
        ws_sum.write_string(2, 3, "Rate Bucket", f_hdr)
        ws_sum.write_string(2, 4, "Taxable Value", f_hdr)
        ws_sum.write_string(2, 5, "CGST", f_hdr)
        ws_sum.write_string(2, 6, "SGST", f_hdr)
        ws_sum.write_string(2, 7, "IGST", f_hdr)
        buckets = ("0%", "5%", "12%", "18%", "28%", "Other")
        for b_i, bname in enumerate(buckets, start=3):
            ba = rate_bucket_agg[bname]
            ws_sum.write_string(b_i, 3, bname, f_text)
            ws_sum.write_formula(b_i, 4, f"=SUMIFS('Rate-wise Tax'!G2:G{rate_last},'Rate-wise Tax'!F2:F{rate_last},D{b_i+1})", f_num, _f(ba["taxable"]))
            ws_sum.write_formula(b_i, 5, f"=SUMIFS('Rate-wise Tax'!H2:H{rate_last},'Rate-wise Tax'!F2:F{rate_last},D{b_i+1})", f_num, _f(ba["cgst"]))
            ws_sum.write_formula(b_i, 6, f"=SUMIFS('Rate-wise Tax'!I2:I{rate_last},'Rate-wise Tax'!F2:F{rate_last},D{b_i+1})", f_num, _f(ba["sgst"]))
            ws_sum.write_formula(b_i, 7, f"=SUMIFS('Rate-wise Tax'!J2:J{rate_last},'Rate-wise Tax'!F2:F{rate_last},D{b_i+1})", f_num, _f(ba["igst"]))
        ws_sum.write_string(9, 3, "Total", f_bold)
        ws_sum.write_formula(9, 4, "=SUM(E4:E9)", f_num_bold, _f(tot_taxable))
        ws_sum.write_formula(9, 5, "=SUM(F4:F9)", f_num_bold, _f(tot_cgst))
        ws_sum.write_formula(9, 6, "=SUM(G4:G9)", f_num_bold, _f(tot_sgst))
        ws_sum.write_formula(9, 7, "=SUM(H4:H9)", f_num_bold, _f(tot_igst))

        # Business/Personal split ONLY if both exist
        if len(biz_personal_agg) >= 2:
            ws_sum.write_string(12, 3, "Business vs Personal", f_subhdr)
            ws_sum.write_string(13, 3, "Type", f_hdr)
            ws_sum.write_string(13, 4, "Bills", f_hdr)
            ws_sum.write_string(13, 5, "Total", f_hdr)
            for bp_i, (bpt, bpv) in enumerate(sorted(biz_personal_agg.items()), start=14):
                ws_sum.write_string(bp_i, 3, bpt.title(), f_text)
                ws_sum.write_number(bp_i, 4, bpv["count"], f_int)
                ws_sum.write_number(bp_i, 5, _f(bpv["total"]), f_num)

        # Native XlsxWriter Charts
        if sup_sorted:
            ch_sup = wb.add_chart({"type": "bar"})
            ch_sup.add_series({
                "name": "Spend (INR)",
                "categories": ["Suppliers", 1, 0, min(5, len(sup_sorted)), 0],
                "values": ["Suppliers", 1, 5, min(5, len(sup_sorted)), 5],
                "fill": {"color": "#2563EB"},
            })
            ch_sup.set_title({"name": "Top 5 Suppliers"})
            ch_sup.set_x_axis({"name": "Total (INR)"})
            ch_sup.set_legend({"none": True})
            ws_sum.insert_chart("A17", ch_sup, {"x_scale": 1.0, "y_scale": 0.95})

        if cat_sorted:
            ch_cat = wb.add_chart({"type": "column"})
            ch_cat.add_series({
                "name": "Category Spend",
                "categories": ["Categories", 1, 0, min(8, len(cat_sorted)), 0],
                "values": ["Categories", 1, 4, min(8, len(cat_sorted)), 4],
                "fill": {"color": "#1F2A5C"},
            })
            ch_cat.set_title({"name": "Spend by Category"})
            ch_cat.set_y_axis({"name": "Total (INR)"})
            ch_cat.set_legend({"none": True})
            ws_sum.insert_chart("E17", ch_cat, {"x_scale": 1.05, "y_scale": 0.95})

    wb.define_name("SummaryTotal", f"={sum_grand_cell}")
    for c, w in enumerate((30, 18, 4, 16, 15, 13, 13, 13)):
        ws_sum.set_column(c, c, w)

    # ------------------------------------------------------------------
    # Sheet 10: Checks (Reconciliation + GSTR-2B Matching Helper)
    # ------------------------------------------------------------------
    ws_chk = sheets["Checks"]
    for c, h in enumerate(("Check", "Left Value", "Right Value", "Difference", "Status")):
        ws_chk.write_string(0, c, h, f_hdr)
    checks_data = [
        ("GST Register Total = Summary Grand Total", f"='GST Register'!Q{reg_tot_excel}", f"={sum_grand_cell}", _f(tot_grand), _f(tot_grand)),
        ("Rate-wise Tax = GST Register Tax", f"='Rate-wise Tax'!L{rate_tot_excel}", f"='GST Register'!O{reg_tot_excel}", _f(tot_tax), _f(tot_tax)),
        ("Suppliers Total = GST Register Total", f"=Suppliers!F{sup_tot_excel}", f"='GST Register'!Q{reg_tot_excel}", _f(tot_grand), _f(tot_grand)),
        ("Register Row Count = Bill Count", f"=COUNTA('GST Register'!A2:A{reg_last_data_row})" if n_reg > 0 else "=0", f"={sum_grand_cell.replace('B11', 'B14')}+{sum_grand_cell.replace('B11', 'B15')}" if n_reg > 0 else "=0", n_reg, n_reg),
    ]
    for r_i, (cname, f_left, f_right, v_left, v_right) in enumerate(checks_data, start=1):
        er = r_i + 1
        ws_chk.write_string(r_i, 0, cname, f_text)
        fmt_v = f_int if "Count" in cname else f_num
        ws_chk.write_formula(r_i, 1, f_left, fmt_v, v_left)
        ws_chk.write_formula(r_i, 2, f_right, fmt_v, v_right)
        ws_chk.write_formula(r_i, 3, f"=B{er}-C{er}", fmt_v, 0)
        ws_chk.write_formula(r_i, 4, f'=IF(ABS(D{er})<=0.05,"OK","MISMATCH")', f_green, "OK")
    ws_chk.conditional_format(1, 4, 4, 4, {"type": "cell", "criteria": "==", "value": '"OK"', "format": f_green})
    ws_chk.conditional_format(1, 4, 4, 4, {"type": "cell", "criteria": "==", "value": '"MISMATCH"', "format": f_red})

    # GSTR-2B Matching Helper
    ws_chk.write_string(7, 0, "GSTR-2B Matching Helper (paste 2B invoice no, taxable, tax in D:F)", f_subhdr)
    for c, h in enumerate(("Register Invoice No", "Register Taxable", "Register Tax", "2B Invoice Number", "2B Taxable Value", "2B Tax", "Match Status")):
        ws_chk.write_string(8, c, h, f_hdr)
    for idx_2b, rr in enumerate(register_rows, start=9):
        er = idx_2b + 1
        ws_chk.write_string(idx_2b, 0, rr["inv"], f_text)
        ws_chk.write_number(idx_2b, 1, _f(rr["taxable"]), f_num)
        ws_chk.write_number(idx_2b, 2, _f(rr["tax"]), f_num)
        ws_chk.write_string(idx_2b, 3, "", f_text)
        ws_chk.write_string(idx_2b, 4, "", f_num)
        ws_chk.write_string(idx_2b, 5, "", f_num)
        ws_chk.write_formula(idx_2b, 6, f'=IF(D{er}="","",IF(AND(A{er}=D{er},ABS(C{er}-F{er})<=1),"MATCH","MISMATCH"))', f_text, "")
    ws_chk.freeze_panes(1, 0)
    for c, w in enumerate((38, 16, 16, 16, 16, 14, 15)):
        ws_chk.set_column(c, c, w)

    # ------------------------------------------------------------------
    # Sheet 11: Bill Index
    # ------------------------------------------------------------------
    ws_idx = sheets["Bill Index"]
    for c, h in enumerate(("Sr No", "Bill Date", "Supplier", "Invoice Number", "Invoice Total", "Archive File")):
        ws_idx.write_string(0, c, h, f_hdr)
    for r_i, rr in enumerate(register_rows, start=1):
        ws_idx.write_number(r_i, 0, rr["sr"], f_int)
        if rr["date"]:
            ws_idx.write_datetime(r_i, 1, datetime.combine(rr["date"], datetime.min.time()), f_date)
        else:
            ws_idx.write_string(r_i, 1, rr["rawDate"], f_text)
        ws_idx.write_string(r_i, 2, rr["vendor"], f_text)
        ws_idx.write_string(r_i, 3, rr["inv"], f_text)
        ws_idx.write_number(r_i, 4, _f(rr["total"]), f_num)
        rel_path = archive_map.get(rr["eid"]) or ""
        if rel_path:
            ws_idx.write_url(r_i, 5, f"external:{rel_path}", f_link, string=rel_path)
        else:
            ws_idx.write_string(r_i, 5, rr["origFile"] or "Not included", f_text)
    ws_idx.freeze_panes(1, 0)
    for c, w in enumerate((8, 13, 28, 16, 15, 38)):
        ws_idx.set_column(c, c, w)

    # ------------------------------------------------------------------
    # Sheet 1: Cover
    # ------------------------------------------------------------------
    ws_cov = sheets["Cover"]
    ws_cov.hide_gridlines(2)
    ws_cov.merge_range(0, 0, 0, 4, "Receipt Agent: Accountant Pack", f_title)
    ws_cov.set_row(0, 30)

    meta = [
        ("Business Name", biz_name or "Not set"),
        ("GSTIN", user_gstin or "Not set"),
        ("Period", period_str),
        ("Prepared On (IST)", ist_now().strftime("%d-%b-%Y %H:%M IST")),
        ("Scope", "Confirmed bills only" if status_filter.upper() == "CONFIRMED" else "All bills (incl. unconfirmed)"),
        ("Bills Count", len(ordered)),
        ("Status Summary", f"{needs_check_cnt} bill(s) need checking" if needs_check_cnt else "All bills verified"),
    ]
    for m_i, (k, v) in enumerate(meta, start=2):
        ws_cov.write_string(m_i, 0, k, f_bold)
        if isinstance(v, int):
            ws_cov.write_number(m_i, 1, v, f_int)
        else:
            ws_cov.write_string(m_i, 1, str(v), f_text)

    # 4 KPI Boxes on Cover
    cov_kpis = [
        ("Total Purchases", f"={sum_grand_cell.replace('B11', 'B4')}" if n_reg > 0 else "=0", _f(tot_taxable), f_kpi_val),
        ("Total GST", f"={sum_grand_cell.replace('B11', 'B9')}" if n_reg > 0 else "=0", _f(tot_tax), f_kpi_val),
        ("ITC-Eligible (CA review)", f"={sum_grand_cell.replace('B11', 'B12')}" if n_reg > 0 else "=0", _f(itc_eligible), f_kpi_val),
        ("Needs Checking", f"={sum_grand_cell.replace('B11', 'B15')}" if n_reg > 0 else "=0", needs_check_cnt, f_kpi_int),
    ]
    for k_i, (klbl, kform, kval, kfmt) in enumerate(cov_kpis):
        ws_cov.write_string(10, k_i, klbl, f_kpi_lbl)
        ws_cov.write_formula(11, k_i, kform, kfmt, kval)

    # Sheet index with internal hyperlinks
    ws_cov.write_string(13, 0, "Sheet Index", f_subhdr)
    for s_i, sname in enumerate(SHEET_NAMES[1:], start=14):
        ws_cov.write_url(s_i, 0, f"internal:'{sname}'!A1", f_link, string=sname)

    # Legend + Disclaimer
    ws_cov.write_string(13, 2, "Legend", f_subhdr)
    ws_cov.write_string(14, 2, "Missing / invalid GSTIN", f_red)
    ws_cov.write_string(15, 2, "Needs checking / warning", f_amber)
    ws_cov.write_string(16, 2, "OK / verified", f_green)
    ws_cov.merge_range(25, 0, 26, 4, "Prepared from extracted data for your accountant. Not a GST return. Verify before filing.", f_note)
    for c, w in enumerate((26, 26, 26, 24, 18)):
        ws_cov.set_column(c, c, w)

    wb.close()
    return buf.getvalue()
