"""Generate a 6-bill synthetic demo batch for One-Tap Outputs.

Writes synthetic receipt images (PNG) and a manifest JSON into sample-data/demo-batch/.
No AWS calls, no real personal data.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMON_DIR = ROOT / "backend" / "layers" / "common" / "python"
if str(COMMON_DIR) not in sys.path:
    sys.path.insert(0, str(COMMON_DIR))

from validation import compute_gstin_check_char


def make_valid_gstin(prefix14: str) -> str:
    return prefix14 + compute_gstin_check_char(prefix14)

try:
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover
    Image = None
    ImageDraw = None


DEMO_BILLS = [
    {
        "filename": "01_cafe_bengaluru.png",
        "vendorName": "Third Wave Coffee Roasters",
        "invoiceDate": "2026-12-01",
        "category": "Food & Dining",
        "gstin": make_valid_gstin("29AABCT1234F1Z"),
        "taxableValue": "400.00",
        "cgst": "10.00",
        "sgst": "10.00",
        "igst": None,
        "total": "420.00",
        "status": "VALIDATED",
        "lines": ["Third Wave Coffee", "Latte + Sandwich", "Subtotal: Rs 400.00", "CGST 2.5%: 10.00", "SGST 2.5%: 10.00", "Total: Rs 420.00"],
    },
    {
        "filename": "02_cab_airport.png",
        "vendorName": "Uber India Systems Pvt Ltd",
        "invoiceDate": "2026-12-01",
        "category": "Travel",
        "gstin": make_valid_gstin("27AABCU9603R1Z"),
        "taxableValue": "800.00",
        "cgst": "20.00",
        "sgst": "20.00",
        "igst": None,
        "total": "840.00",
        "status": "VALIDATED",
        "lines": ["Uber Trip - Airport", "Base Fare: Rs 800.00", "CGST 2.5%: 20.00", "SGST 2.5%: 20.00", "Total: Rs 840.00"],
    },
    {
        "filename": "03_hotel_mumbai.png",
        "vendorName": "Ginger Hotels Mumbai",
        "invoiceDate": "2026-12-02",
        "category": "Travel",
        "gstin": make_valid_gstin("27AAACG1234M1Z"),
        "taxableValue": "4000.00",
        "cgst": "240.00",
        "sgst": "240.00",
        "igst": None,
        "total": "4480.00",
        "status": "VALIDATED",
        "lines": ["Ginger Hotels", "1 Night Stay", "Taxable: Rs 4000.00", "CGST 6%: 240.00", "SGST 6%: 240.00", "Total: Rs 4480.00"],
    },
    {
        "filename": "04_dinner_team.png",
        "vendorName": "Biryani Blues",
        "invoiceDate": "2026-12-02",
        "category": "Food & Dining",
        "gstin": "27AABCK7241A1Z0",  # deliberate checksum mismatch sample (valid is Y)
        "taxableValue": "1200.00",
        "cgst": "30.00",
        "sgst": "30.00",
        "igst": None,
        "total": "1260.00",
        "status": "VALIDATED",
        "lines": ["Biryani Blues", "Team Dinner + Beer", "Subtotal: Rs 1200.00", "CGST 2.5%: 30.00", "SGST 2.5%: 30.00", "Total: Rs 1260.00"],
    },
    {
        "filename": "05_stationery.png",
        "vendorName": "Staples Office Mart",
        "invoiceDate": "2026-12-03",
        "category": "Office Supplies",
        "gstin": make_valid_gstin("29AAACS5555B1Z"),
        "taxableValue": "1000.00",
        "cgst": None,
        "sgst": None,
        "igst": "180.00",
        "total": "1180.00",
        "status": "VALIDATED",
        "lines": ["Staples Office Mart", "Printer Paper & Pens", "Taxable: Rs 1000.00", "IGST 18%: 180.00", "Total: Rs 1180.00"],
    },
    {
        "filename": "06_blurry_fuel.png",
        "vendorName": "HPCL Fuel Station",
        "invoiceDate": "2026-12-03",
        "category": "Fuel",
        "gstin": None,
        "taxableValue": None,
        "cgst": None,
        "sgst": None,
        "igst": None,
        "total": "1500.00",
        "status": "NEEDS_REVIEW",
        "lines": ["HPCL Pump", "Petrol 15L", "Total: Rs 1500.00 (Blurry)"],
    },
    {
        "filename": "07_multislab_kirana_wholesale.png",
        "vendorName": "Krishna Agro & Spice Wholesalers",
        "invoiceDate": "2026-12-04",
        "category": "Groceries",
        "gstin": f"27AABCK7241A1Z{compute_gstin_check_char('27AABCK7241A1Z')}",
        "taxableValue": "18943.00",
        "cgst": "581.37",
        "sgst": "581.37",
        "igst": None,
        "roundOff": "0.26",
        "total": "20106.00",
        "taxSlabs": [
            {"rate": "2.5", "cgst": "210.75", "sgst": "210.75"},
            {"rate": "6.0", "cgst": "85.50", "sgst": "85.50"},
            {"rate": "9.0", "cgst": "285.12", "sgst": "285.12"},
        ],
        "status": "CONFIRMED",
        "lines": [
            "Krishna Agro & Spice Wholesalers",
            "Sub-Total: Rs 18943.00",
            "CGST 2.5% Rs 210.75 | SGST 2.5% Rs 210.75",
            "CGST 6.0% Rs 85.50 | SGST 6.0% Rs 85.50",
            "CGST 9.0% Rs 285.12 | SGST 9.0% Rs 285.12",
            "Total Tax: Rs 1162.74",
            "Round Off: +Rs 0.26",
            "Grand Total: Rs 20106.00",
        ],
    },
    {
        "filename": "08_multislab_hardware.png",
        "vendorName": "Bharat Hardware & Electricals",
        "invoiceDate": "2026-12-05",
        "category": "Office Supplies",
        "gstin": f"27AABCB1234C1Z{compute_gstin_check_char('27AABCB1234C1Z')}",
        "taxableValue": "15000.00",
        "cgst": "1200.00",
        "sgst": "1200.00",
        "igst": None,
        "total": "17400.00",
        "taxSlabs": [
            {"rate": "6.0", "cgst": "300.00", "sgst": "300.00"},
            {"rate": "9.0", "cgst": "900.00", "sgst": "900.00"},
        ],
        "status": "CONFIRMED",
        "lines": [
            "Bharat Hardware & Electricals",
            "Sub-Total: Rs 15000.00",
            "CGST 6% Rs 300.00 | SGST 6% Rs 300.00",
            "CGST 9% Rs 900.00 | SGST 9% Rs 900.00",
            "Total Tax: Rs 2400.00",
            "Grand Total: Rs 17400.00",
        ],
    },
    {
        "filename": "09_multislab_igst_cess.png",
        "vendorName": "Metro Distributors Pvt Ltd",
        "invoiceDate": "2026-12-06",
        "category": "Business Services",
        "gstin": f"29AABCM5678D1Z{compute_gstin_check_char('29AABCM5678D1Z')}",
        "taxableValue": "20000.00",
        "cgst": None,
        "sgst": None,
        "igst": "4600.00",
        "cess": "400.00",
        "total": "25000.00",
        "taxSlabs": [
            {"rate": "18.0", "igst": "1800.00"},
            {"rate": "28.0", "igst": "2800.00", "cess": "400.00"},
        ],
        "status": "CONFIRMED",
        "lines": [
            "Metro Distributors Pvt Ltd",
            "Sub-Total: Rs 20000.00",
            "IGST 18%: Rs 1800.00",
            "IGST 28%: Rs 2800.00",
            "CESS: Rs 400.00",
            "Total Tax: Rs 5000.00",
            "Grand Total: Rs 25000.00",
        ],
    },
]


def generate_demo_batch(output_dir: Path | str = Path("sample-data/demo-batch")) -> list[Path]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    for bill in DEMO_BILLS:
        img_path = out / bill["filename"]
        if Image is not None and ImageDraw is not None:
            img = Image.new("RGB", (600, 420), color=(250, 250, 252))
            draw = ImageDraw.Draw(img)
            y = 24
            for line in bill["lines"]:
                draw.text((24, y), line, fill=(20, 24, 38))
                y += 32
            img.save(img_path, format="PNG")
        else:
            # Minimal valid 1x1 PNG fallback if Pillow is absent
            img_path.write_bytes(
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
                b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
            )
        created.append(img_path)
    manifest_path = out / "manifest.json"
    manifest_path.write_text(json.dumps(DEMO_BILLS, indent=2), encoding="utf-8")
    created.append(manifest_path)
    return created


if __name__ == "__main__":
    paths = generate_demo_batch()
    print(f"Generated {len(paths)} demo batch files in sample-data/demo-batch/")
