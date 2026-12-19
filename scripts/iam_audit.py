#!/usr/bin/env python3
"""IAM least-privilege auditor for template.yaml; generates docs/iam-audit.md."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT_DIR = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = ROOT_DIR / "template.yaml"
DEFAULT_OUT_PATH = ROOT_DIR / "docs" / "iam-audit.md"

_WILDCARD_ALLOWED_SIDS: dict[str, tuple[str, ...]] = {
    "AllowTextractAnalyzeExpense": ("textract:AnalyzeExpense",),
    "AllowStepFunctionsCloudWatchLoggingAndXRay": (
        "logs:CreateLogDelivery",
        "logs:GetLogDelivery",
        "logs:UpdateLogDelivery",
        "logs:DeleteLogDelivery",
        "logs:ListLogDeliveries",
        "logs:PutResourcePolicy",
        "logs:DescribeResourcePolicies",
        "logs:DescribeLogGroups",
        "xray:PutTraceSegments",
        "xray:PutTelemetryRecords",
        "xray:GetSamplingRules",
        "xray:GetSamplingTargets",
    ),
}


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


def _as_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return val
    if val is None:
        return []
    return [val]


def _unwrap_statement(stmt: Any) -> dict[str, Any] | None:
    if isinstance(stmt, dict):
        return stmt
    if isinstance(stmt, str) and stmt.startswith("!If:"):
        try:
            seq = json.loads(stmt[4:])
            if len(seq) >= 2 and isinstance(seq[1], dict):
                return seq[1]
        except Exception:
            return None
    return None


def audit_template(template_path: Path = TEMPLATE_PATH) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse template.yaml IAM policies, returning (rows, violations)."""
    data = yaml.load(template_path.read_text(encoding="utf-8"), Loader=_CfnYamlLoader)
    resources = data.get("Resources", {})
    rows: list[dict[str, Any]] = []
    violations: list[str] = []

    for res_name, res_obj in sorted(resources.items()):
        res_type = res_obj.get("Type")
        props = res_obj.get("Properties") or {}

        policy_docs: list[dict[str, Any]] = []
        if res_type == "AWS::Serverless::Function":
            for pol in _as_list(props.get("Policies")):
                if isinstance(pol, dict):
                    policy_docs.append(pol)
        elif res_type == "AWS::IAM::Role":
            for pol in _as_list(props.get("Policies")):
                doc = (pol or {}).get("PolicyDocument")
                if isinstance(doc, dict):
                    policy_docs.append(doc)
        else:
            continue

        for doc in policy_docs:
            for raw_stmt in _as_list(doc.get("Statement")):
                stmt = _unwrap_statement(raw_stmt)
                if not stmt:
                    continue
                sid = str(stmt.get("Sid") or "Unnamed")
                effect = str(stmt.get("Effect") or "Allow")
                actions = [str(a) for a in _as_list(stmt.get("Action"))]
                res_list = _as_list(stmt.get("Resource"))
                res_str = "; ".join(str(r) for r in res_list)

                # Fail if broad service wildcards (e.g. s3:*, dynamodb:*)
                for act in actions:
                    if act.endswith(":*") or act == "*":
                        violations.append(f"{res_name}/{sid}: Wildcard action '{act}' is forbidden in IAM Allow statements.")

                # Validate Resource == "*"
                if any(str(r).strip() == "*" for r in res_list) and effect == "Allow":
                    allowed_acts = _WILDCARD_ALLOWED_SIDS.get(sid)
                    if not allowed_acts or any(a not in allowed_acts for a in actions):
                        violations.append(f"{res_name}/{sid}: Unjustified Resource '*' for actions {actions}.")

                rows.append(
                    {
                        "resource": res_name,
                        "type": res_type,
                        "sid": sid,
                        "effect": effect,
                        "actions": actions,
                        "target": res_str,
                    }
                )

    return rows, violations


def render_markdown(rows: list[dict[str, Any]], violations: list[str]) -> str:
    lines = [
        "# IAM Least-Privilege Audit",
        "",
        "Generated automatically by `scripts/iam_audit.py` from `template.yaml`.",
        "",
        f"- **Total policy statements audited:** {len(rows)}",
        f"- **Policy violations:** {len(violations)}",
        "- **Approved `Resource: \"*\"` exceptions (AWS service limitations):**",
        "  1. `ExtractTextractFunction` (`AllowTextractAnalyzeExpense`): `textract:AnalyzeExpense` does not support resource-level ARN scoping.",
        "  2. `ProcessReceiptStateMachineRole` (`AllowStepFunctionsCloudWatchLoggingAndXRay`): CloudWatch Logs Delivery and X-Ray telemetry require `\"*\"`.",
        "",
        "| Resource | Sid | Actions | Scoped Target(s) |",
        "|---|---|---|---|",
    ]
    for row in rows:
        acts = ", ".join(f"`{a}`" for a in row["actions"])
        target = row["target"].replace("|", "\\|")
        lines.append(f"| `{row['resource']}` | `{row['sid']}` | {acts} | `{target}` |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit SAM template IAM statements.")
    parser.add_argument("--write", action="store_true", help="Write docs/iam-audit.md.")
    args = parser.parse_args()

    rows, violations = audit_template(TEMPLATE_PATH)
    if args.write:
        DEFAULT_OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        DEFAULT_OUT_PATH.write_text(render_markdown(rows, violations), encoding="utf-8")
        print(f"Wrote {DEFAULT_OUT_PATH.relative_to(ROOT_DIR)} ({len(rows)} statements).")

    if violations:
        print("IAM AUDIT FAILED:")
        for v in violations:
            print(f"  - {v}")
        return 1
    print(f"IAM audit passed ({len(rows)} statements verified, 0 violations).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
