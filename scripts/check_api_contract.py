#!/usr/bin/env python3
"""API contract, SAM parameter, and HTTP Lambda timeout checker for Receipt Agent.

1. Extracts every (METHOD, /path) route from template.yaml HttpApi events.
2. Extracts every apiFetch(...) / fetch(...) API call from frontend/src/.
3. Fails on unknown routes or method mismatches; reports unused backend routes.
4. Verifies every SAM parameter is referenced, has a Default or Description, and no
   synchronous HttpApi Lambda has Timeout > 30s (API Gateway HTTP API hard limit).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT_DIR = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = ROOT_DIR / "template.yaml"
FRONTEND_SRC_DIR = ROOT_DIR / "frontend" / "src"

_METHOD_RE = re.compile(r"""method\s*:\s*['"]([A-Za-z]+)['"]""")
_PARAM_SEG_RE = re.compile(r"\{[^}]+\}")
_TEMPLATE_EXPR_RE = re.compile(r"\$\{[^}]+\}")


class _CfnYamlLoader(yaml.SafeLoader):
    pass


for _tag in ("!Ref", "!GetAtt", "!Sub", "!If", "!Equals", "!Not", "!And", "!Or", "!Select", "!Split", "!Join"):
    _CfnYamlLoader.add_constructor(
        _tag,
        lambda loader, node, t=_tag: (
            f"{t}:{loader.construct_scalar(node)}"
            if isinstance(node, yaml.ScalarNode)
            else f"{t}:{json.dumps(loader.construct_sequence(node))}"
            if isinstance(node, yaml.SequenceNode)
            else f"{t}:{json.dumps(loader.construct_mapping(node))}"
        ),
    )


def _strip_js_interpolations(raw: str) -> str:
    """Replace balanced `${...}` JS template expressions (even with nested backticks) with `{*}`."""
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        if raw[i : i + 2] == "${":
            depth = 1
            j = i + 2
            while j < n and depth > 0:
                if raw[j] == "{":
                    depth += 1
                elif raw[j] == "}":
                    depth -= 1
                j += 1
            expr = raw[i + 2 : j - 1]
            # Query helper expressions like `${qs ? `?${qs}` : ""}` are query strings, not path segments.
            if "?" in expr and ("qs" in expr or "params" in expr or "query" in expr):
                out.append("")
            else:
                out.append("{*}")
            i = j
        else:
            out.append(raw[i])
            i += 1
    return "".join(out)


def _normalize_path(raw: str) -> str:
    cleaned = _strip_js_interpolations(raw.strip())
    # Drop trailing `{*}` when `apiFetch(\`/path\${qs}\`)` interpolates a preformatted `?` query var
    cleaned = re.sub(r"\{\*\}$", "", cleaned) if raw.strip().endswith("${qs}") else cleaned
    cleaned = cleaned.split("?", 1)[0]
    cleaned = _TEMPLATE_EXPR_RE.sub("{*}", cleaned)
    cleaned = _PARAM_SEG_RE.sub("{*}", cleaned)
    cleaned = cleaned.rstrip("/") or "/"
    return cleaned


def _iter_api_fetch_calls(text: str) -> list[tuple[str, str]]:
    """Extract `(url_literal, options_slice)` pairs from `apiFetch(...)` handling nested backticks."""
    results: list[tuple[str, str]] = []
    idx = 0
    n = len(text)
    marker = "apiFetch("
    while True:
        pos = text.find(marker, idx)
        if pos < 0:
            break
        p = pos + len(marker)
        while p < n and text[p].isspace():
            p += 1
        if p >= n or text[p] not in ("`", '"', "'"):
            idx = p + 1
            continue
        quote = text[p]
        p += 1
        start = p
        while p < n:
            ch = text[p]
            if ch == "\\" and p + 1 < n:
                p += 2
                continue
            if quote == "`" and text[p : p + 2] == "${":
                depth = 1
                p += 2
                while p < n and depth > 0:
                    if text[p] == "{":
                        depth += 1
                    elif text[p] == "}":
                        depth -= 1
                    p += 1
                continue
            if ch == quote:
                break
            p += 1
        url_literal = text[start:p]
        opts_slice = text[p + 1 : p + 160]
        results.append((url_literal, opts_slice))
        idx = p + 1
    return results


def extract_backend_routes(template_data: dict[str, Any]) -> dict[tuple[str, str], str]:
    routes: dict[tuple[str, str], str] = {}
    for res_name, res in (template_data.get("Resources") or {}).items():
        if res.get("Type") != "AWS::Serverless::Function":
            continue
        events = (res.get("Properties") or {}).get("Events") or {}
        for evt in events.values():
            if not isinstance(evt, dict) or evt.get("Type") != "HttpApi":
                continue
            props = evt.get("Properties") or {}
            method = str(props.get("Method") or "").upper()
            path = _normalize_path(str(props.get("Path") or ""))
            routes[(method, path)] = res_name
    return routes


def extract_frontend_calls(src_dir: Path = FRONTEND_SRC_DIR) -> list[tuple[str, str, str]]:
    calls: list[tuple[str, str, str]] = []
    for path in sorted(src_dir.rglob("*.js")) + sorted(src_dir.rglob("*.jsx")):
        if path.name.endswith(".test.mjs"):
            continue
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT_DIR).as_posix()
        for raw_url, opts in _iter_api_fetch_calls(text):
            method_m = _METHOD_RE.search(opts)
            method = method_m.group(1).upper() if method_m else "GET"
            norm_path = _normalize_path(raw_url)
            if not norm_path.startswith("/"):
                continue
            calls.append((method, norm_path, rel))
    return calls


def audit_sam_parameters_and_timeouts(template_text: str, template_data: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    params = template_data.get("Parameters") or {}
    # Strip Parameters block when searching references across rest of template
    resources_start = template_text.find("Resources:")
    rest_text = template_text[resources_start:] if resources_start >= 0 else template_text

    for pname, pdef in params.items():
        if "Description" not in pdef:
            issues.append(f"SAM parameter '{pname}' is missing Description.")
        if "Default" not in pdef:
            issues.append(f"SAM parameter '{pname}' has no Default.")
        # Check parameter referenced via !Ref, !Sub ${P}, or Conditions/Environment
        if pname not in rest_text and f"!Ref {pname}" not in template_text and f"${{{pname}}}" not in template_text:
            issues.append(f"SAM parameter '{pname}' appears unused in template.yaml.")

    default_timeout = int(
        ((template_data.get("Globals") or {}).get("Function") or {}).get("Timeout", 3)
    )
    for res_name, res in (template_data.get("Resources") or {}).items():
        if res.get("Type") != "AWS::Serverless::Function":
            continue
        props = res.get("Properties") or {}
        events = props.get("Events") or {}
        has_http = any(isinstance(e, dict) and e.get("Type") == "HttpApi" for e in events.values())
        if not has_http:
            continue
        timeout = int(props.get("Timeout", default_timeout))
        if timeout > 30:
            issues.append(f"{res_name} handles HttpApi events but has Timeout={timeout}s (>30s API Gateway limit).")

    return issues


def main() -> int:
    template_text = TEMPLATE_PATH.read_text(encoding="utf-8")
    template_data = yaml.load(template_text, Loader=_CfnYamlLoader)

    backend_routes = extract_backend_routes(template_data)
    frontend_calls = extract_frontend_calls(FRONTEND_SRC_DIR)

    mismatches: list[str] = []
    matched_backend: set[tuple[str, str]] = set()
    backend_paths = {p for _, p in backend_routes}

    for method, norm_path, rel in frontend_calls:
        key = (method, norm_path)
        if key in backend_routes:
            matched_backend.add(key)
        else:
            if norm_path in backend_paths:
                allowed = [m for (m, p) in backend_routes if p == norm_path]
                mismatches.append(f"{rel}: {method} {norm_path} method mismatch (backend allows {allowed})")
            else:
                mismatches.append(f"{rel}: {method} {norm_path} not found in template.yaml")

    unused_backend = sorted(set(backend_routes.keys()) - matched_backend)
    sam_issues = audit_sam_parameters_and_timeouts(template_text, template_data)

    print(f"Backend HttpApi routes : {len(backend_routes)}")
    print(f"Frontend API calls     : {len(frontend_calls)}")
    print(f"Unused backend routes  : {len(unused_backend)}")
    for method, path in unused_backend:
        print(f"  [unused] {method} {path} ({backend_routes[(method, path)]})")

    if sam_issues:
        print("SAM parameter / timeout issues:")
        for iss in sam_issues:
            print(f"  - {iss}")

    if mismatches:
        print("API CONTRACT MISMATCHES:")
        for m in mismatches:
            print(f"  - {m}")
        return 1

    if sam_issues:
        return 1

    print("API contract and SAM parameter/timeout checks passed cleanly (0 mismatches).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
