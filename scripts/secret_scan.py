#!/usr/bin/env python3
"""Repository & git-history secret scanner for Receipt Agent.

Scans working tree files, built frontend/dist bundles (if present), and git object blobs
for leaked AWS keys, private keys, Google/Gemini API keys, Telegram bot tokens, and
high-entropy secret assignments.

Supports explicit inline allowlisting via `secret-scan:allow`.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable

ROOT_DIR = Path(__file__).resolve().parents[1]

_SKIP_DIRS = {
    ".git",
    ".venv",
    "node_modules",
    ".aws-sam",
    "__pycache__",
    ".pytest_cache",
}

_SKIP_REL_PREFIXES = (
    "backend/layers/strands/python",
)

_SYNTHETIC_TEST_ALLOW_MARKERS = (
    "AIzaSyFakeSecretKey",
    "AIzaSyDummyGeminiTestKey",
)

_BINARY_EXTS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".pdf",
    ".zip",
    ".xlsx",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".pyc",
    ".pyd",
    ".so",
    ".dll",
    ".exe",
}

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS_ACCESS_KEY_ID", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "AWS_SECRET_KEY_ASSIGNMENT",
        re.compile(r"(?i)aws_secret_access_key\s*[:=]\s*['\"]?([A-Za-z0-9/+=]{32,})['\"]?"),
    ),
    ("PRIVATE_KEY_BLOCK", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("TELEGRAM_BOT_TOKEN", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
)

_ENV_LINE_RE = re.compile(r"^(?:export\s+)?([A-Z0-9_]+)\s*=\s*['\"]?([^\s'\"#]+)['\"]?")
_PLACEHOLDER_MARKERS = (
    "example",
    "placeholder",
    "your_",
    "changeme",
    "dummy",
    "redacted",
    "xxxx",
    "test",
    "localhost",
    "127.0.0.1",
)


def _shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    counts: dict[str, int] = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    length = float(len(text))
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def scan_text(source_name: str, text: str) -> list[str]:
    """Scan text lines and return human-readable finding strings (redacting matched tokens)."""
    findings: list[str] = []
    norm_source = source_name.replace("\\", "/")
    is_test_file = "/tests/" in f"/{norm_source}" or norm_source.startswith("backend/tests/")
    is_dotenv = Path(source_name).name.startswith(".env") and not source_name.endswith(".env.example")
    for lineno, line in enumerate(text.splitlines(), start=1):
        if "secret-scan:allow" in line:
            continue
        if is_test_file and any(marker in line for marker in _SYNTHETIC_TEST_ALLOW_MARKERS):
            continue
        for rule_name, pattern in _PATTERNS:
            m = pattern.search(line)
            if m:
                findings.append(f"{source_name}:{lineno}: [{rule_name}] matched sensitive pattern")
        if is_dotenv:
            env_m = _ENV_LINE_RE.match(line.strip())
            if env_m:
                var_name, val = env_m.group(1), env_m.group(2)
                low = val.lower()
                if (
                    len(val) >= 24
                    and not any(tok in low for tok in _PLACEHOLDER_MARKERS)
                    and _shannon_entropy(val) >= 3.6
                    and ("KEY" in var_name or "SECRET" in var_name or "TOKEN" in var_name)
                ):
                    findings.append(f"{source_name}:{lineno}: [HIGH_ENTROPY_ENV] {var_name}")
    return findings


def _iter_working_files(root: Path) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        if any(rel_dir == pref or rel_dir.startswith(f"{pref}/") for pref in _SKIP_REL_PREFIXES):
            dirnames[:] = []
            continue
        for fname in filenames:
            p = Path(dirpath) / fname
            if p.suffix.lower() in _BINARY_EXTS:
                continue
            yield p


def _scan_git_history(root: Path) -> list[str]:
    findings: list[str] = []
    try:
        revs = subprocess.check_output(
            ["git", "rev-list", "--objects", "--all"],
            cwd=str(root),
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except Exception:
        return findings

    for line in revs.splitlines():
        parts = line.split(maxsplit=1)
        if len(parts) < 2:
            continue
        sha, path_hint = parts[0], parts[1]
        if Path(path_hint).suffix.lower() in _BINARY_EXTS:
            continue
        if any(seg in path_hint.split("/") for seg in _SKIP_DIRS):
            continue
        try:
            blob_bytes = subprocess.check_output(
                ["git", "cat-file", "-p", sha],
                cwd=str(root),
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            continue
        if b"\x00" in blob_bytes[:4096]:
            continue
        text = blob_bytes.decode("utf-8", errors="replace")
        findings.extend(scan_text(f"git:{sha[:8]}:{path_hint}", text))
    return findings


def run_scan(*, include_history: bool = True) -> list[str]:
    all_findings: list[str] = []
    for path in _iter_working_files(ROOT_DIR):
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        rel = path.relative_to(ROOT_DIR).as_posix()
        all_findings.extend(scan_text(rel, raw.decode("utf-8", errors="replace")))

    if include_history:
        all_findings.extend(_scan_git_history(ROOT_DIR))
    return all_findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan Receipt Agent repo & git history for secrets.")
    parser.add_argument("--no-history", action="store_true", help="Skip git history blob scanning.")
    args = parser.parse_args()

    findings = run_scan(include_history=not args.no_history)
    if findings:
        print("SECRET SCAN FAILED:")
        for item in findings:
            print(f"  - {item}")
        return 1
    print("Secret scan passed cleanly (0 findings).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
