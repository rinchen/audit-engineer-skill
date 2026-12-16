#!/usr/bin/env python3
"""Partition a repository into review units of about N files (repo-agnostic).

Read-only. Walks git-tracked files (or changed files with --baseline/--target),
applies the audit ignore set, and emits deterministic JSON units. Exits 11 when
git tracks symlinks unless --accept-symlinks or --skip-symlinks is passed.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from area_common import (  # type: ignore  # noqa: E402
    changed_files,
    normalize_path,
    run_git,
    sanitize_display,
    tracked_symlinks,
)

IGNORE_DIRS = {
    "node_modules",
    "vendor",
    "dist",
    "build",
    "target",
    "coverage",
    ".venv",
    "venv",
    "__pycache__",
    ".git",
    ".next",
    ".turbo",
    ".cache",
}
IGNORE_NAMES = {
    "pnpm-lock.yaml",
    "yarn.lock",
    "package-lock.json",
    "Cargo.lock",
    "poetry.lock",
    "composer.lock",
    "go.sum",
}
BINARY_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz",
    ".tgz", ".tar", ".jar", ".wasm", ".so", ".dylib", ".dll", ".exe", ".bin",
    ".woff", ".woff2", ".ttf", ".otf", ".mp3", ".mp4", ".mov", ".class", ".pyc",
)
SECRET_PATTERNS = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_ed25519")


def ignored(path: str, size: int, max_bytes: int) -> str | None:
    parts = path.split("/")
    for part in parts[:-1]:
        if part in IGNORE_DIRS:
            return "vendored/generated directory"
    name = parts[-1]
    if name in IGNORE_NAMES:
        return "lockfile (use dependency check)"
    if name.endswith(".min.js") or name.endswith(".min.css") or name.endswith(".map"):
        return "minified/generated"
    if any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_PATTERNS):
        return "secret file"
    if path.lower().endswith(BINARY_SUFFIXES):
        return "binary"
    if path.startswith(("fixtures/", "testdata/", "__snapshots__/")) or path.endswith(
        (".snap", ".snapshot")
    ):
        return "fixture/snapshot"
    if size > max_bytes:
        return f"over {max_bytes} bytes"
    return None


def blob_sizes(repo: str, ref: str, paths: list[str]) -> dict[str, int]:
    sizes: dict[str, int] = {}
    if not paths:
        return sizes
    proc = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)", "--batch"],
        cwd=repo,
        input="".join(f"{ref}:{path}\n" for path in paths),
        capture_output=True,
        text=True,
        check=False,
    )
    lines = proc.stdout.splitlines()
    for path, line in zip(paths, lines):
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "blob" and parts[2].isdigit():
            sizes[path] = int(parts[2])
    return sizes


def list_files(repo: str, ref: str, baseline: str | None) -> list[str]:
    if baseline:
        entries = changed_files(repo, baseline, ref)
        return sorted({entry["path"] for entry in entries})
    raw = run_git(repo, "ls-tree", "-r", "--name-only", "-z", ref)
    return sorted(entry for entry in raw.split("\0") if entry)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--baseline", default=None, help="baseline commit (diff mode)")
    parser.add_argument("--target", default="HEAD")
    parser.add_argument("--unit-size", type=int, default=12)
    parser.add_argument("--max-files", type=int, default=300)
    parser.add_argument("--max-bytes", type=int, default=100_000)
    parser.add_argument("--accept-symlinks", action="store_true")
    parser.add_argument("--skip-symlinks", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    if args.unit_size < 1:
        print("plan-units: --unit-size must be >= 1", file=sys.stderr)
        return 2
    try:
        if args.baseline:
            # Verify both refs exist.
            run_git(args.repo, "rev-parse", "--verify", f"{args.baseline}^{{commit}}")
        run_git(args.repo, "rev-parse", "--verify", f"{args.target}^{{commit}}")
        links = tracked_symlinks(args.repo)
    except (RuntimeError, OSError) as exc:
        print(f"plan-units: {exc}", file=sys.stderr)
        return 2

    if links and not (args.accept_symlinks or args.skip_symlinks):
        print(
            json.dumps(
                {
                    "error": "tracked symlinks found; choose --accept-symlinks or --skip-symlinks",
                    "symlinks": [
                        {"path": sanitize_display(l["path"]), "target": sanitize_display(l["target"])}
                        for l in links
                    ],
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 11
    link_paths = {normalize_path(link["path"]) for link in links}

    try:
        paths = list_files(args.repo, args.target, args.baseline)
    except (RuntimeError, OSError) as exc:
        print(f"plan-units: {exc}", file=sys.stderr)
        return 2
    sizes = blob_sizes(args.repo, args.target, paths)
    kept: list[str] = []
    skipped: list[dict[str, str]] = []
    for path in paths:
        path = normalize_path(path)
        if path in link_paths:
            if args.skip_symlinks:
                skipped.append({"path": sanitize_display(path), "reason": "symlink"})
                continue
        reason = ignored(path, sizes.get(path, 0), args.max_bytes)
        if reason:
            skipped.append({"path": sanitize_display(path), "reason": reason})
            continue
        kept.append(path)
    if len(kept) > args.max_files:
        for path in kept[args.max_files :]:
            skipped.append({"path": sanitize_display(path), "reason": "over --max-files cap"})
        kept = kept[: args.max_files]

    units = [
        {
            "id": f"U-{index // args.unit_size + 1:03d}",
            "files": kept[index : index + args.unit_size],
        }
        for index in range(0, len(kept), args.unit_size)
    ]
    output = {
        "baseline": args.baseline,
        "target": args.target,
        "unit_size": args.unit_size,
        "total_files": len(kept),
        "skipped": skipped,
        "units": units,
    }
    payload = json.dumps(output, indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(payload, encoding="utf-8")
        print(str(args.out))
    else:
        print(payload, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
