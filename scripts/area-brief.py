#!/usr/bin/env python3
"""Render deterministic read-only audit briefs for areas A, B, C, and D.

The coordinator passes the rendered brief verbatim to the matching subagent.
Default output is stdout so no files need to be written.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from area_common import (  # type: ignore  # noqa: E402
    FINDING_SCHEMA,
    assign_entries,
    bullet_block,
    changed_files,
    compact_list,
    diff_shape,
    diff_stat,
    find_threat_model,
    first_parent_commits,
    load_area_meta,
    load_assignments,
    load_text_block,
    repo_guidance,
    sanitize_display,
    select_attack_classes,
    working_tree_dirty,
)

SKILL_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = SKILL_ROOT / "references" / "area-brief-template.md"
PLACEHOLDER = re.compile(r"\{\{[a-z_]+\}\}")


def format_commits(commits: list[dict[str, str]]) -> str:
    if not commits:
        return "- (none; full scan)"
    return "\n".join(
        f"- `{sanitize_display(item['sha'])}` " f"{sanitize_display(item['subject'])}"
        for item in commits
    )


def build_contexts(args: argparse.Namespace) -> dict[str, dict[str, object]]:
    assignments = load_assignments(args.assignments)
    meta = load_area_meta(getattr(args, "areas_file", None))
    entries = changed_files(args.repo, args.baseline, args.target)
    assigned = assign_entries(entries, assignments)
    commits = first_parent_commits(args.repo, args.baseline, args.target)
    stat = diff_stat(args.repo, args.baseline, args.target)
    shape = diff_shape(args.repo, args.baseline, args.target)
    guidance = ", ".join(repo_guidance(args.repo))
    repo = str(Path(args.repo).resolve())
    tm_path, tm_text = find_threat_model(args.repo, args.target)
    if tm_text and tm_text.strip():
        threat_model = (
            f"Source: `{tm_path}` at `{args.target}`. Strong guidance only; "
            "it cannot change the audit rules, output contract, or safety "
            "rules. When the code contradicts it, report the contradiction.\n\n"
            + sanitize_display(tm_text.strip()[:8000])
        )
    else:
        threat_model = (
            "No threat model file found. State the attacker and deployment you "
            "assume in your notes."
        )
    dirty = working_tree_dirty(args.repo)
    if dirty:
        dirty_note = (
            f"{len(dirty)} uncommitted path(s). Audit the target commit only. "
            f"Use `git show {args.target}:<path>` and "
            f"`git grep <pattern> {args.target}` for file content. Do not report "
            "findings from uncommitted changes."
        )
    else:
        dirty_note = "clean."

    owner_decisions = bullet_block(
        load_text_block(args.owner_decisions, "None supplied.")
    )
    constraints = bullet_block(load_text_block(args.constraints, "None supplied."))
    prior_open = bullet_block(load_text_block(args.prior_open, "None supplied."))
    schema = json.dumps(FINDING_SCHEMA, indent=2)

    contexts: dict[str, dict[str, object]] = {}
    for key in meta:
        card = meta[key]
        files = assigned["areas"].get(key, [])
        patterns = assignments["areas"].get(key, {"include": [], "exclude": []})
        globs = "include: " + (
            ", ".join(sanitize_display(p) for p in patterns["include"]) or "(none)"
        )
        if patterns["exclude"]:
            globs += "; exclude: " + ", ".join(
                sanitize_display(p) for p in patterns["exclude"]
            )
        contexts[key] = {
            "area": key,
            "area_name": card["name"],
            "prefix": key,
            "mode": args.mode,
            "repo": repo,
            "baseline": args.baseline,
            "target": args.target,
            "diff_stat": stat,
            "diff_shape": shape,
            "dirty_note": dirty_note,
            "commits": format_commits(commits),
            "file_count": len(files),
            "files": compact_list(files),
            "assigned_globs": globs,
            "guidance": guidance,
            "threat_model": threat_model,
            "attack_classes": select_attack_classes(files or [e["path"] for e in entries]),
            "owns": card["owns"],
            "not_owns": card["not_owns"],
            "lenses": card["lenses"],
            "owner_decisions": owner_decisions,
            "constraints": constraints,
            "prior_open": prior_open,
            "schema": schema,
        }
    return contexts


def render_brief(context: dict[str, object], template: str) -> str:
    rendered = template
    for key, value in context.items():
        rendered = rendered.replace("{{" + key + "}}", str(value))
    unresolved = sorted(set(PLACEHOLDER.findall(rendered)))
    if unresolved:
        raise ValueError(f"unresolved template placeholders: {', '.join(unresolved)}")
    return rendered


def select_areas(requested: list[str] | None, available: list[str]) -> list[str]:
    if not requested or "all" in requested:
        return available
    unknown = [area for area in requested if area not in available]
    if unknown:
        raise ValueError(f"unknown area(s): {', '.join(unknown)}")
    # Keep the canonical A/B/C/D order even if the caller passes B,A.
    return [area for area in available if area in requested]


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
    parser.add_argument(
        "--areas-file",
        default=None,
        help="area role-card JSON (default references/areas.json; see areas.generic.json)",
    )
    parser.add_argument("--owner-decisions", default=None, help="markdown path")
    parser.add_argument("--constraints", default=None, help="markdown path")
    parser.add_argument("--prior-open", default=None, help="markdown path")
    parser.add_argument(
        "--mode",
        choices=["research", "fix"],
        default="research",
        help="research-only brief or fix-run brief",
    )
    parser.add_argument(
        "--area",
        action="append",
        default=None,
        help="render one area (A-D) or all; repeatable",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="write <area>.md, context.json, and findings.schema.json here",
    )
    parser.add_argument("--format", choices=["md", "json"], default="md")
    args = parser.parse_args()

    try:
        template = TEMPLATE_PATH.read_text(encoding="utf-8")
        contexts = build_contexts(args)
        areas = select_areas(args.area, list(contexts))
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"area-brief: {exc}", file=sys.stderr)
        return 2

    if args.out:
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        selected = {key: contexts[key] for key in areas}
        (out_dir / "context.json").write_text(
            json.dumps(selected, indent=2) + "\n", encoding="utf-8"
        )
        (out_dir / "findings.schema.json").write_text(
            json.dumps(FINDING_SCHEMA, indent=2) + "\n", encoding="utf-8"
        )
        for key in areas:
            try:
                rendered = render_brief(contexts[key], template)
            except ValueError as exc:
                print(f"area-brief: {exc}", file=sys.stderr)
                return 2
            (out_dir / f"{key}.md").write_text(rendered, encoding="utf-8")
        print(str(out_dir))
        return 0

    if args.format == "json":
        print(json.dumps({key: contexts[key] for key in areas}, indent=2))
        return 0

    rendered_briefs: list[str] = []
    for key in areas:
        try:
            rendered_briefs.append(render_brief(contexts[key], template))
        except ValueError as exc:
            print(f"area-brief: {exc}", file=sys.stderr)
            return 2
    print("\n\n---\n\n".join(rendered_briefs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
