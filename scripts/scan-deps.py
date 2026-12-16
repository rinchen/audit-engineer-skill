#!/usr/bin/env python3
"""List locked dependencies; optionally query OSV advisories (explicit opt-in).

Offline by default: only reads lockfiles. With --osv, sends public package
names and locked versions to https://api.osv.dev (ask the user first).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from area_common import safe_read_text  # type: ignore  # noqa: E402

OSV_BATCH = "https://api.osv.dev/v1/querybatch"
OSV_VULN = "https://api.osv.dev/v1/vulns/"
ECOSYSTEMS = {
    "package-lock.json": "npm",
    "pnpm-lock.yaml": "npm",
    "yarn.lock": "npm",
    "Cargo.lock": "crates.io",
    "go.sum": "Go",
    "requirements.txt": "PyPI",
    "poetry.lock": "PyPI",
}
SEVERITY_ORDER = {"low": 0, "moderate": 1, "medium": 1, "high": 2, "critical": 3}


def parse_package_lock(text: str) -> list[tuple[str, str]]:
    data = json.loads(text)
    found: list[tuple[str, str]] = []
    packages = data.get("packages") if isinstance(data, dict) else None
    if isinstance(packages, dict):
        for key, meta in packages.items():
            if not key or not isinstance(meta, dict):
                continue
            name = meta.get("name") or key.split("node_modules/")[-1]
            version = meta.get("version")
            if isinstance(name, str) and isinstance(version, str):
                found.append((name, version))
    elif isinstance(data, dict) and isinstance(data.get("dependencies"), dict):
        def walk(deps: dict) -> None:
            for name, meta in deps.items():
                if isinstance(meta, dict) and isinstance(meta.get("version"), str):
                    found.append((name, meta["version"]))
                    if isinstance(meta.get("dependencies"), dict):
                        walk(meta["dependencies"])
        walk(data["dependencies"])
    return found


def parse_pnpm_lock(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    pattern = re.compile(
        r"^\s{2}'?/?(@?[^@\s'\"]+)@([^:(\s'\"]+)(?:\([^)]*\))?'?:"
    )
    for line in text.splitlines():
        match = pattern.match(line)
        if match:
            found.append((match.group(1), match.group(2)))
    return found


def parse_yarn_lock(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    current: str | None = None
    for line in text.splitlines():
        if not line.startswith((" ", "\t")) and line.endswith(":"):
            spec = line[:-1].split(",")[0].strip().strip('"')
            if "@" in spec:
                name = spec.rsplit("@", 1)[0]
                current = name
        elif current and re.match(r"^\s+version\s+", line):
            version = line.split("version", 1)[1].strip().strip('"')
            found.append((current, version))
            current = None
    return found


def parse_toml_blocks(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    name = version = None
    for line in text.splitlines():
        if line.strip() == "[[package]]":
            if name and version:
                found.append((name, version))
            name = version = None
            continue
        match = re.match(r'^\s*name\s*=\s*"([^"]+)"', line)
        if match:
            name = match.group(1)
        match = re.match(r'^\s*version\s*=\s*"([^"]+)"', line)
        if match:
            version = match.group(1)
    if name and version:
        found.append((name, version))
    return found


def parse_go_sum(text: str) -> list[tuple[str, str]]:
    seen: set[tuple[str, str]] = set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        version = parts[1].removesuffix("/go.mod")
        if parts[0] and version:
            seen.add((parts[0], version))
    return sorted(seen)


def parse_requirements(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        match = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==([^\s;]+)", line)
        if match:
            found.append((match.group(1), match.group(2)))
    return found


def collect(repo: Path) -> tuple[list[dict[str, str]], list[str]]:
    packages: list[dict[str, str]] = []
    lockfiles: list[str] = []
    parsers = {
        "package-lock.json": parse_package_lock,
        "pnpm-lock.yaml": parse_pnpm_lock,
        "yarn.lock": parse_yarn_lock,
        "Cargo.lock": parse_toml_blocks,
        "poetry.lock": parse_toml_blocks,
        "go.sum": parse_go_sum,
        "requirements.txt": parse_requirements,
    }
    for name, ecosystem in ECOSYSTEMS.items():
        path = repo / name
        if not path.exists():
            continue
        lockfiles.append(name)
        try:
            text = safe_read_text(path)
            pairs = parsers[name](text)
        except (ValueError, OSError, json.JSONDecodeError):
            continue
        for pkg_name, version in sorted(set(pairs)):
            packages.append(
                {
                    "name": pkg_name,
                    "version": version,
                    "ecosystem": ecosystem,
                    "source": name,
                }
            )
    # Go sums also live in subdirectories; check one level down.
    for go_sum in sorted(repo.glob("*/go.sum")):
        if go_sum.is_file() and not go_sum.is_symlink():
            rel = str(go_sum.relative_to(repo))
            if rel not in lockfiles:
                lockfiles.append(rel)
            try:
                for name, version in parse_go_sum(safe_read_text(go_sum)):
                    packages.append(
                        {"name": name, "version": version, "ecosystem": "Go", "source": rel}
                    )
            except (ValueError, OSError):
                continue
    return packages, lockfiles


def query_osv(packages: list[dict[str, str]], timeout: float = 20.0) -> dict[tuple[str, str], list[dict]]:
    results: dict[tuple[str, str], list[dict]] = {}
    for start in range(0, len(packages), 100):
        batch = packages[start : start + 100]
        payload = {
            "queries": [
                {
                    "package": {"name": p["name"], "ecosystem": p["ecosystem"]},
                    "version": p["version"],
                }
                for p in batch
            ]
        }
        request = urllib.request.Request(
            OSV_BATCH,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        for pkg, result in zip(batch, data.get("results", [])):
            vulns = result.get("vulns") or []
            if vulns:
                results[(pkg["name"], pkg["version"])] = vulns
    return results


def fetch_vuln(vuln_id: str, timeout: float = 20.0) -> dict:
    try:
        with urllib.request.urlopen(OSV_VULN + vuln_id, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        severity = (data.get("database_specific") or {}).get("severity")
        return {
            "id": vuln_id,
            "summary": data.get("summary", ""),
            "aliases": data.get("aliases", []),
            "severity": severity,
        }
    except Exception as exc:  # pragma: no cover - network boundary
        return {"id": vuln_id, "summary": "", "aliases": [], "severity": None, "error": str(exc)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--format", choices=["json", "text"], default="text")
    parser.add_argument("--osv", action="store_true", help="query OSV (sends public package names/versions)")
    parser.add_argument("--severity-min", choices=["low", "medium", "high", "critical"], default="low")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    try:
        packages, lockfiles = collect(repo)
    except OSError as exc:
        print(f"scan-deps: {exc}", file=sys.stderr)
        return 2

    output: dict = {
        "lockfiles": lockfiles,
        "package_count": len(packages),
        "packages": packages,
        "advisories": [],
        "osv_queried": False,
    }
    if args.osv:
        if not packages:
            print("scan-deps: no locked packages found", file=sys.stderr)
            return 1
        try:
            raw = query_osv(packages)
            vuln_ids = sorted({v["id"] for vulns in raw.values() for v in vulns})
            details = {vid: fetch_vuln(vid) for vid in vuln_ids}
            minimum = SEVERITY_ORDER[args.severity_min]
            advisories = []
            for pkg in packages:
                for vuln in raw.get((pkg["name"], pkg["version"]), []):
                    info = details.get(vuln["id"], vuln)
                    sev = (info.get("severity") or "").lower() or None
                    if sev and SEVERITY_ORDER.get(sev, 0) < minimum:
                        continue
                    advisories.append({**pkg, "id": vuln["id"], **{k: info.get(k) for k in ("summary", "aliases", "severity")}})
            output["advisories"] = advisories
            output["osv_queried"] = True
        except Exception as exc:  # pragma: no cover - network boundary
            print(f"scan-deps: OSV query failed: {exc}", file=sys.stderr)
            return 2

    if args.format == "json":
        print(json.dumps(output, indent=2))
    else:
        print(f"lockfiles: {', '.join(lockfiles) or 'none'}")
        print(f"packages: {len(packages)}")
        if args.osv:
            print(f"advisories: {len(output['advisories'])}")
            for item in output["advisories"]:
                print(
                    f"  {item['id']} {item['name']}@{item['version']} "
                    f"[{item['ecosystem']}] {item.get('severity') or ''}"
                )
        else:
            for pkg in packages:
                print(f"  {pkg['ecosystem']} {pkg['name']}@{pkg['version']} ({pkg['source']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
