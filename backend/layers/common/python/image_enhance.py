"""Shared Pillow image preprocessing utilities with 'ocr' and 'archive' profiles."""

from __future__ import annotations

import io
from typing import Any

from PIL import Image, ImageEnhance, ImageOps, ImageStat

from config import (
    AUTO_PREPROCESS_MIN_LONGEST_SIDE,
    AUTO_PREPROCESS_MIN_LUMINANCE_STDDEV,
    MAX_PREPROCESS_OCR_DIM,
    MAX_WARRANTY_ENHANCED_DIM,
    WARRANTY_ENHANCED_QUALITY,
)

OCR_ENHANCED_QUALITY = 90
_IMAGE_MIME_TYPES = frozenset({"image/jpeg", "image/jpg", "image/png"})


def is_image_content_type(content_type: str | None) -> bool:
    """Return True when `content_type` is an image supported by Pillow enhancement."""
    return str(content_type or "").strip().lower() in _IMAGE_MIME_TYPES


def _flatten_alpha_white(img: Image.Image) -> Image.Image:
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def _cap_longest_side(img: Image.Image, max_dim: int) -> Image.Image:
    w, h = img.size
    longest = max(w, h)
    if longest <= max_dim:
        return img
    scale = max_dim / float(longest)
    new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
    resampling = getattr(Image, "Resampling", Image).LANCZOS
    return img.resize(new_size, resampling)


def evaluate_ocr_preprocess_heuristics(
    image_bytes: bytes,
    *,
    min_longest_side: int = AUTO_PREPROCESS_MIN_LONGEST_SIDE,
    min_luminance_stddev: float = AUTO_PREPROCESS_MIN_LUMINANCE_STDDEV,
) -> tuple[bool, dict[str, Any]]:
    """
    Inspect image dimensions and luminance contrast without mutating pixels.
    Returns `(should_preprocess, metrics)` triggering when longest side < 900 px
    or luminance standard deviation < threshold.
    """
    with Image.open(io.BytesIO(image_bytes)) as img:
        oriented = ImageOps.exif_transpose(img)
        w, h = oriented.size
        longest = max(w, h)
        gray = _flatten_alpha_white(oriented).convert("L")
        stddev = float(ImageStat.Stat(gray).stddev[0])

    reasons: list[str] = []
    if longest < min_longest_side:
        reasons.append("small_dimensions")
    if stddev < min_luminance_stddev:
        reasons.append("low_contrast")

    return bool(reasons), {
        "width": w,
        "height": h,
        "longestSide": longest,
        "luminanceStddev": round(stddev, 2),
        "reason": ",".join(reasons) if reasons else "acceptable",
    }


def enhance_image_bytes(
    image_bytes: bytes,
    *,
    profile: str = "archive",
) -> tuple[bytes, dict[str, Any]]:
    """
    Enhance raw image bytes using the requested profile without touching the source file:
    - 'archive': EXIF orient, grayscale, autocontrast, contrast +20%, cap 3000px, JPEG q88.
    - 'ocr': EXIF orient, RGB (white bg on alpha), cap 3000px, mild autocontrast, mild sharpen, JPEG q90.
    """
    prof = str(profile or "archive").strip().lower()
    if prof not in ("archive", "ocr"):
        raise ValueError(f"Unsupported image enhancement profile '{profile}'.")

    with Image.open(io.BytesIO(image_bytes)) as img:
        oriented = ImageOps.exif_transpose(img)
        if prof == "archive":
            processed = _flatten_alpha_white(oriented).convert("L")
            processed = ImageOps.autocontrast(processed, cutoff=1)
            processed = ImageEnhance.Contrast(processed).enhance(1.2)
            processed = _cap_longest_side(processed, MAX_WARRANTY_ENHANCED_DIM)
            quality = WARRANTY_ENHANCED_QUALITY
        else:
            processed = _flatten_alpha_white(oriented)
            processed = _cap_longest_side(processed, MAX_PREPROCESS_OCR_DIM)
            processed = ImageOps.autocontrast(processed, cutoff=0.5)
            processed = ImageEnhance.Sharpness(processed).enhance(1.3)
            quality = OCR_ENHANCED_QUALITY

        out_w, out_h = processed.size
        out_buf = io.BytesIO()
        processed.save(
            out_buf,
            format="JPEG",
            quality=quality,
            optimize=True,
        )
        out_bytes = out_buf.getvalue()

    return out_bytes, {
        "profile": prof,
        "originalBytes": len(image_bytes),
        "outputBytes": len(out_bytes),
        "width": out_w,
        "height": out_h,
    }
