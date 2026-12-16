#!/usr/bin/env python3
"""Validate code-audit finding ledgers and optionally merge them.

Exit codes:
  0  all inputs valid (and merged output printed with --merge)
  1  validation errors found
  2  input or usage error

Reads regular files without following symlinks.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from area_common import normalize_path, safe_load_json  # type: ignore  # noqa: E402

ID_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")
SEVERITIES = {"P0", "P1", "P2", "critical", "high", "medium", "low", "informational", "none"}
SECURITY_SEVERITIES = {"critical", "high", "medium", "low", "informational"}
CONFIDENCES = {"high", "medium", "low"}
STATUSES = {"confirmed", "uncertain", "needs_validation", "refuted"}
BOUNDARY_KEYS = ("principal", "input", "control", "crossed", "resource")


def nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_finding(finding: Any, index: int, errors: list[str]) -> dict[str, Any] | None:
    where = f"findings[{index}]"
    if not isinstance(finding, dict):
        errors.append(f"{where}: must be an object")
        return None
    fid = finding.get("id")
    if isinstance(fid, str) and fid.strip():
        where = f"{where} ({fid})"
    else:
        errors.append(f"{where}: missing or empty id")

    for field in ("id", "title", "category", "file", "impact", "root_cause", "fix"):
        if not nonempty_str(finding.get(field)):
            errors.append(f"{where}: {field} must be a non-empty string")

    if nonempty_str(fid) and not ID_RE.match(fid):
        errors.append(f"{where}: id must match <PREFIX>-<number> (e.g. A-001)")

    severity = finding.get("severity")
    if severity not in SEVERITIES:
        errors.append(f"{where}: severity must be one of {sorted(SEVERITIES)}")

    line = finding.get("line")
    if not isinstance(line, int) or isinstance(line, bool) or line < 1:
        errors.append(f"{where}: line must be a positive integer")

    evidence = finding.get("evidence")
    if not isinstance(evidence, dict):
        errors.append(f"{where}: evidence must be an object")
    else:
        for key in ("observed", "expected"):
            if not nonempty_str(evidence.get(key)):
                errors.append(f"{where}: evidence.{key} must be a non-empty string")
        if evidence.get("confidence") not in CONFIDENCES:
            errors.append(f"{where}: evidence.confidence must be high|medium|low")
        if "repro" in evidence and not isinstance(evidence["repro"], str):
            errors.append(f"{where}: evidence.repro must be a string")

    status = finding.get("status")
    if status not in STATUSES:
        errors.append(f"{where}: status must be one of {sorted(STATUSES)}")

    files = finding.get("files")
    file_path = finding.get("file")
    if not isinstance(files, list) or not files or not all(nonempty_str(f) for f in files):
        errors.append(f"{where}: files must be a non-empty list of strings")
    elif nonempty_str(file_path) and normalize_path(file_path) not in {
        normalize_path(f) for f in files
    }:
        errors.append(f"{where}: files must include the primary file {file_path}")

    security_severity = finding.get("security_severity")
    if status == "needs_validation":
        if not nonempty_str(finding.get("holds_if")):
            errors.append(f"{where}: needs_validation requires holds_if")
        if security_severity is not None:
            errors.append(f"{where}: needs_validation must not carry security_severity")
    if status == "refuted":
        if not nonempty_str(finding.get("reason")):
            errors.append(f"{where}: refuted requires a reason")

    category = finding.get("category")
    is_security = isinstance(category, str) and category.lower() in {
        "security",
        "vulnerability",
        "auth",
        "injection",
    }
    if is_security and status in ("confirmed", "uncertain"):
        if security_severity not in SECURITY_SEVERITIES:
            errors.append(
                f"{where}: security finding requires security_severity "
                f"({sorted(SECURITY_SEVERITIES)})"
            )
        boundary = finding.get("boundary")
        if not isinstance(boundary, dict):
            errors.append(f"{where}: security finding requires a boundary object")
        else:
            for key in BOUNDARY_KEYS:
                if not nonempty_str(boundary.get(key)):
                    errors.append(f"{where}: boundary.{key} must be a non-empty string")
    elif security_severity is not None and security_severity not in SECURITY_SEVERITIES:
        errors.append(f"{where}: invalid security_severity")

    for key in ("cross_area", "prior_id", "symbol"):
        if key in finding and not isinstance(finding[key], str):
            errors.append(f"{where}: {key} must be a string")
    if "corroborated_by" in finding and (
        not isinstance(finding["corroborated_by"], list)
        or not all(isinstance(item, str) for item in finding["corroborated_by"])
    ):
        errors.append(f"{where}: corroborated_by must be a list of strings")
    return finding


def validate_ledger(data: Any, label: str) -> tuple[list[dict[str, Any]], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    findings: list[Any]
    if isinstance(data, list):
        findings = data
    elif isinstance(data, dict):
        findings = data.get("findings")
        if findings is None:
            errors.append(f"{label}: missing 'findings' list")
            findings = []
        elif not isinstance(findings, list):
            errors.append(f"{label}: 'findings' must be a list")
            findings = []
        facts = data.get("facts_for_owners")
        if facts is not None:
            if not isinstance(facts, list):
                errors.append(f"{label}: facts_for_owners must be a list")
            else:
                for idx, fact in enumerate(facts):
                    if not isinstance(fact, dict) or not nonempty_str(
                        fact.get("question")
                    ):
                        errors.append(
                            f"{label}: facts_for_owners[{idx}].question is required"
                        )
    else:
        errors.append(f"{label}: top level must be an object or list")
        findings = []

    valid: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, finding in enumerate(findings):
        before = len(errors)
        checked = validate_finding(finding, index, errors)
        if checked is None:
            continue
        fid = checked.get("id")
        if isinstance(fid, str) and fid:
            if fid in seen:
                errors.append(f"{label}: duplicate id {fid}")
            seen.add(fid)
        if len(errors) == before:
            valid.append(checked)
    if not findings and not errors:
        warnings.append(f"{label}: zero findings")
    return valid, errors + [f"{label}: {w}" for w in warnings]


def check_paths(
    findings: list[dict[str, Any]], repo: str, ref: str
) -> list[str]:
    errors: list[str] = []
    cache: dict[str, bool] = {}
    for finding in findings:
        paths = list(finding.get("files") or [finding.get("file")])
        for path in paths:
            if not isinstance(path, str) or path in cache:
                continue
            proc = subprocess.run(
                ["git", "cat-file", "-e", f"{ref}:{normalize_path(path)}"],
                cwd=repo,
                capture_output=True,
                check=False,
            )
            cache[path] = proc.returncode == 0
            if not cache[path]:
                errors.append(
                    f"{finding.get('id')}: path does not exist at {ref}: {path}"
                )
    return errors


def merge_findings(ledgers: list[Any]) -> dict[str, Any]:
    merged: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for data in ledgers:
        if isinstance(data, list):
            findings = data
        else:
            findings = data.get("findings", [])
            facts.extend(data.get("facts_for_owners", []) or [])
            skipped.extend(data.get("skipped", []) or [])
        for finding in findings:
            item = dict(finding)
            key = (
                normalize_path(str(item.get("file", ""))),
                re.sub(r"\s+", " ", str(item.get("root_cause", "")).strip().lower()),
            )
            existing = by_key.get(key)
            if existing is not None:
                ids = set(existing.get("corroborated_by") or [])
                if item.get("id") and item.get("id") != existing.get("id"):
                    ids.add(item["id"])
                ids.update(item.get("corroborated_by") or [])
                if ids:
                    existing["corroborated_by"] = sorted(ids)
                # Keep the more severe confirmation status and evidence.
                if existing.get("status") != "confirmed" and item.get("status") == "confirmed":
                    existing["status"] = "confirmed"
                continue
            by_key[key] = item
            merged.append(item)
    return {
        "findings": merged,
        "facts_for_owners": facts,
        "skipped": skipped,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", help="ledger JSON path(s), or - for stdin")
    parser.add_argument(
        "--merge",
        action="store_true",
        help="print one merged ledger deduplicated by file + root cause",
    )
    parser.add_argument("--check-paths", action="store_true")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--ref", default="HEAD")
    args = parser.parse_args()

    all_errors: list[str] = []
    all_findings: list[dict[str, Any]] = []
    ledgers: list[Any] = []
    counts: dict[str, int] = {status: 0 for status in sorted(STATUSES)}
    try:
        for path in args.inputs:
            if path == "-":
                data = json.load(sys.stdin)
            else:
                data = safe_load_json(path)
            ledgers.append(data)
            valid, errors = validate_ledger(data, path)
            all_errors.extend(errors)
            all_findings.extend(valid)
            for finding in valid:
                counts[finding["status"]] = counts.get(finding["status"], 0) + 1
        if args.check_paths:
            all_errors.extend(check_paths(all_findings, args.repo, args.ref))
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"validate-findings: {exc}", file=sys.stderr)
        return 2

    errors = [e for e in all_errors if "]: " in e or "found" in e]
    warnings = [e for e in all_errors if ": zero findings" in e]
    errors = [e for e in all_errors if e not in warnings]
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        return 1
    if args.merge:
        print(json.dumps(merge_findings(ledgers), indent=2))
        return 0
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print(
        json.dumps(
            {"ok": True, "findings": len(all_findings), "statuses": counts},
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
