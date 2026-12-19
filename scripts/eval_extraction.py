"""Manual Textract evaluation harness comparing raw uploads vs local OCR preprocessing.

Requires explicit --confirm-cost because calling Amazon Textract AnalyzeExpense incurs AWS charges.
Writes NOTHING to S3, DynamoDB, or any application table.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3

ROOT_DIR = Path(__file__).resolve().parents[1]
LAYER_PYTHON = ROOT_DIR / "backend" / "layers" / "common" / "python"
if str(LAYER_PYTHON) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON))

from image_enhance import enhance_image_bytes  # noqa: E402
from parsing import normalize_textract_expense, parse_amount  # noqa: E402

_EVAL_FIELDS = ("vendorName", "invoiceDate", "total", "gstin", "tax")
_SUPPORTED_EXTS = (".jpg", ".jpeg", ".png", ".pdf")


def discover_eval_pairs(sample_dir: Path) -> list[tuple[Path, Path]]:
    """Find `<name>.jpg|png|pdf` files that have a sibling `<name>.expected.json`."""
    pairs: list[tuple[Path, Path]] = []
    for path in sorted(sample_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in _SUPPORTED_EXTS:
            continue
        expected_path = sample_dir / f"{path.stem}.expected.json"
        if expected_path.is_file():
            pairs.append((path, expected_path))
    return pairs


def _field_matches(field: str, actual: Any, expected: Any) -> bool:
    if expected is None:
        return True
    if actual is None:
        return False
    if field in ("total", "tax"):
        a_dec = parse_amount(str(actual))
        e_dec = parse_amount(str(expected))
        return a_dec is not None and e_dec is not None and abs(a_dec - e_dec) <= Decimal("0.01")
    return " ".join(str(actual).split()).casefold() == " ".join(str(expected).split()).casefold()


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate Textract accuracy on original vs OCR-preprocessed images.")
    parser.add_argument("--sample-dir", default=str(ROOT_DIR / "sample-data"))
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", "receipt-dev"))
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--confirm-cost", action="store_true", help="Required flag confirming Textract API charges.")
    args = parser.parse_args()

    sample_dir = Path(args.sample_dir)
    pairs = discover_eval_pairs(sample_dir)
    if not pairs:
        print(f"No matching <name>.(jpg|png|pdf) + <name>.expected.json pairs found in {sample_dir}.")
        return 0

    img_count = sum(1 for media, _ in pairs if media.suffix.lower() != ".pdf")
    pdf_count = len(pairs) - img_count
    est_calls = (img_count * 2) + pdf_count
    print(f"Discovered {len(pairs)} sample receipt(s) ({img_count} image(s), {pdf_count} PDF(s)).")
    print(f"Estimated Textract AnalyzeExpense calls: {est_calls} (writes nothing to S3 or DynamoDB).")

    if not args.confirm_cost:
        print("Aborted cleanly. Re-run with --confirm-cost to invoke Amazon Textract.")
        return 0

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    textract = session.client("textract")

    stats: dict[str, dict[str, Any]] = {
        mode: {"matched": {f: 0 for f in _EVAL_FIELDS}, "checked": {f: 0 for f in _EVAL_FIELDS}, "confidences": []}
        for mode in ("original", "preprocessed")
    }

    for media_path, expected_path in pairs:
        expected = json.loads(expected_path.read_text(encoding="utf-8"))
        raw_bytes = media_path.read_bytes()

        variants: list[tuple[str, bytes]] = [("original", raw_bytes)]
        if media_path.suffix.lower() != ".pdf":
            prep_bytes, _ = enhance_image_bytes(raw_bytes, profile="ocr")
            variants.append(("preprocessed", prep_bytes))

        for mode, blob in variants:
            resp = textract.analyze_expense(Document={"Bytes": blob})
            norm = normalize_textract_expense(resp)
            stats[mode]["confidences"].append(float(norm.get("overallConfidence") or 0))
            for field in _EVAL_FIELDS:
                if expected.get(field) is not None:
                    stats[mode]["checked"][field] += 1
                    if _field_matches(field, norm.get(field), expected.get(field)):
                        stats[mode]["matched"][field] += 1

    print("\n=== Extraction Evaluation Summary ===")
    for mode in ("original", "preprocessed"):
        confs = stats[mode]["confidences"]
        mean_conf = (sum(confs) / len(confs)) if confs else 0.0
        print(f"\n[{mode.upper()}] runs={len(confs)}, mean overallConfidence={mean_conf:.1f}")
        for field in _EVAL_FIELDS:
            tot = stats[mode]["checked"][field]
            hit = stats[mode]["matched"][field]
            rate = (100.0 * hit / tot) if tot else 0.0
            print(f"  {field:12s}: {hit}/{tot} ({rate:.1f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
