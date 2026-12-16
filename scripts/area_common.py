#!/usr/bin/env python3
"""Shared, read-only helpers for the code-audit four-area fan-out.

The helpers only inspect git and the working tree. They never write to the
repository.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

SKILL_ROOT = Path(__file__).resolve().parent.parent
AREAS_PATH = SKILL_ROOT / "references" / "areas.json"
ATTACK_CLASSES_PATH = SKILL_ROOT / "references" / "attack-classes.md"

THREAT_MODEL_CANDIDATES = (
    "THREAT-MODEL.md",
    ".security-audit/threat-model.md",
    "docs/THREAT-MODEL.md",
    "docs/security/threat-model.md",
)

FINDING_SCHEMA: dict[str, Any] = {
    "area": "A",
    "findings": [
        {
            "id": "A-001",
            "title": "Short imperative title",
            "severity": "P1",
            "security_severity": "high (optional; required for security findings: contact with impact is critical/high/medium/low/informational)",
            "category": "correctness",
            "file": "path/to/file.ts",
            "line": 42,
            "symbol": "optional symbol",
            "evidence": {
                "repro": "command or test",
                "observed": "what happens",
                "expected": "what should happen",
                "confidence": "high",
            },
            "boundary": {
                "principal": "lower-trust actor",
                "input": "accepted input or action",
                "control": "intended control that is missing or bypassed",
                "crossed": "trust boundary crossed",
                "resource": "affected principal or resource",
            },
            "impact": "who breaks and under what conditions",
            "root_cause": "structural reason",
            "fix": "minimal root-cause fix",
            "files": ["path/to/file.ts"],
            "status": "confirmed",
            "holds_if": "only for needs_validation: the exact outside fact that decides it",
            "cross_area": "B (optional)",
            "prior_id": "A-004 (optional)",
            "corroborated_by": ["C-003 (optional)"],
        }
    ],
    "skipped": [{"path": "path/to/generated.ts", "reason": "generated"}],
    "facts_for_owners": [
        {
            "question": "question only deployment/config can answer",
            "place": "file or setting that holds the answer",
        }
    ],
    "notes": "clean areas, uncertainties, or scope gaps",
}


def safe_read_text(path: str | Path, max_bytes: int = 2_000_000) -> str:
    """Read a regular file without following symlinks or reading special files."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        if getattr(exc, "errno", None) in (40, 62):  # ELOOP / too many links
            raise ValueError(f"refusing to follow a symlink: {path}") from exc
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"refusing to read a non-regular file: {path}")
        if info.st_size > max_bytes:
            raise ValueError(f"file exceeds {max_bytes} bytes: {path}")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"file exceeds {max_bytes} bytes: {path}")
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", errors="replace")
    finally:
        os.close(fd)


def safe_load_json(path: str | Path) -> Any:
    return json.loads(safe_read_text(path))


def run_git(repo: str | Path, *args: str) -> str:
    """Run a read-only git command and return stdout."""
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or "unknown error"
        raise RuntimeError(f"git {' '.join(args)} failed: {detail}")
    return proc.stdout


def normalize_path(value: str) -> str:
    """Normalize a repo-relative path to POSIX form."""
    value = value.replace("\\", "/").strip()
    while value.startswith("./"):
        value = value[2:]
    return value.lstrip("/")


def sanitize_display(value: str) -> str:
    """Escape control characters before embedding repo text in a brief."""
    return re.sub(
        r"[\x00-\x1f\x7f]", lambda match: f"\\x{ord(match.group(0)):02x}", value
    )


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a repo-relative glob into an anchored regular expression.

    Supports `**` (any characters including `/`), `*` (any characters except
    `/`), `?` (one character except `/`), and character classes.
    `**/` matches zero or more directories.
    """
    pattern = normalize_path(pattern)
    out: list[str] = []
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "*":
            if index + 1 < length and pattern[index + 1] == "*":
                if index + 2 < length and pattern[index + 2] == "/":
                    out.append("(?:[^/]+/)*")
                    index += 3
                else:
                    out.append(".*")
                    index += 2
            else:
                out.append("[^/]*")
                index += 1
        elif char == "?":
            out.append("[^/]")
            index += 1
        elif char == "[":
            close = pattern.find("]", index + 1)
            if close == -1:
                out.append(r"\[")
                index += 1
                continue
            content = pattern[index + 1 : close]
            negate = content.startswith(("!", "^"))
            if negate:
                content = content[1:]
            if not content:
                out.append(r"\[\]")
                index = close + 1
                continue
            escaped = "".join(re.escape(part) for part in content)
            out.append("[" + ("^" if negate else "") + escaped + "]")
            index = close + 1
        else:
            out.append(re.escape(char))
            index += 1
    return re.compile("^" + "".join(out) + "$")


def matches(path: str, pattern: str) -> bool:
    return bool(glob_to_regex(pattern).match(normalize_path(path)))


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    return any(matches(path, pattern) for pattern in patterns)


def changed_files(repo: str | Path, baseline: str, target: str) -> list[dict[str, str]]:
    """Return changed paths with status, resolving renames to both paths."""
    raw = run_git(repo, "diff", "-M", "--name-status", "-z", baseline, target)
    parts = raw.split("\0")
    entries: list[dict[str, str]] = []
    index = 0
    while index < len(parts):
        status = parts[index]
        if not status:
            index += 1
            continue
        code = status[0]
        if code in ("R", "C"):
            if index + 2 >= len(parts):
                break
            entries.append(
                {
                    "status": code,
                    "path": normalize_path(parts[index + 2]),
                    "old_path": normalize_path(parts[index + 1]),
                }
            )
            index += 3
        else:
            if index + 1 >= len(parts):
                break
            entries.append({"status": code, "path": normalize_path(parts[index + 1])})
            index += 2
    return entries


def classify_path(
    path: str,
    areas: dict[str, dict[str, list[str]]],
    shared: dict[str, list[str]],
) -> tuple[list[str], bool]:
    hits: list[str] = []
    for key, spec in areas.items():
        if matches_any(path, spec["include"]) and not matches_any(
            path, spec["exclude"]
        ):
            hits.append(key)
    shared_hit = matches_any(path, shared["include"]) and not matches_any(
        path, shared["exclude"]
    )
    return sorted(hits), shared_hit


def assign_entries(
    entries: list[dict[str, str]],
    assignments: dict[str, Any],
) -> dict[str, Any]:
    """Assign every changed path to exactly one area or to shared.

    Overlaps and unassigned paths are reported, not guessed.
    """
    area_patterns: dict[str, dict[str, list[str]]] = {
        key: normalize_pattern_spec(value, f"area {key}")
        for key, value in assignments.get("areas", {}).items()
    }
    areas: dict[str, list[str]] = {key: [] for key in area_patterns}
    shared_patterns = normalize_pattern_spec(assignments.get("shared", []), "shared")
    shared_files: list[str] = []
    unassigned: list[str] = []
    overlaps: list[dict[str, Any]] = []
    renamed: list[dict[str, Any]] = []
    deleted: list[str] = []
    warnings: list[str] = []

    for entry in entries:
        path = entry["path"]
        hits, shared_hit = classify_path(path, area_patterns, shared_patterns)
        if entry["status"] == "D":
            deleted.append(path)
        if entry["status"] in ("R", "C") and entry.get("old_path"):
            old_hits, old_shared = classify_path(
                entry["old_path"], area_patterns, shared_patterns
            )
            renamed.append(
                {
                    "from": entry["old_path"],
                    "to": path,
                    "old_areas": old_hits,
                    "new_areas": hits,
                }
            )
            if (old_hits, old_shared) != (hits, shared_hit):
                warnings.append(
                    f"rename crosses assignment: {entry['old_path']} -> {path}"
                )

        if len(hits) > 1 or (hits and shared_hit):
            overlaps.append({"file": path, "areas": hits, "shared": shared_hit})
        elif hits:
            areas[hits[0]].append(path)
        elif shared_hit:
            shared_files.append(path)
        else:
            unassigned.append(path)

    result: dict[str, Any] = {
        "areas": {key: sorted(set(files)) for key, files in areas.items()},
        "shared": sorted(set(shared_files)),
        "unassigned": sorted(set(unassigned)),
        "overlaps": sorted(overlaps, key=lambda item: item["file"]),
        "renamed": sorted(renamed, key=lambda item: item["to"]),
        "deleted": sorted(set(deleted)),
        "warnings": sorted(set(warnings)),
    }
    result["clean"] = not result["unassigned"] and not result["overlaps"]
    return result


def first_parent_commits(
    repo: str | Path, baseline: str, target: str
) -> list[dict[str, str]]:
    raw = run_git(
        repo,
        "log",
        "--first-parent",
        "--format=%H%x09%s",
        f"{baseline}..{target}",
    )
    commits: list[dict[str, str]] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        sha, _, subject = line.partition("\t")
        commits.append({"sha": sha.strip(), "subject": subject.strip()})
    return commits


def diff_stat(repo: str | Path, baseline: str, target: str) -> str:
    value = run_git(repo, "diff", "--shortstat", baseline, target).strip()
    return value or "no changes"


def numstat(repo: str | Path, baseline: str, target: str) -> list[dict[str, Any]]:
    raw = run_git(repo, "diff", "--numstat", baseline, target)
    entries: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        added, deleted, path = parts
        total: int | None = None
        if added.isdigit() and deleted.isdigit():
            total = int(added) + int(deleted)
        entries.append(
            {
                "path": normalize_path(path),
                "added": added,
                "deleted": deleted,
                "total": total,
            }
        )
    return entries


def diff_shape(repo: str | Path, baseline: str, target: str) -> str:
    entries = numstat(repo, baseline, target)
    if not entries:
        return "No changed files."
    small = sum(
        1 for entry in entries if entry["total"] is not None and entry["total"] <= 10
    )
    ratio = small / len(entries)
    if len(entries) >= 30 and ratio >= 0.8:
        return (
            f"{len(entries)} changed files; {small} changed 10 lines or fewer. "
            "This looks like a bulk mechanical rewrite. Audit semantic drift "
            "(swallowed errors, changed returns, lost awaits, log injection, "
            "PII/secrets, error identity), not style."
        )
    if len(entries) >= 30:
        return (
            f"{len(entries)} changed files; mixed shape. Audit the aggregate diff "
            "and each first-parent commit; check any mechanical clusters for "
            "semantic drift rather than style."
        )
    return (
        f"{len(entries)} changed files; no bulk mechanical rewrite detected. "
        "Audit the aggregate diff and each first-parent commit."
    )


def working_tree_dirty(repo: str | Path) -> list[str]:
    """Return uncommitted status entries; the audit itself stays read-only."""
    raw = run_git(repo, "status", "--porcelain")
    return [line for line in raw.splitlines() if line.strip()]


def repo_guidance(repo: str | Path) -> list[str]:
    root = Path(repo)
    candidates = [
        "AGENTS.md",
        "CONTRIBUTING.md",
        "README.md",
        ".cursor/rules",
        "docs/development",
        "docs/development/index.md",
        ".github/copilot-instructions.md",
        "CLAUDE.md",
    ]
    found = [candidate for candidate in candidates if (root / candidate).exists()]
    return found or ["No repo guidance files found."]


def load_json(path: str | Path) -> Any:
    if str(path) == "-":
        return json.load(sys.stdin)
    return safe_load_json(path)


def normalize_pattern_spec(value: Any, label: str) -> dict[str, list[str]]:
    """Normalize a list shorthand or an include/exclude object."""
    if isinstance(value, list):
        include = value
        exclude: list[str] = []
    elif isinstance(value, dict):
        include = value.get("include", [])
        exclude = value.get("exclude", [])
    else:
        raise ValueError(f"{label} must be a list or an include/exclude object")
    for name, patterns in (("include", include), ("exclude", exclude)):
        if not isinstance(patterns, list) or not all(
            isinstance(pattern, str) for pattern in patterns
        ):
            raise ValueError(f"{label}.{name} must be a list of glob strings")
    return {
        "include": [normalize_path(pattern) for pattern in include],
        "exclude": [normalize_path(pattern) for pattern in exclude],
    }


def load_assignments(path: str | Path) -> dict[str, Any]:
    data = load_json(path)
    if not isinstance(data, dict):
        raise ValueError("assignment file must be a JSON object")
    areas = data.get("areas")
    if not isinstance(areas, dict):
        raise ValueError("assignment file must contain an 'areas' object")
    normalized: dict[str, dict[str, list[str]]] = {}
    for key, patterns in areas.items():
        if not isinstance(key, str) or not key:
            raise ValueError("area keys must be non-empty strings")
        normalized[key] = normalize_pattern_spec(patterns, f"area {key}")
    shared = normalize_pattern_spec(data.get("shared", []), "shared")
    return {"areas": normalized, "shared": shared}


def load_text_block(path: str | None, default: str) -> str:
    if not path:
        return default
    if path == "-":
        text = sys.stdin.read()
    else:
        text = safe_read_text(path)
    text = text.strip()
    return text or default


def load_area_meta(path: str | Path | None = None) -> dict[str, dict[str, str]]:
    source = Path(path) if path else AREAS_PATH
    data = safe_load_json(source)
    if not isinstance(data, dict):
        raise ValueError(f"{source} must contain a JSON object")
    required = {"name", "owns", "not_owns", "lenses"}
    for key, card in data.items():
        if not isinstance(card, dict) or not required.issubset(card):
            raise ValueError(f"area card {key} is missing one of {sorted(required)}")
    return data


def tracked_symlinks(repo: str | Path) -> list[dict[str, str]]:
    """Return git-tracked symlinks and their targets (mode 120000)."""
    raw = run_git(repo, "ls-files", "-s", "-z")
    links: list[dict[str, str]] = []
    for entry in raw.split("\0"):
        if not entry:
            continue
        meta, _, path = entry.partition("\t")
        parts = meta.split()
        if len(parts) >= 3 and parts[0] == "120000":
            target = ""
            try:
                target = run_git(repo, "cat-file", "-p", f":{path}").strip()
            except RuntimeError:
                target = "(unreadable)"
            links.append({"path": path, "target": target})
    return links


def read_file_at_ref(repo: str | Path, ref: str, path: str, max_bytes: int = 200_000) -> str | None:
    """Read a repo-relative file at a git ref without touching the worktree."""
    proc = subprocess.run(
        ["git", "cat-file", "-p", f"{ref}:{path}"],
        cwd=str(repo),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    data = proc.stdout
    if len(data) > max_bytes:
        data = data[:max_bytes]
    return data.decode("utf-8", errors="replace")


def find_threat_model(repo: str | Path, ref: str) -> tuple[str | None, str | None]:
    """Return (path, text) for the repository's threat model at a ref, if any."""
    for candidate in THREAT_MODEL_CANDIDATES:
        text = read_file_at_ref(repo, ref, candidate)
        if text is not None:
            return candidate, text
    return None, None


def load_attack_classes(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Parse references/attack-classes.md into sections with signal globs.

    Format:
        ## Title
        Signals: glob, glob   (or `*` for always-include)
        body...
    """
    source = Path(path) if path else ATTACK_CLASSES_PATH
    text = safe_read_text(source)
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    body: list[str] = []
    for line in text.splitlines():
        if line.startswith("## "):
            if current is not None:
                current["text"] = "\n".join(body).strip()
                sections.append(current)
            current = {"title": line[3:].strip(), "signals": []}
            body = []
        elif current is not None:
            match = re.match(r"^Signals:\s*(.*)$", line.strip())
            if match and not current["signals"]:
                current["signals"] = [
                    part.strip() for part in match.group(1).split(",") if part.strip()
                ]
            else:
                body.append(line)
    if current is not None:
        current["text"] = "\n".join(body).strip()
        sections.append(current)
    return sections


def select_attack_classes(
    paths: Iterable[str], path: str | Path | None = None, max_chars: int = 6000
) -> str:
    """Select attack-class sections matching the given repo paths."""
    normalized = [normalize_path(p) for p in paths]
    selected: list[str] = []
    total = 0
    for section in load_attack_classes(path):
        signals = section["signals"]
        if not signals:
            continue
        hit = "*" in signals or any(
            matches_any(p, signals) for p in normalized
        )
        if not hit:
            continue
        block = f"### {section['title']}\n{section['text']}\n"
        if total + len(block) > max_chars:
            remaining = max_chars - total
            if remaining > 200:
                selected.append(block[:remaining].rstrip() + "\n... (truncated)\n")
            break
        selected.append(block)
        total += len(block)
    return "\n".join(selected).strip() or "(no matching attack classes)"


def compact_list(items: list[str], limit: int = 60) -> str:
    if not items:
        return "- (none)"
    shown = items[:limit]
    lines = [f"- {sanitize_display(item)}" for item in shown]
    if len(items) > limit:
        lines.append(f"- ... and {len(items) - limit} more; enumerate with git diff")
    return "\n".join(lines)


def bullet_block(text: str) -> str:
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "- None supplied."
    return "\n".join(
        line if line.lstrip().startswith(("-", "*", "1.")) else f"- {line}"
        for line in lines
    )
