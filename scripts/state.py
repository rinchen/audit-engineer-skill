#!/usr/bin/env python3
"""Locked, atomic, append-only audit history for the code-audit skill.

State lives in ~/.config/opencode/audit-history.json by default. Override
with OPENCODE_AUDIT_STATE. Every mutation takes an exclusive flock and
replaces the file atomically, so concurrent audit sessions cannot clobber
each other.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))

from area_common import safe_load_json  # type: ignore  # noqa: E402

SCHEMA_VERSION = 1

STATE_PATH = Path(
    os.environ.get(
        "OPENCODE_AUDIT_STATE",
        str(Path.home() / ".config" / "opencode" / "audit-history.json"),
    )
).expanduser()
LOCK_PATH = Path(str(STATE_PATH) + ".lock")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compact_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)


def empty_state() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "repos": {}}


def empty_repo() -> dict[str, Any]:
    return {
        "repo_root": "",
        "remote": "origin",
        "base_branch": "",
        "runs": [],
        "suppressions": [],
        "last_commit": "",
        "last_run_id": "",
        "baseline_ref": "",
        "baseline_files": {},
        "findings": [],
    }


@contextmanager
def locked() -> Iterator[None]:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_PATH, "a+", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def convert_legacy(key: str, value: dict[str, Any]) -> dict[str, Any]:
    last_commit = str(value.get("last_commit") or "")
    timestamp = str(value.get("timestamp") or now_iso())
    mode = str(value.get("mode") or "incremental")
    prs_created = value.get("prs_created") or []
    if isinstance(prs_created, str):
        prs_created = [prs_created]
    if not isinstance(prs_created, list):
        prs_created = []
    digest = hashlib.sha1(f"{key}:{timestamp}".encode("utf-8")).hexdigest()[:12]
    run_id = f"legacy-{digest}"
    repo = empty_repo()
    repo["repo_root"] = key
    repo["last_commit"] = last_commit
    repo["last_run_id"] = run_id
    repo["runs"] = [
        {
            "id": run_id,
            "mode": mode,
            "audited_ref": last_commit,
            "target_ref": last_commit,
            "base_branch": "",
            "started_at": timestamp,
            "finished_at": timestamp,
            "status": "completed",
            "findings": {"total": 0, "fixed": 0, "deferred": 0, "reported": 0},
            "prs": [
                {"url": str(url), "status": "open"}
                for url in prs_created
                if isinstance(url, str) and url
            ],
            "deferred_findings": [],
        }
    ]
    return repo


def migrate(data: Any) -> tuple[dict[str, Any], bool]:
    if not isinstance(data, dict):
        return empty_state(), True

    changed = False
    if "repos" in data and isinstance(data["repos"], dict):
        state = {
            "schema_version": int(data.get("schema_version") or SCHEMA_VERSION),
            "repos": {},
        }
        if state["schema_version"] != SCHEMA_VERSION:
            changed = True
            state["schema_version"] = SCHEMA_VERSION
        for key, value in data["repos"].items():
            if not isinstance(value, dict):
                changed = True
                continue
            if "runs" not in value:
                state["repos"][key] = convert_legacy(key, value)
                changed = True
                continue
            repo = empty_repo()
            repo.update(value)
            repo.setdefault("runs", [])
            repo.setdefault("suppressions", [])
            repo.setdefault("last_commit", "")
            repo.setdefault("last_run_id", "")
            state["repos"][key] = repo
        return state, changed

    # Legacy shape: { "<repo_root>": { "last_commit": ..., ... }, ... }
    state = empty_state()
    for key, value in data.items():
        if key in ("schema_version", "repos"):
            continue
        if not isinstance(value, dict):
            changed = True
            continue
        state["repos"][key] = convert_legacy(key, value)
        changed = True
    return state, changed


def load_state() -> tuple[dict[str, Any], bool]:
    if not STATE_PATH.exists():
        return empty_state(), True
    try:
        raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        corrupt = STATE_PATH.with_name(f"{STATE_PATH.name}.corrupt-{compact_timestamp()}")
        try:
            STATE_PATH.replace(corrupt)
        except OSError:
            pass
        print(
            f"state.py: corrupt state file ({exc}); moved to {corrupt}",
            file=sys.stderr,
        )
        return empty_state(), True
    return migrate(raw)


def write_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE_PATH.with_name(f".{STATE_PATH.name}.tmp-{os.getpid()}")
    payload = json.dumps(state, indent=2) + "\n"
    with open(temp, "w", encoding="utf-8") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.chmod(temp, 0o600)
    except OSError:
        pass
    if STATE_PATH.exists():
        backup = STATE_PATH.with_name(f"{STATE_PATH.name}.bak")
        try:
            shutil.copy2(STATE_PATH, backup)
        except OSError:
            pass
    os.replace(temp, STATE_PATH)


def ensure_repo(state: dict[str, Any], key: str) -> dict[str, Any]:
    repos = state.setdefault("repos", {})
    repo = repos.get(key)
    if not isinstance(repo, dict):
        repo = empty_repo()
        repos[key] = repo
    repo.setdefault("runs", [])
    repo.setdefault("suppressions", [])
    repo.setdefault("last_commit", "")
    repo.setdefault("last_run_id", "")
    repo.setdefault("baseline_ref", "")
    repo.setdefault("baseline_files", {})
    repo.setdefault("findings", [])
    return repo


def find_run(repo: dict[str, Any], run_id: str) -> dict[str, Any]:
    for run in repo.get("runs", []):
        if isinstance(run, dict) and run.get("id") == run_id:
            return run
    raise SystemExit(f"state.py: unknown run id: {run_id}")


def split_list(values: list[str] | None) -> list[str]:
    result: list[str] = []
    for value in values or []:
        result.extend(part.strip() for part in value.split(",") if part.strip())
    return result


def cmd_get(args: argparse.Namespace) -> int:
    with locked():
        state, changed = load_state()
        if changed:
            write_state(state)
        repo = state.get("repos", {}).get(args.repo_key, {})
        print(json.dumps(repo, indent=2))
    return 0


def cmd_begin(args: argparse.Namespace) -> int:
    with locked():
        state, _ = load_state()
        repo = ensure_repo(state, args.repo_key)
        run_id = args.run_id or new_run_id()
        if any(isinstance(run, dict) and run.get("id") == run_id for run in repo["runs"]):
            raise SystemExit(f"state.py: run id already exists: {run_id}")
        if args.repo_root:
            repo["repo_root"] = args.repo_root
        if args.remote:
            repo["remote"] = args.remote
        if args.base_branch:
            repo["base_branch"] = args.base_branch
        run = {
            "id": run_id,
            "mode": args.mode,
            "audited_ref": args.audited_ref,
            "target_ref": args.target_ref or args.audited_ref,
            "base_branch": args.base_branch or repo.get("base_branch", ""),
            "started_at": now_iso(),
            "finished_at": None,
            "status": "in_progress",
            "findings": {"total": 0, "fixed": 0, "deferred": 0, "reported": 0},
            "prs": [],
            "deferred_findings": [],
        }
        repo["runs"].append(run)
        repo["last_run_id"] = run_id
        write_state(state)
        print(run_id)
    return 0


def cmd_add_pr(args: argparse.Namespace) -> int:
    with locked():
        state, _ = load_state()
        repo = ensure_repo(state, args.repo_key)
        run = find_run(repo, args.run_id)
        pr = {
            "url": args.url,
            "number": args.number,
            "head": args.head or "",
            "base": args.base or "",
            "files": args.files,
            "status": args.status,
            "depends_on": split_list(args.depends_on),
            "title": args.title or "",
            "recorded_at": now_iso(),
        }
        prs = run.setdefault("prs", [])
        updated = False
        for index, existing in enumerate(prs):
            if not isinstance(existing, dict):
                continue
            if (args.url and existing.get("url") == args.url) or (
                args.head and existing.get("head") == args.head
            ):
                prs[index] = {**existing, **pr}
                updated = True
                break
        if not updated:
            prs.append(pr)
        write_state(state)
        print(json.dumps(pr, indent=2))
    return 0


def cmd_defer(args: argparse.Namespace) -> int:
    with locked():
        state, _ = load_state()
        repo = ensure_repo(state, args.repo_key)
        run = find_run(repo, args.run_id)
        finding = {
            "id": args.finding_id or "",
            "file": args.file,
            "line": args.line,
            "severity": args.severity,
            "reason": args.reason,
        }
        run.setdefault("deferred_findings", []).append(finding)
        write_state(state)
        print(json.dumps(finding, indent=2))
    return 0


def cmd_finish(args: argparse.Namespace) -> int:
    with locked():
        state, _ = load_state()
        repo = ensure_repo(state, args.repo_key)
        run = find_run(repo, args.run_id)
        run["status"] = args.status
        run["finished_at"] = now_iso()
        findings = run.setdefault("findings", {})
        if args.findings_total is not None:
            findings["total"] = args.findings_total
        if args.findings_fixed is not None:
            findings["fixed"] = args.findings_fixed
        if args.findings_deferred is not None:
            findings["deferred"] = args.findings_deferred
        if args.findings_reported is not None:
            findings["reported"] = args.findings_reported
        if args.areas_json:
            try:
                areas = json.loads(args.areas_json)
            except json.JSONDecodeError as exc:
                raise SystemExit(f"state.py: invalid --areas-json: {exc}") from exc
            if not isinstance(areas, dict):
                raise SystemExit("state.py: --areas-json must be a JSON object")
            run["areas"] = areas
        repo["last_run_id"] = args.run_id
        # Only a completed run advances the baseline. `research` runs deliver
        # findings without fixing them, so the next run must re-audit the range.
        if args.status == "completed" and run.get("audited_ref"):
            repo["last_commit"] = run["audited_ref"]
        write_state(state)
        print(
            json.dumps(
                {
                    "run_id": args.run_id,
                    "status": args.status,
                    "last_commit": repo.get("last_commit", ""),
                },
                indent=2,
            )
        )
    return 0


def cmd_suppress(args: argparse.Namespace) -> int:
    with locked():
        state, _ = load_state()
        repo = ensure_repo(state, args.repo_key)
        suppression = {
            "fingerprint": args.fingerprint,
            "reason": args.reason,
            "expires": args.expires,
            "created_at": now_iso(),
        }
        suppressions = repo.setdefault("suppressions", [])
        for index, existing in enumerate(suppressions):
            if isinstance(existing, dict) and existing.get("fingerprint") == args.fingerprint:
                suppressions[index] = suppression
                break
        else:
            suppressions.append(suppression)
        write_state(state)
        print(json.dumps(suppression, indent=2))
    return 0


def cmd_migrate(args: argparse.Namespace) -> int:
    with locked():
        state, changed = load_state()
        write_state(state)
        print(
            json.dumps(
                {
                    "state_path": str(STATE_PATH),
                    "schema_version": state.get("schema_version"),
                    "repos": len(state.get("repos", {})),
                    "changed": changed,
                },
                indent=2,
            )
        )
    return 0


def cmd_last(args: argparse.Namespace) -> int:
    with locked():
        state, changed = load_state()
        if changed:
            write_state(state)
        repo = state.get("repos", {}).get(args.repo_key, {})
        runs = [
            run
            for run in repo.get("runs", [])
            if isinstance(run, dict)
            and (not args.completed or run.get("status") == "completed")
        ]
        print(json.dumps(runs[-1] if runs else {}, indent=2))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    with locked():
        state, changed = load_state()
        if changed:
            write_state(state)
        print(json.dumps(sorted(state.get("repos", {}).keys()), indent=2))
    return 0


def cmd_path(args: argparse.Namespace) -> int:
    print(str(STATE_PATH))
    return 0


def blob_map(repo_path: str, ref: str) -> dict[str, str]:
    """Return path -> git blob sha for every blob tracked at ref."""
    proc = subprocess.run(
        ["git", "ls-tree", "-r", "-z", ref],
        cwd=repo_path,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"state.py: git ls-tree failed: {proc.stderr.strip()}")
    mapping: dict[str, str] = {}
    for entry in proc.stdout.split("\0"):
        if not entry:
            continue
        meta, _, path = entry.partition("\t")
        parts = meta.split()
        if len(parts) >= 3 and parts[1] == "blob":
            mapping[path] = parts[2]
    return mapping


def cmd_snapshot(args: argparse.Namespace) -> int:
    mapping = blob_map(args.repo, args.ref)
    with locked():
        state, _ = load_state()
        repo = ensure_repo(state, args.repo_key)
        repo["baseline_ref"] = args.ref
        repo["baseline_files"] = mapping
        write_state(state)
        print(
            json.dumps(
                {"baseline_ref": args.ref, "files": len(mapping)}, indent=2
            )
        )
    return 0


def cmd_changed(args: argparse.Namespace) -> int:
    current = blob_map(args.repo, args.ref)
    with locked():
        state, _ = load_state()
        repo = state.get("repos", {}).get(args.repo_key, {})
        baseline = repo.get("baseline_files") or {}
    baseline_paths = set(baseline)
    current_paths = set(current)
    changed = sorted(
        path
        for path in current_paths
        if path not in baseline or baseline.get(path) != current.get(path)
    )
    deleted = sorted(path for path in baseline_paths - current_paths)
    unchanged = sorted(
        path
        for path in current_paths & baseline_paths
        if baseline.get(path) == current.get(path)
    )
    print(
        json.dumps(
            {
                "ref": args.ref,
                "baseline_ref": repo.get("baseline_ref", ""),
                "changed": changed,
                "deleted": deleted,
                "unchanged_count": len(unchanged),
            },
            indent=2,
        )
    )
    return 0


def cmd_save_findings(args: argparse.Namespace) -> int:
    try:
        data = safe_load_json(args.findings)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"state.py: invalid findings file: {exc}") from exc
    findings = data.get("findings", []) if isinstance(data, dict) else data
    if not isinstance(findings, list):
        raise SystemExit("state.py: findings must be a list or an object with 'findings'")
    with locked():
        state, _ = load_state()
        repo = ensure_repo(state, args.repo_key)
        run = find_run(repo, args.run_id)
        run["findings_ledger"] = data
        # Carry the latest ledger forward; merged/deduped by id + file + root cause.
        indexed: dict[tuple[str, str, str], dict[str, Any]] = {}
        for existing in repo.get("findings", []):
            if isinstance(existing, dict):
                key = (
                    str(existing.get("id", "")),
                    str(existing.get("file", "")),
                    str(existing.get("root_cause", "")),
                )
                indexed[key] = existing
        for finding in findings:
            if not isinstance(finding, dict):
                continue
            key = (
                str(finding.get("id", "")),
                str(finding.get("file", "")),
                str(finding.get("root_cause", "")),
            )
            indexed[key] = finding
        repo["findings"] = list(indexed.values())
        write_state(state)
        print(
            json.dumps(
                {"run_id": args.run_id, "saved": len(findings), "carried": len(repo["findings"])},
                indent=2,
            )
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    get = sub.add_parser("get", help="print a repository's state entry")
    get.add_argument("repo_key")
    get.set_defaults(func=cmd_get)

    begin = sub.add_parser("begin", help="start a run")
    begin.add_argument("repo_key")
    begin.add_argument("--mode", choices=["incremental", "full"], required=True)
    begin.add_argument("--audited-ref", required=True)
    begin.add_argument("--target-ref", default="")
    begin.add_argument("--base-branch", default="")
    begin.add_argument("--repo-root", default="")
    begin.add_argument("--remote", default="")
    begin.add_argument("--run-id", default="")
    begin.set_defaults(func=cmd_begin)

    add_pr = sub.add_parser("add-pr", help="record or update a PR")
    add_pr.add_argument("repo_key")
    add_pr.add_argument("--run-id", required=True)
    add_pr.add_argument("--url", default="")
    add_pr.add_argument("--number", type=int, default=None)
    add_pr.add_argument("--head", default="")
    add_pr.add_argument("--base", default="")
    add_pr.add_argument("--files", type=int, required=True)
    add_pr.add_argument(
        "--status",
        choices=["open", "draft", "failed", "merged", "closed"],
        default="open",
    )
    add_pr.add_argument("--depends-on", action="append", default=[])
    add_pr.add_argument("--title", default="")
    add_pr.set_defaults(func=cmd_add_pr)

    defer = sub.add_parser("defer", help="record a deferred finding")
    defer.add_argument("repo_key")
    defer.add_argument("--run-id", required=True)
    defer.add_argument("--finding-id", default="")
    defer.add_argument("--file", required=True)
    defer.add_argument("--line", type=int, default=None)
    defer.add_argument("--severity", choices=["P0", "P1", "P2"], default="P2")
    defer.add_argument("--reason", required=True)
    defer.set_defaults(func=cmd_defer)

    finish = sub.add_parser("finish", help="finish a run")
    finish.add_argument("repo_key")
    finish.add_argument("--run-id", required=True)
    finish.add_argument(
        "--status",
        choices=["completed", "partial", "failed", "research"],
        required=True,
    )
    finish.add_argument("--findings-total", type=int, default=None)
    finish.add_argument("--findings-fixed", type=int, default=None)
    finish.add_argument("--findings-deferred", type=int, default=None)
    finish.add_argument(
        "--findings-reported",
        type=int,
        default=None,
        help="research-only findings delivered to the coordinator",
    )
    finish.add_argument(
        "--areas-json",
        default="",
        help='per-area status, e.g. {"A":{"status":"completed","findings":2}}',
    )
    finish.set_defaults(func=cmd_finish)

    suppress = sub.add_parser("suppress", help="add or replace a suppression")
    suppress.add_argument("repo_key")
    suppress.add_argument("--fingerprint", required=True)
    suppress.add_argument("--reason", required=True)
    suppress.add_argument("--expires", default="")
    suppress.set_defaults(func=cmd_suppress)

    migrate = sub.add_parser("migrate", help="migrate the state file")
    migrate.set_defaults(func=cmd_migrate)

    last = sub.add_parser("last", help="print the most recent run")
    last.add_argument("repo_key")
    last.add_argument(
        "--completed",
        action="store_true",
        help="only consider completed runs",
    )
    last.set_defaults(func=cmd_last)

    list_cmd = sub.add_parser("list", help="list repository keys")
    list_cmd.set_defaults(func=cmd_list)

    path = sub.add_parser("path", help="print the state path")
    path.set_defaults(func=cmd_path)

    snapshot = sub.add_parser(
        "snapshot", help="store content hashes of files reviewed at a ref"
    )
    snapshot.add_argument("repo_key")
    snapshot.add_argument("--repo", required=True, help="repository path")
    snapshot.add_argument("--ref", required=True, help="reviewed commit")
    snapshot.set_defaults(func=cmd_snapshot)

    changed = sub.add_parser(
        "changed", help="list paths changed since the stored baseline content"
    )
    changed.add_argument("repo_key")
    changed.add_argument("--repo", required=True, help="repository path")
    changed.add_argument("--ref", default="HEAD", help="commit to compare against baseline")
    changed.set_defaults(func=cmd_changed)

    save_findings = sub.add_parser(
        "save-findings", help="store a run's findings ledger and carry it forward"
    )
    save_findings.add_argument("repo_key")
    save_findings.add_argument("--run-id", required=True)
    save_findings.add_argument("--findings", required=True, help="ledger JSON path")
    save_findings.set_defaults(func=cmd_save_findings)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
