"""Regression guard: ensure every Lambda in template.yaml has all required imports."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from check_lambda_imports import check_all_lambda_imports


def test_all_lambda_imports_satisfied():
    errors = check_all_lambda_imports()
    assert errors == [], f"Missing Lambda imports: {errors}"
