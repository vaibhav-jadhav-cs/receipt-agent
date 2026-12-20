"""Experimental Tally-importable Purchase Vouchers XML generator."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from analytics import is_credit_document, signed_expense_amount, to_decimal

_Q2 = Decimal("0.01")


def _q2(val: Any) -> Decimal:
    d = to_decimal(val) or Decimal("0.00")
    return d.quantize(_Q2, rounding=ROUND_HALF_UP)


def _tally_date(raw: Any) -> str:
    s = str(raw or "").strip()[:10].replace("-", "")
    if len(s) == 8 and s.isdigit():
        return s
    return "20260101"


def build_tally_purchase_vouchers_xml(
    expenses: list[dict[str, Any]],
    *,
    company_name: str = "Receipt Agent",
) -> bytes:
    """
    Build well-formed Tally XML (experimental) for Purchase / Debit-Credit Note vouchers.
    Ledger names used: 'Purchase', 'CGST Input', 'SGST Input', 'IGST Input', and supplier name.
    """
    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "TALLYREQUEST").text = "Import Data"
    body = ET.SubElement(envelope, "BODY")
    imp = ET.SubElement(body, "IMPORTDATA")
    req_desc = ET.SubElement(imp, "REQUESTDESC")
    ET.SubElement(req_desc, "REPORTNAME").text = "Vouchers"
    static_vars = ET.SubElement(req_desc, "STATICVARIABLES")
    ET.SubElement(static_vars, "SVCURRENTCOMPANY").text = company_name or "Receipt Agent"
    req_data = ET.SubElement(imp, "REQUESTDATA")

    for exp in expenses:
        is_credit = is_credit_document(exp)
        vch_type = "Debit Note" if is_credit else "Purchase"
        vendor = str(exp.get("vendorName") or "Cash Supplier").strip()[:80]
        inv_no = str(exp.get("invoiceNumber") or exp.get("expenseId") or "")[:40]
        vch_date = _tally_date(exp.get("invoiceDate"))

        total = abs(_q2(signed_expense_amount(exp, "total") or 0))
        cgst = abs(_q2(exp.get("cgst")))
        sgst = abs(_q2(exp.get("sgst")))
        igst = abs(_q2(exp.get("igst")))
        taxable = abs(_q2(exp.get("subtotal")))
        if taxable == Decimal("0.00") and total > Decimal("0.00"):
            taxable = max(Decimal("0.00"), total - (cgst + sgst + igst))

        msg = ET.SubElement(req_data, "TALLYMESSAGE", {"xmlns:UDF": "TallyUDF"})
        vch = ET.SubElement(msg, "VOUCHER", {"VCHTYPE": vch_type, "ACTION": "Create"})
        ET.SubElement(vch, "DATE").text = vch_date
        ET.SubElement(vch, "VOUCHERTYPENAME").text = vch_type
        ET.SubElement(vch, "VOUCHERNUMBER").text = inv_no
        ET.SubElement(vch, "PARTYLEDGERNAME").text = vendor
        ET.SubElement(vch, "NARRATION").text = f"Receipt Agent import ({vch_date})"

        # Party ledger (Credit for Purchase, Debit for Debit Note)
        party_entry = ET.SubElement(vch, "ALLLEDGERENTRIES.LIST")
        ET.SubElement(party_entry, "LEDGERNAME").text = vendor
        ET.SubElement(party_entry, "ISDEEMEDPOSITIVE").text = "Yes" if is_credit else "No"
        ET.SubElement(party_entry, "AMOUNT").text = f"{(-total if is_credit else total):.2f}"

        # Purchase + Input Tax ledgers
        for ledger_name, amt in (
            ("Purchase", taxable),
            ("CGST Input", cgst),
            ("SGST Input", sgst),
            ("IGST Input", igst),
        ):
            if amt <= Decimal("0.00"):
                continue
            entry = ET.SubElement(vch, "ALLLEDGERENTRIES.LIST")
            ET.SubElement(entry, "LEDGERNAME").text = ledger_name
            ET.SubElement(entry, "ISDEEMEDPOSITIVE").text = "No" if is_credit else "Yes"
            ET.SubElement(entry, "AMOUNT").text = f"{(amt if is_credit else -amt):.2f}"

    return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)
