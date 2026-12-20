"""Pure merge logic combining Textract and Bedrock vision extractions."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from parsing import decimals_to_str

_SCALAR_FIELDS: tuple[str, ...] = (
    "vendorName",
    "vendorAddress",
    "invoiceNumber",
    "invoiceDate",
    "currency",
    "subtotal",
    "tax",
    "roundOff",
    "total",
    "taxableValue",
    "cgst",
    "sgst",
    "igst",
    "cess",
    "gstin",
)

_DISAGREE_CHECK_FIELDS = frozenset({"total", "invoiceDate"})
_MONEY_FIELDS = frozenset({"subtotal", "tax", "roundOff", "total", "taxableValue", "cgst", "sgst", "igst", "cess"})
_TAX_BREAKUP_RATE_KEYS = ("cgst", "sgst", "igst", "cess")


def _values_equal(field: str, a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if field in _MONEY_FIELDS:
        try:
            return Decimal(str(a)) == Decimal(str(b))
        except InvalidOperation:
            return str(a).strip() == str(b).strip()
    return str(a).strip() == str(b).strip()


def _textract_field_confidence(textract_ext: dict[str, Any], field: str) -> float:
    conf_map = textract_ext.get("fieldConfidence") or {}
    if field in conf_map and isinstance(conf_map[field], (int, float, Decimal)):
        return float(conf_map[field])
    # Textract does not emit standalone confidence keys for currency/gstin;
    # infer from total confidence or regex validity when present.
    if field == "currency" and textract_ext.get("currency"):
        return float(conf_map.get("total", 0.0))
    if field == "gstin" and textract_ext.get("gstin"):
        return 95.0
    return 0.0


def _bedrock_field_confidence(bedrock_ext: dict[str, Any], field: str) -> float:
    conf_map = bedrock_ext.get("fieldConfidence") or {}
    raw = conf_map.get(field)
    if isinstance(raw, (int, float, Decimal)):
        return float(raw)
    return 70.0 if bedrock_ext.get(field) is not None else 0.0


def merge_extractions(
    textract_ext: dict[str, Any],
    bedrock_ext: dict[str, Any] | None = None,
    threshold: float = 80.0,
    bedrock_issues: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Merge Textract and Bedrock vision extractions per field:
    - Keep Textract value when its confidence >= threshold.
    - Otherwise use Bedrock value (if present), else fall back to Textract.
    - If both exist and disagree on `total` or `invoiceDate`, keep Bedrock only
      when Textract confidence < threshold, and ALWAYS emit `SOURCES_DISAGREE`.
    - Track per-field source in `fieldSource` and conflicting raw values in `alternatives`.
    """
    issues: list[dict[str, Any]] = list(bedrock_issues or [])
    field_source: dict[str, str] = {}
    alternatives: dict[str, dict[str, Any]] = {}
    merged_conf: dict[str, float] = {}
    merged: dict[str, Any] = {}

    if bedrock_ext is None:
        for field in _SCALAR_FIELDS:
            val = textract_ext.get(field)
            merged[field] = val
            field_source[field] = "textract" if val is not None else "none"
            t_conf = _textract_field_confidence(textract_ext, field)
            if val is not None or field in ("vendorName", "invoiceDate", "total"):
                merged_conf[field] = t_conf if val is not None else 0.0

        t_items = textract_ext.get("lineItems") or []
        merged["lineItems"] = t_items
        field_source["lineItems"] = "textract" if t_items else "none"
        merged["rates"] = {
            k: (textract_ext.get("rates") or {}).get(k) for k in _TAX_BREAKUP_RATE_KEYS
        }
        merged["taxSlabs"] = textract_ext.get("taxSlabs") or []
        merged["taxBreakupSource"] = textract_ext.get("taxBreakupSource") or "NONE"
        merged["taxableValueDerived"] = bool(textract_ext.get("taxableValueDerived", False))
        merged["fieldConfidence"] = merged_conf
        merged["fieldGeometry"] = textract_ext.get("fieldGeometry") or {}
        merged["fieldSource"] = field_source
        merged["alternatives"] = alternatives
        merged["overallConfidence"] = min(
            merged_conf.get("vendorName", 0.0),
            merged_conf.get("invoiceDate", 0.0),
            merged_conf.get("total", 0.0),
        )
        merged["source"] = textract_ext.get("source") or "textract"
        return {"extraction": merged, "issues": issues}

    used_bedrock = False

    for field in _SCALAR_FIELDS:
        t_val = textract_ext.get(field)
        b_val = bedrock_ext.get(field)
        t_conf = _textract_field_confidence(textract_ext, field)
        b_conf = _bedrock_field_confidence(bedrock_ext, field)

        if (t_val is not None or b_val is not None) and not _values_equal(field, t_val, b_val):
            alternatives[field] = {
                "textract": decimals_to_str(t_val),
                "bedrock": decimals_to_str(b_val),
            }

        if field in _DISAGREE_CHECK_FIELDS and t_val is not None and b_val is not None:
            if not _values_equal(field, t_val, b_val):
                issues.append(
                    {
                        "code": "SOURCES_DISAGREE",
                        "severity": "WARNING",
                        "field": field,
                        "message": (
                            f"Textract ({decimals_to_str(t_val)}) and Bedrock AI "
                            f"({decimals_to_str(b_val)}) disagree on {field}."
                        ),
                    }
                )

        if t_val is not None and t_conf >= threshold:
            merged[field] = t_val
            field_source[field] = "textract"
            merged_conf[field] = t_conf
        elif b_val is not None:
            merged[field] = b_val
            field_source[field] = "bedrock_vision"
            merged_conf[field] = b_conf
            used_bedrock = True
        elif t_val is not None:
            merged[field] = t_val
            field_source[field] = "textract"
            merged_conf[field] = t_conf
        else:
            merged[field] = None
            field_source[field] = "none"
            if field in ("vendorName", "invoiceDate", "total"):
                merged_conf[field] = 0.0

    t_items = textract_ext.get("lineItems") or []
    b_items = bedrock_ext.get("lineItems") or []
    t_overall = float(textract_ext.get("overallConfidence") or 0.0)
    if t_items and (t_overall >= threshold or not b_items):
        merged["lineItems"] = t_items
        field_source["lineItems"] = "textract"
    elif b_items:
        merged["lineItems"] = b_items
        field_source["lineItems"] = "bedrock_vision"
        used_bedrock = True
    else:
        merged["lineItems"] = []
        field_source["lineItems"] = "none"

    merged["rates"] = {
        k: (textract_ext.get("rates") or {}).get(k) for k in _TAX_BREAKUP_RATE_KEYS
    }
    t_slabs = textract_ext.get("taxSlabs") or []
    b_slabs = bedrock_ext.get("taxSlabs") or []

    def _slab_sum(slabs: list[dict[str, Any]]) -> Decimal:
        total_s = Decimal("0")
        for s in slabs:
            if not isinstance(s, dict):
                continue
            for ck in _TAX_BREAKUP_RATE_KEYS:
                val = s.get(ck)
                if val is not None:
                    try:
                        total_s += Decimal(str(val))
                    except InvalidOperation:
                        pass
        return total_s

    use_bedrock_slabs = False
    if b_slabs:
        if not t_slabs:
            use_bedrock_slabs = True
        else:
            stated_tax = merged.get("tax")
            if stated_tax is not None:
                try:
                    t_diff = abs(_slab_sum(t_slabs) - Decimal(str(stated_tax)))
                    b_diff = abs(_slab_sum(b_slabs) - Decimal(str(stated_tax)))
                    if b_diff < t_diff and b_diff <= Decimal("1.00"):
                        use_bedrock_slabs = True
                except InvalidOperation:
                    pass
            elif len(b_slabs) > len(t_slabs):
                use_bedrock_slabs = True

    if use_bedrock_slabs:
        merged["taxSlabs"] = b_slabs
        for ck in _TAX_BREAKUP_RATE_KEYS:
            comp_vals = []
            for s in b_slabs:
                if isinstance(s, dict) and s.get(ck) is not None:
                    try:
                        comp_vals.append(Decimal(str(s[ck])))
                    except InvalidOperation:
                        pass
            merged[ck] = sum(comp_vals).quantize(Decimal("0.01")) if comp_vals else None
            field_source[ck] = "bedrock_vision"
        merged["taxBreakupSource"] = "VISION"
        used_bedrock = True
    else:
        merged["taxSlabs"] = t_slabs
        merged["taxBreakupSource"] = textract_ext.get("taxBreakupSource") or "NONE"

    merged["taxableValueDerived"] = bool(textract_ext.get("taxableValueDerived", False))
    merged["fieldConfidence"] = merged_conf
    merged["fieldGeometry"] = textract_ext.get("fieldGeometry") or {}
    merged["fieldSource"] = field_source
    merged["alternatives"] = alternatives
    merged["overallConfidence"] = min(
        merged_conf.get("vendorName", 0.0),
        merged_conf.get("invoiceDate", 0.0),
        merged_conf.get("total", 0.0),
    )
    merged["source"] = "merged" if used_bedrock else (textract_ext.get("source") or "textract")
    return {"extraction": merged, "issues": issues}
