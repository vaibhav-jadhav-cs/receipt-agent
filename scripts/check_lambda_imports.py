"""Static guard: verify every Lambda function's imports are provided by runtime, layers, or requirements.txt."""

from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = ROOT / "template.yaml"
COMMON_DIR = ROOT / "backend" / "layers" / "common" / "python"
STRANDS_REQ = ROOT / "backend" / "layers" / "strands" / "requirements-linux.txt"

# PyPI package name (normalized lowercase) -> top-level Python import names
PKG_TO_IMPORTS: dict[str, set[str]] = {
    "openpyxl": {"openpyxl"},
    "et-xmlfile": {"et_xmlfile"},
    "pillow": {"PIL"},
    "reportlab": {"reportlab"},
    "pydantic": {"pydantic"},
    "strands-agents": {"strands"},
    "google-genai": {"google"},
    "google-auth": {"google"},
    "python-dateutil": {"dateutil"},
    "pyyaml": {"yaml"},
    "requests": {"requests"},
    "httpx": {"httpx"},
    "jsonschema": {"jsonschema"},
    "cryptography": {"cryptography"},
    "pypdf": {"pypdf"},
    "pymupdf": {"fitz"},
}

LAMBDA_RUNTIME_ALLOWED = set(sys.stdlib_module_names) | {
    "boto3",
    "botocore",
    "jmespath",
    "s3transfer",
    "urllib3",
    "dateutil",
    "__future__",
}


class _CfnLoader(yaml.SafeLoader):
    pass


for _tag in (
    "!Ref",
    "!Sub",
    "!GetAtt",
    "!If",
    "!Not",
    "!Equals",
    "!And",
    "!Or",
    "!Select",
    "!Split",
    "!Join",
    "!FindInMap",
    "!ImportValue",
):
    _CfnLoader.add_constructor(
        _tag,
        lambda loader, node, t=_tag: (
            loader.construct_scalar(node)
            if isinstance(node, yaml.ScalarNode)
            else loader.construct_sequence(node)
            if isinstance(node, yaml.SequenceNode)
            else loader.construct_mapping(node)
        ),
    )


def _parse_requirements(req_path: Path) -> set[str]:
    if not req_path.exists():
        return set()
    provided: set[str] = set()
    for raw in req_path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        pkg = re.split(r"[=<>!~\[\];\s]", line, maxsplit=1)[0].strip().lower().replace("_", "-")
        if not pkg:
            continue
        provided.update(PKG_TO_IMPORTS.get(pkg, {pkg.replace("-", "_")}))
    return provided


def _extract_imports(py_path: Path) -> tuple[set[str], set[str]]:
    """Return (top_level_modules, lazy_modules) imported in py_path."""
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    top_level: set[str] = set()
    lazy: set[str] = set()

    def _walk(node: ast.AST, in_func: bool) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            is_fn = in_func or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            for child in ast.iter_child_nodes(node):
                _walk(child, is_fn)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = alias.name.split(".")[0]
                (lazy if in_func else top_level).add(mod)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                mod = node.module.split(".")[0]
                (lazy if in_func else top_level).add(mod)
        for child in ast.iter_child_nodes(node):
            _walk(child, in_func)

    _walk(tree, False)
    return top_level, lazy


def check_all_lambda_imports() -> list[str]:
    doc = yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnLoader)
    globals_fn = (doc.get("Globals") or {}).get("Function") or {}
    global_layers = globals_fn.get("Layers") or []

    common_modules = {p.stem: p for p in COMMON_DIR.glob("*.py")}
    common_reqs = _parse_requirements(COMMON_DIR.parent / "requirements.txt")
    strands_reqs = _parse_requirements(STRANDS_REQ)

    errors: list[str] = []
    resources = doc.get("Resources") or {}
    for fn_name, res in resources.items():
        if res.get("Type") != "AWS::Serverless::Function":
            continue
        props = res.get("Properties") or {}
        code_uri = props.get("CodeUri")
        handler = str(props.get("Handler") or "app.lambda_handler")
        if not isinstance(code_uri, str):
            continue
        fn_dir = ROOT / code_uri
        handler_mod = handler.split(".")[0]
        handler_file = fn_dir / f"{handler_mod}.py"
        if not handler_file.exists():
            errors.append(f"{fn_name}: missing handler file {handler_file}")
            continue

        # Local sibling modules inside the same function directory
        local_fn_mods = {p.stem for p in fn_dir.glob("*.py")}

        # Attached layers (SAM Globals.Function.Layers list is merged with function Layers)
        fn_layers = props.get("Layers") or []
        layer_names = {str(x) for x in (list(global_layers) + list(fn_layers))}
        allowed = set(LAMBDA_RUNTIME_ALLOWED) | local_fn_mods | _parse_requirements(fn_dir / "requirements.txt")
        has_common = "CommonLayer" in layer_names
        has_strands = "StrandsLayer" in layer_names
        if has_common:
            allowed |= common_reqs
        if has_strands:
            allowed |= strands_reqs

        # Walk handler + sibling files + transitively imported CommonLayer modules
        visited_common: set[str] = set()
        fn_py_files = list(fn_dir.glob("*.py"))
        top_imports: set[str] = set()
        fn_lazy_imports: set[str] = set()

        queue_common: list[str] = []
        for pyf in fn_py_files:
            t, lz = _extract_imports(pyf)
            top_imports |= t
            fn_lazy_imports |= lz
            for m in t | lz:
                if has_common and m in common_modules:
                    queue_common.append(m)

        # Handler's own top-level and lazy imports must all be satisfied
        for mod in sorted((top_imports | fn_lazy_imports) - allowed):
            if mod in common_modules and has_common:
                continue
            errors.append(f"{fn_name}: missing package '{mod}' imported in {code_uri}")

        # Transitive CommonLayer imports: top-level imports MUST be satisfied
        while queue_common:
            cmod = queue_common.pop(0)
            if cmod in visited_common:
                continue
            visited_common.add(cmod)
            ct, clz = _extract_imports(common_modules[cmod])
            for m in ct:
                if m in common_modules:
                    queue_common.append(m)
                elif m not in allowed:
                    errors.append(
                        f"{fn_name}: missing package '{m}' top-level imported by CommonLayer/{cmod}.py"
                    )
            for m in clz:
                if m in common_modules:
                    queue_common.append(m)

    return errors


def main() -> int:
    errors = check_all_lambda_imports()
    if errors:
        print(f"Lambda import check FAILED ({len(errors)} issue(s)):")
        for err in errors:
            print(f"  - {err}")
        return 1
    print("Lambda import check passed cleanly (0 missing imports).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
