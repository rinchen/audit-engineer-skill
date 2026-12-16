#!/usr/bin/env python3
"""Emit deterministic repository facts for the code-audit skill.

The output is JSON on stdout. The script is read-only: it never fetches,
stages, commits, or modifies the working tree.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


def run(args: list[str], cwd: str | None = None, timeout: float = 5.0):
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def git(*args: str, cwd: str | None = None) -> str:
    proc = run(["git", *args], cwd=cwd)
    if proc is None or proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def git_ok(*args: str, cwd: str | None = None) -> bool:
    proc = run(["git", *args], cwd=cwd)
    return proc is not None and proc.returncode == 0


def parse_worktrees(cwd: str) -> list[dict]:
    text = git("worktree", "list", "--porcelain", cwd=cwd)
    worktrees: list[dict] = []
    current: dict | None = None
    for line in text.splitlines():
        if line.startswith("worktree "):
            if current is not None:
                worktrees.append(current)
            current = {
                "path": line[len("worktree ") :],
                "head": "",
                "branch": "",
                "bare": False,
                "detached": False,
            }
        elif current is not None:
            if line.startswith("HEAD "):
                current["head"] = line[len("HEAD ") :]
            elif line.startswith("branch "):
                current["branch"] = line[len("branch ") :].removeprefix("refs/heads/")
            elif line == "bare":
                current["bare"] = True
            elif line == "detached":
                current["detached"] = True
    if current is not None:
        worktrees.append(current)
    return worktrees


def detect_package_manager(root: Path) -> str:
    if (root / "pnpm-lock.yaml").exists():
        return "pnpm"
    if (root / "yarn.lock").exists():
        return "yarn"
    if (root / "bun.lockb").exists() or (root / "bun.lock").exists():
        return "bun"
    return "npm"


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def package_scripts(root: Path) -> list[dict]:
    path = root / "package.json"
    if not path.exists():
        return []
    data = read_json(path)
    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return []
    pm = detect_package_manager(root)
    keywords = (
        "format",
        "fmt",
        "lint",
        "typecheck",
        "type-check",
        "check",
        "test",
        "build",
    )
    out = []
    for name in sorted(scripts):
        if any(keyword in name.lower() for keyword in keywords):
            out.append(
                {
                    "name": name,
                    "command": f"{pm} run {name}",
                    "source": "package.json",
                }
            )
    return out


def make_targets(root: Path) -> list[dict]:
    path = root / "Makefile"
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    keywords = ("format", "fmt", "lint", "check", "typecheck", "test", "build")
    targets = []
    for match in re.finditer(r"^([A-Za-z0-9_.-]+)\s*:", text, re.MULTILINE):
        name = match.group(1)
        if name.startswith(".") or not any(k in name.lower() for k in keywords):
            continue
        targets.append(
            {"name": name, "command": f"make {name}", "source": "Makefile"}
        )
    return targets


def just_targets(root: Path) -> list[dict]:
    path = None
    for candidate in ("justfile", "Justfile", "JUSTFILE"):
        if (root / candidate).exists():
            path = root / candidate
            break
    if path is None:
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    keywords = ("format", "fmt", "lint", "check", "typecheck", "test", "build")
    out = []
    for match in re.finditer(r"^([A-Za-z0-9_.-]+)\s*(?:[^:=]*):", text, re.MULTILINE):
        name = match.group(1)
        if not any(k in name.lower() for k in keywords):
            continue
        out.append({"name": name, "command": f"just {name}", "source": path.name})
    return out


def manifest_candidates(root: Path) -> list[dict]:
    out: list[dict] = []
    if (root / "Cargo.toml").exists():
        out += [
            {"name": "fmt", "command": "cargo fmt --check", "source": "Cargo.toml"},
            {
                "name": "clippy",
                "command": "cargo clippy -- -D warnings",
                "source": "Cargo.toml",
            },
            {"name": "test", "command": "cargo test", "source": "Cargo.toml"},
            {"name": "build", "command": "cargo build", "source": "Cargo.toml"},
        ]
    python_manifest = any(
        (root / name).exists()
        for name in ("pyproject.toml", "setup.cfg", "tox.ini", "requirements.txt")
    )
    if python_manifest:
        out += [
            {"name": "fmt", "command": "ruff format --check .", "source": "python"},
            {"name": "lint", "command": "ruff check .", "source": "python"},
            {"name": "typecheck", "command": "mypy .", "source": "python"},
            {"name": "test", "command": "pytest", "source": "python"},
        ]
    if (root / "go.mod").exists():
        out += [
            {"name": "fmt", "command": "gofmt -l .", "source": "go.mod"},
            {"name": "vet", "command": "go vet ./...", "source": "go.mod"},
            {"name": "test", "command": "go test ./...", "source": "go.mod"},
            {"name": "build", "command": "go build ./...", "source": "go.mod"},
        ]
    return out


def ci_configs(root: Path) -> list[str]:
    candidates: list[Path] = []
    workflows = root / ".github" / "workflows"
    if workflows.is_dir():
        candidates.extend(sorted(workflows.glob("*.yml")))
        candidates.extend(sorted(workflows.glob("*.yaml")))
    for name in (
        ".gitlab-ci.yml",
        "Jenkinsfile",
        ".circleci/config.yml",
        "azure-pipelines.yml",
        "bitbucket-pipelines.yml",
    ):
        path = root / name
        if path.exists():
            candidates.append(path)
    return [str(path.relative_to(root)) for path in candidates]


def main() -> int:
    cwd = os.getcwd()
    inside = git("rev-parse", "--is-inside-work-tree", cwd=cwd) == "true"
    repo_root = git("rev-parse", "--show-toplevel", cwd=cwd) if inside else ""
    head = git("rev-parse", "HEAD", cwd=cwd) if inside else ""
    status_lines = [
        line
        for line in git("status", "--porcelain", cwd=cwd).splitlines()
        if line.strip()
    ] if inside else []

    remotes = [line for line in git("remote", cwd=cwd).splitlines() if line.strip()]
    remote = "origin" if "origin" in remotes else (remotes[0] if remotes else "")

    worktrees = parse_worktrees(cwd) if inside else []
    repo_key = ""
    if worktrees:
        repo_key = os.path.realpath(worktrees[0]["path"])
    elif repo_root:
        repo_key = os.path.realpath(repo_root)

    gh_ready = False
    gh_proc = run(["gh", "auth", "status"], cwd=cwd, timeout=5.0)
    if gh_proc is not None and gh_proc.returncode == 0:
        gh_ready = True

    base_branch = ""
    if gh_ready:
        proc = run(
            [
                "gh",
                "repo",
                "view",
                "--json",
                "defaultBranchRef",
                "-q",
                ".defaultBranchRef.name",
            ],
            cwd=cwd,
            timeout=10.0,
        )
        if proc is not None and proc.returncode == 0:
            base_branch = proc.stdout.strip()

    if not base_branch and remote:
        symbolic = git(
            "symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD", cwd=cwd
        )
        prefix = f"{remote}/"
        if symbolic.startswith(prefix):
            base_branch = symbolic[len(prefix) :]

    if not base_branch:
        for candidate in ("main", "master"):
            if git_ok(
                "show-ref", "--verify", "--quiet", f"refs/heads/{candidate}", cwd=cwd
            ):
                base_branch = candidate
                break

    target_ref = base_branch
    if base_branch and remote and git_ok(
        "rev-parse", "--verify", f"{remote}/{base_branch}", cwd=cwd
    ):
        target_ref = f"{remote}/{base_branch}"
    target_sha = git("rev-parse", target_ref, cwd=cwd) if target_ref else ""

    root_path = Path(repo_root) if repo_root else Path(cwd)
    candidates = []
    if inside:
        candidates.extend(package_scripts(root_path))
        candidates.extend(make_targets(root_path))
        candidates.extend(just_targets(root_path))
        candidates.extend(manifest_candidates(root_path))

    seen = set()
    deduped = []
    for candidate in candidates:
        key = (candidate["name"], candidate["command"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(candidate)

    tracked_symlinks = []
    if inside:
        ls_files = git("ls-files", "-s", cwd=cwd)
        for line in ls_files.splitlines():
            meta, _, path = line.partition("\t")
            parts = meta.split()
            if len(parts) >= 3 and parts[0] == "120000":
                target = git("cat-file", "-p", f":{path}", cwd=cwd)
                tracked_symlinks.append({"path": path, "target": target})

    state_path = Path(
        os.environ.get(
            "OPENCODE_AUDIT_STATE",
            str(Path.home() / ".config" / "opencode" / "audit-history.json"),
        )
    ).expanduser()

    output = {
        "inside_worktree": inside,
        "repo_root": repo_root,
        "repo_key": repo_key,
        "head": head,
        "base_branch": base_branch,
        "target_ref": target_ref,
        "target_sha": target_sha,
        "remote": remote,
        "remotes": remotes,
        "dirty": len(status_lines),
        "dirty_entries": status_lines[:50],
        "worktrees": worktrees,
        "gh_ready": gh_ready,
        "validation_candidates": deduped,
        "ci_configs": ci_configs(root_path) if inside else [],
        "tracked_symlinks": tracked_symlinks,
        "state_path": str(state_path),
        "state_exists": state_path.exists(),
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:  # pragma: no cover - defensive CLI boundary
        print(f"repo-facts: {exc}", file=sys.stderr)
        raise SystemExit(1)
