#!/usr/bin/env python3
"""Prove that every changed path belongs to exactly one audit area.

Read-only. Exits 1 under --strict when a path is unassigned or claimed by more
than one area (or by an area and `shared`).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from area_common import (  # type: ignore  # noqa: E402
    assign_entries,
    changed_files,
    load_assignments,
)


def build_report(repo: str, baseline: str, target: str, assignments: dict) -> dict:
    entries = changed_files(repo, baseline, target)
    result = assign_entries(entries, assignments)
    areas = result["areas"]
    report = {
        "baseline": baseline,
        "target": target,
        "changed": len(entries),
        "areas_touched": sum(1 for files in areas.values() if files),
        "areas": {
            key: {"count": len(files), "files": files} for key, files in areas.items()
        },
        "shared": result["shared"],
        "unassigned": result["unassigned"],
        "overlaps": result["overlaps"],
        "renamed": result["renamed"],
        "deleted": result["deleted"],
        "warnings": result["warnings"],
        "clean": result["clean"],
    }
    return report


def print_text(report: dict) -> None:
    print(f"baseline: {report['baseline']}")
    print(f"target: {report['target']}")
    print(f"changed: {report['changed']}")
    print(f"areas_touched: {report['areas_touched']}")
    for key, area in report["areas"].items():
        print(f"area {key}: {area['count']} files")
    print(f"shared: {len(report['shared'])}")
    print(f"unassigned: {len(report['unassigned'])}")
    for path in report["unassigned"]:
        print(f"  unassigned: {path}")
    print(f"overlaps: {len(report['overlaps'])}")
    for overlap in report["overlaps"]:
        print(f"  overlap: {overlap['file']} -> {', '.join(overlap['areas'])}")
    print(f"warnings: {len(report['warnings'])}")
    for warning in report["warnings"]:
        print(f"  warning: {warning}")
    print(f"clean: {'yes' if report['clean'] else 'no'}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="repository root")
    parser.add_argument("--baseline", required=True, help="baseline commit")
    parser.add_argument("--target", required=True, help="target commit")
    parser.add_argument(
        "--assignments",
        required=True,
        help="assignment JSON path, or - for stdin",
    )
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--format", choices=["json", "text"], default="json")
    args = parser.parse_args()

    try:
        assignments = load_assignments(args.assignments)
        report = build_report(args.repo, args.baseline, args.target, assignments)
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"area-scope: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print_text(report)
    if args.strict and not report["clean"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
