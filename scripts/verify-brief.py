#!/usr/bin/env python3
"""Render independent verifier briefs from a merged findings ledger.

Splits findings into batches (default 10 per verifier) and renders the
verification prompt per batch. Read-only; prints markdown to stdout or writes
verify-<n>.md files with --out.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from area_common import safe_load_json, safe_read_text  # type: ignore  # noqa: E402

SKILL_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = SKILL_ROOT / "references" / "verify-brief-template.md"


def load_findings(path: str) -> list[dict]:
    data = json.load(sys.stdin) if path == "-" else safe_load_json(path)
    if isinstance(data, list):
        findings = data
    elif isinstance(data, dict):
        findings = data.get("findings", [])
    else:
        raise ValueError("findings input must be a list or an object with 'findings'")
    if not isinstance(findings, list):
        raise ValueError("'findings' must be a list")
    return [finding for finding in findings if isinstance(finding, dict)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("findings", help="merged findings JSON path, or - for stdin")
    parser.add_argument("--repo", default=".", help="repository root or label")
    parser.add_argument("--target", required=True, help="target commit sha")
    parser.add_argument("--max-per-agent", type=int, default=10)
    parser.add_argument("--out", default=None, help="write verify-<n>.md here")
    parser.add_argument("--format", choices=["md", "json"], default="md")
    args = parser.parse_args()

    if args.max_per_agent < 1:
        print("verify-brief: --max-per-agent must be >= 1", file=sys.stderr)
        return 2
    try:
        findings = load_findings(args.findings)
        template = safe_read_text(TEMPLATE_PATH)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"verify-brief: {exc}", file=sys.stderr)
        return 2

    batches = [
        findings[i : i + args.max_per_agent]
        for i in range(0, len(findings), args.max_per_agent)
    ] or [[]]

    rendered: list[dict[str, object]] = []
    for index, batch in enumerate(batches, start=1):
        payload = json.dumps({"findings": batch}, indent=2)
        text = (
            template.replace("{{repo}}", str(Path(args.repo).resolve()))
            .replace("{{target}}", args.target)
            .replace("{{batch}}", str(index))
            .replace("{{batch_count}}", str(len(batches)))
            .replace("{{count}}", str(len(batch)))
            .replace("{{findings}}", payload)
        )
        rendered.append({"batch": index, "count": len(batch), "markdown": text})

    if args.format == "json":
        print(json.dumps(rendered, indent=2))
        return 0
    if args.out:
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        for item in rendered:
            (out_dir / f"verify-{item['batch']}.md").write_text(
                str(item["markdown"]), encoding="utf-8"
            )
        print(str(out_dir))
        return 0
    print("\n\n---\n\n".join(str(item["markdown"]) for item in rendered))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
