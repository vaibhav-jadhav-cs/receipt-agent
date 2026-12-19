"""Deterministic filename & ZIP path sanitisation helpers (safe across Windows/Linux/ZIP)."""

from __future__ import annotations

import os
import re
import unicodedata

# Windows DOS device names (case-insensitive, checked with or without extensions)
WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def _is_safe_pack_char(ch: str) -> bool:
    if ch in ("-", "_"):
        return True
    cat = unicodedata.category(ch)
    # Keep Unicode letters (L*) and digits (N*)
    return bool(cat and cat[0] in ("L", "N"))


def sanitize_pack_segment(
    raw: str | None,
    *,
    fallback: str = "item",
    max_len: int = 120,
) -> str:
    """
    Sanitise a single path segment (folder or file stem) deterministically:
    - NFKC normalise and remove null bytes
    - Block path separators (`/`, `\\`) and `..` completely
    - Keep only Unicode letters, digits, hyphen and underscore; convert all else to `_`
    - Collapse consecutive underscores, strip leading/trailing dots, spaces and underscores
    - Block Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9)
    - Cap length at `max_len` (default 120)
    """
    if raw is None:
        return fallback
    text = unicodedata.normalize("NFKC", str(raw)).replace("\x00", "")
    # Neutralize path traversal and path separators before filtering
    while ".." in text:
        text = text.replace("..", "_")
    text = text.replace("/", "_").replace("\\", "_").strip(". \t\r\n")

    mapped = "".join(ch if _is_safe_pack_char(ch) else "_" for ch in text)
    collapsed = re.sub(r"_+", "_", mapped).strip("._ ")
    if not collapsed:
        collapsed = fallback

    # Cap length safely before reserved-name suffixing
    max_cap = max(1, int(max_len))
    collapsed = collapsed[:max_cap].strip("._ ") or fallback

    stem_check = collapsed.split(".", 1)[0].upper()
    if stem_check in WINDOWS_RESERVED_NAMES:
        suffix = "_file"
        trimmed = collapsed[: max(1, max_cap - len(suffix))].strip("._ ") or "f"
        collapsed = f"{trimmed}{suffix}"

    return collapsed[:max_cap]


class DeduplicatedPathAllocator:
    """
    Deterministically allocate unique relative ZIP paths, appending `_2`, `_3`, ...
    before the extension on case-insensitive collisions.
    """

    def __init__(self) -> None:
        self._used_lower: set[str] = set()

    def allocate(
        self,
        folder_segments: list[str],
        stem: str,
        ext: str | None = None,
        *,
        max_segment_len: int = 120,
    ) -> str:
        safe_folders = [
            sanitize_pack_segment(seg, fallback="folder", max_len=max_segment_len)
            for seg in folder_segments
            if seg is not None
        ]
        clean_ext = ""
        if ext:
            ext_part = sanitize_pack_segment(ext.lstrip("."), fallback="bin", max_len=12)
            clean_ext = f".{ext_part}" if ext_part else ""

        base_limit = max(1, max_segment_len - len(clean_ext))
        safe_stem = sanitize_pack_segment(stem, fallback="receipt", max_len=base_limit)
        prefix = "/".join(safe_folders)

        def _full_path(candidate_stem: str) -> str:
            filename = f"{candidate_stem}{clean_ext}"
            return f"{prefix}/{filename}" if prefix else filename

        candidate = _full_path(safe_stem)
        if candidate.casefold() not in self._used_lower:
            self._used_lower.add(candidate.casefold())
            return candidate

        idx = 2
        while True:
            suffix = f"_{idx}"
            trimmed_stem = safe_stem[: max(1, base_limit - len(suffix))].strip("._ ") or "r"
            # Re-check reserved names in case trimming somehow produced one
            if trimmed_stem.upper() in WINDOWS_RESERVED_NAMES:
                trimmed_stem = f"{trimmed_stem}_f"[: max(1, base_limit - len(suffix))]
            cand = _full_path(f"{trimmed_stem}{suffix}")
            if cand.casefold() not in self._used_lower:
                self._used_lower.add(cand.casefold())
                return cand
            idx += 1


def normalize_zip_extension(content_type: str | None, s3_key: str | None) -> str:
    """Resolve safe file extension for an archived original receipt."""
    ct = str(content_type or "").lower().strip()
    if "pdf" in ct:
        return "pdf"
    if "png" in ct:
        return "png"
    if "jpeg" in ct or "jpg" in ct:
        return "jpg"
    if s3_key:
        _, ext = os.path.splitext(str(s3_key))
        ext = ext.lstrip(".").lower()
        if ext in ("jpg", "jpeg", "png", "pdf"):
            return "jpg" if ext == "jpeg" else ext
    return "bin"
