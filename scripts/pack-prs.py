#!/usr/bin/env python3
"""Pack audit fix units into the fewest possible PRs under a hard file cap.

Input is JSON: either a list of units or {"units": [...]}. Each unit is:

    {"id": "U-001", "files": ["src/a.ts"], "depends_on": ["U-000"],
     "findings": ["F-001"], "description": "..."}

The script merges units that share files or have dependencies, splits any
cluster larger than the cap into ordered parts, and finds the smallest
feasible number of buckets. It never emits a bucket above the cap.

Output is JSON with N, lower_bound, K_min, optimal, reason, warnings, and
buckets. Each bucket carries files, item ids, findings, depends_on, and a
base_strategy of base/single/merge for stacked PRs.
"""

from __future__ import annotations

import argparse
import heapq
import json
import math
import sys
import time
from dataclasses import dataclass, field
from typing import Any

HARD_MAX_FILES = 99
DEFAULT_TIME_LIMIT = 2.0
MAX_SEARCH_NODES = 2_000_000


@dataclass
class Unit:
    id: str
    files: list[str]
    depends_on: list[str] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    description: str = ""


@dataclass
class Item:
    id: str
    files: list[str]
    findings: list[str] = field(default_factory=list)
    source_units: list[str] = field(default_factory=list)
    description: str = ""
    chain: str | None = None
    part: int = 1

    @property
    def size(self) -> int:
        return len(self.files)


class DSU:
    def __init__(self, ids: list[str]) -> None:
        self.parent = {value: value for value in ids}

    def find(self, value: str) -> str:
        while self.parent[value] != value:
            self.parent[value] = self.parent[self.parent[value]]
            value = self.parent[value]
        return value

    def union(self, left: str, right: str) -> None:
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root != right_root:
            self.parent[right_root] = left_root


def dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def load_units(path: str) -> list[Unit]:
    try:
        text = sys.stdin.read() if path == "-" else open(path, encoding="utf-8").read()
    except OSError as exc:
        raise ValueError(f"cannot read units: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid units JSON: {exc}") from exc

    raw = data.get("units", []) if isinstance(data, dict) else data
    if not isinstance(raw, list):
        raise ValueError("units must be a list or an object with a units list")

    units: list[Unit] = []
    seen_ids: set[str] = set()
    for index, obj in enumerate(raw):
        if not isinstance(obj, dict):
            raise ValueError(f"unit {index} is not an object")
        unit_id = str(obj.get("id") or f"U-{index + 1}")
        if unit_id in seen_ids:
            raise ValueError(f"duplicate unit id: {unit_id}")
        seen_ids.add(unit_id)
        files = obj.get("files") or []
        if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
            raise ValueError(f"unit {unit_id} files must be a list of strings")
        files = dedupe([f for f in files if f])
        depends_on = obj.get("depends_on") or []
        if not isinstance(depends_on, list) or not all(
            isinstance(d, str) for d in depends_on
        ):
            raise ValueError(f"unit {unit_id} depends_on must be a list of strings")
        findings = obj.get("findings") or []
        if not isinstance(findings, list) or not all(
            isinstance(f, str) for f in findings
        ):
            raise ValueError(f"unit {unit_id} findings must be a list of strings")
        units.append(
            Unit(
                id=unit_id,
                files=files,
                depends_on=dedupe([d for d in depends_on if d]),
                findings=dedupe([f for f in findings if f]),
                description=str(obj.get("description") or ""),
            )
        )

    ids = {unit.id for unit in units}
    for unit in units:
        for dependency in unit.depends_on:
            if dependency not in ids:
                raise ValueError(f"unit {unit.id} depends on unknown unit {dependency}")
            if dependency == unit.id:
                raise ValueError(f"unit {unit.id} depends on itself")
    return units


def topo_sort(group: list[Unit], by_id: dict[str, Unit]) -> list[Unit]:
    ids = {unit.id for unit in group}
    order = {unit.id: index for index, unit in enumerate(group)}
    indegree = {unit.id: 0 for unit in group}
    adjacency: dict[str, list[str]] = {unit.id: [] for unit in group}
    for unit in group:
        for dependency in unit.depends_on:
            if dependency in ids:
                adjacency[dependency].append(unit.id)
                indegree[unit.id] += 1

    ready = [(order[value], value) for value in ids if indegree[value] == 0]
    heapq.heapify(ready)
    result: list[Unit] = []
    while ready:
        _, value = heapq.heappop(ready)
        result.append(by_id[value])
        for dependent in adjacency[value]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                heapq.heappush(ready, (order[dependent], dependent))

    if len(result) != len(group):
        cycle = sorted(ids - {unit.id for unit in result})
        raise ValueError(f"dependency cycle among units: {', '.join(cycle)}")
    return result


def chunk(values: list[str], size: int) -> list[list[str]]:
    return [values[index : index + size] for index in range(0, len(values), size)]


def cluster_units(units: list[Unit], max_files: int) -> tuple[list[Item], list[dict[str, Any]]]:
    warnings: list[dict[str, Any]] = []
    if not units:
        return [], warnings

    dsu = DSU([unit.id for unit in units])
    file_owner: dict[str, str] = {}
    for unit in units:
        for dependency in unit.depends_on:
            dsu.union(unit.id, dependency)
        for path in unit.files:
            owner = file_owner.get(path)
            if owner is not None:
                dsu.union(unit.id, owner)
            else:
                file_owner[path] = unit.id

    groups: dict[str, list[Unit]] = {}
    for unit in units:
        groups.setdefault(dsu.find(unit.id), []).append(unit)

    original_order = {unit.id: index for index, unit in enumerate(units)}
    ordered_groups = sorted(
        groups.values(), key=lambda group: min(original_order[u.id] for u in group)
    )

    items: list[Item] = []
    for cluster_index, group in enumerate(ordered_groups, start=1):
        cluster_id = f"C{cluster_index}"
        by_id = {unit.id: unit for unit in units}
        ordered = topo_sort(group, by_id)

        seen_files: set[str] = set()
        ordered_files: list[tuple[Unit, list[str]]] = []
        for unit in ordered:
            files = []
            for path in unit.files:
                if path not in seen_files:
                    seen_files.add(path)
                    files.append(path)
            if files:
                ordered_files.append((unit, files))

        total = sum(len(files) for _, files in ordered_files)
        if total == 0:
            warnings.append(
                {"type": "empty_cluster", "cluster": cluster_id, "units": [u.id for u in group]}
            )
            continue

        description = "; ".join(u.description for u in ordered if u.description)
        findings_all = dedupe([finding for unit in ordered for finding in unit.findings])

        if total <= max_files:
            items.append(
                Item(
                    id=cluster_id,
                    files=dedupe([path for _, files in ordered_files for path in files]),
                    findings=findings_all,
                    source_units=[u.id for u in ordered],
                    description=description,
                )
            )
            continue

        parts: list[tuple[list[str], list[str], list[str]]] = []
        current_files: list[str] = []
        current_findings: list[str] = []
        current_units: list[str] = []

        def flush() -> None:
            nonlocal current_files, current_findings, current_units
            if current_files:
                parts.append((current_files, current_findings, current_units))
                current_files = []
                current_findings = []
                current_units = []

        for unit, files in ordered_files:
            if len(files) > max_files:
                original_count = len(files)
                filled_current = False
                findings_assigned = False
                # Fill the current part before chunking the remainder. This
                # avoids leaving a gap that the large unit could have filled.
                if current_files:
                    room = max_files - len(current_files)
                    if room > 0:
                        current_files.extend(files[:room])
                        current_units.append(unit.id)
                        for finding in unit.findings:
                            if finding not in current_findings:
                                current_findings.append(finding)
                        files = files[room:]
                        findings_assigned = True
                        filled_current = True
                        flush()
                chunks = chunk(files, max_files)
                for index, part_files in enumerate(chunks):
                    part_findings = []
                    if not findings_assigned and index == 0:
                        part_findings = list(unit.findings)
                        findings_assigned = True
                    parts.append((part_files, part_findings, [unit.id]))
                warnings.append(
                    {
                        "type": "split_unit",
                        "unit": unit.id,
                        "files": original_count,
                        "parts": len(chunks) + (1 if filled_current else 0),
                        "note": "Prefer pre-splitting very large units into dependency layers before packing.",
                    }
                )
                continue

            if current_files and len(current_files) + len(files) > max_files:
                flush()
            current_files.extend(files)
            current_units.append(unit.id)
            for finding in unit.findings:
                if finding not in current_findings:
                    current_findings.append(finding)

        flush()

        if len(parts) == 1:
            files, findings, units_in_part = parts[0]
            items.append(
                Item(
                    id=cluster_id,
                    files=files,
                    findings=findings,
                    source_units=units_in_part,
                    description=description,
                )
            )
            continue

        for part_index, (files, findings, units_in_part) in enumerate(parts, start=1):
            items.append(
                Item(
                    id=f"{cluster_id}-part-{part_index}",
                    files=files,
                    findings=findings,
                    source_units=units_in_part,
                    description=description,
                    chain=cluster_id,
                    part=part_index,
                )
            )
        warnings.append(
            {
                "type": "split_cluster",
                "cluster": cluster_id,
                "files": total,
                "parts": len(parts),
                "units": [u.id for u in ordered],
                "note": "Parts are stacked; part N is based on part N-1.",
            }
        )

    return items, warnings


def ordered_items(items: list[Item]) -> list[Item]:
    return sorted(items, key=lambda item: (item.part, -item.size, item.id))


def pack_ffd(items: list[Item], capacity: int) -> list[list[Item]]:
    bins: list[list[Item]] = []
    used: list[int] = []
    previous: dict[tuple[str, int], int] = {}

    for item in ordered_items(items):
        start = 0
        if item.chain and item.part > 1:
            start = previous.get((item.chain, item.part - 1), 0)
        placed = False
        for index in range(start, len(bins)):
            if used[index] + item.size <= capacity:
                bins[index].append(item)
                used[index] += item.size
                if item.chain:
                    previous[(item.chain, item.part)] = index
                placed = True
                break
        if not placed:
            bins.append([item])
            used.append(item.size)
            if item.chain:
                previous[(item.chain, item.part)] = len(bins) - 1
    return bins


def pack_exact(
    items: list[Item],
    capacity: int,
    bin_count: int,
    deadline: float,
) -> list[list[Item]] | None:
    if bin_count < 0:
        return None
    ordered = ordered_items(items)
    if bin_count == 0:
        return [] if not ordered else None

    bins: list[list[Item]] = [[] for _ in range(bin_count)]
    used = [0] * bin_count
    previous: dict[tuple[str, int], int] = {}
    nodes = 0

    def search(index: int, remaining: int, free_total: int) -> bool:
        nonlocal nodes
        if index == len(ordered):
            return True
        nodes += 1
        if nodes > MAX_SEARCH_NODES:
            raise TimeoutError
        if nodes % 2048 == 0 and time.monotonic() > deadline:
            raise TimeoutError
        if remaining > free_total:
            return False

        item = ordered[index]
        start = 0
        if item.chain and item.part > 1:
            start = previous.get((item.chain, item.part - 1), 0)
        seen_capacity: set[int] = set()
        for bin_index in range(start, bin_count):
            if used[bin_index] + item.size > capacity:
                continue
            remaining_capacity = capacity - used[bin_index]
            if remaining_capacity in seen_capacity:
                continue
            seen_capacity.add(remaining_capacity)
            bins[bin_index].append(item)
            used[bin_index] += item.size
            if item.chain:
                previous[(item.chain, item.part)] = bin_index
            if search(index + 1, remaining - item.size, free_total - item.size):
                return True
            if item.chain:
                previous.pop((item.chain, item.part), None)
            bins[bin_index].pop()
            used[bin_index] -= item.size
        return False

    total = sum(item.size for item in ordered)
    if search(0, total, bin_count * capacity):
        return [bucket for bucket in bins if bucket]
    return None


def compute_plan(
    items: list[Item], capacity: int, time_limit: float
) -> tuple[int, list[list[Item]], bool, str]:
    if not items:
        return 0, [], True, "No files to change; no PR is needed."

    ffd = pack_ffd(items, capacity)
    ffd_count = len(ffd)
    total = sum(item.size for item in items)
    lower = math.ceil(total / capacity)

    if ffd_count == lower:
        return ffd_count, ffd, True, f"Lower bound {lower} achieved; the count is minimal."

    deadline = time.monotonic() + max(0.1, time_limit)
    for candidate in range(lower, ffd_count):
        try:
            packing = pack_exact(items, capacity, candidate, deadline)
        except TimeoutError:
            return (
                ffd_count,
                ffd,
                False,
                "Exact search timed out; the FFD count is valid but not proven minimal.",
            )
        if packing is not None:
            return (
                len(packing),
                packing,
                True,
                f"Exact search found a feasible packing at {len(packing)} bins.",
            )

    return (
        ffd_count,
        ffd,
        True,
        f"Every packing below {ffd_count} is infeasible; {ffd_count} is the minimum feasible count.",
    )


def build_output(
    bins: list[list[Item]],
    capacity: int,
    lower: int,
    optimal: bool,
    reason: str,
    warnings: list[dict[str, Any]],
) -> dict[str, Any]:
    bins = [bucket for bucket in bins if bucket]
    part_bin: dict[tuple[str, int], int] = {}
    for bucket_index, bucket in enumerate(bins):
        for item in bucket:
            if item.chain:
                key = (item.chain, item.part)
                if key in part_bin:
                    raise ValueError(f"duplicate part in packing: {key}")
                part_bin[key] = bucket_index

    dependency_sets: list[set[int]] = []
    for bucket_index, bucket in enumerate(bins):
        dependencies: set[int] = set()
        for item in bucket:
            if item.chain and item.part > 1:
                previous_index = part_bin.get((item.chain, item.part - 1))
                if previous_index is None:
                    raise ValueError(
                        f"missing previous part for {item.chain} part {item.part}"
                    )
                if previous_index != bucket_index:
                    dependencies.add(previous_index)
        dependency_sets.append(dependencies)

    for bucket_index, dependencies in enumerate(dependency_sets):
        for dependency in dependencies:
            if dependency >= bucket_index:
                raise ValueError("internal error: non-topological bucket dependency")

    buckets = []
    unique_files: set[str] = set()
    for bucket_index, bucket in enumerate(bins):
        files: list[str] = []
        findings: list[str] = []
        item_infos = []
        for item in bucket:
            for path in item.files:
                if path not in files:
                    files.append(path)
            for finding in item.findings:
                if finding not in findings:
                    findings.append(finding)
            item_infos.append(
                {
                    "id": item.id,
                    "kind": "part" if item.chain else "unit",
                    "part": item.part,
                    "files": len(item.files),
                    "source_units": item.source_units,
                    "findings": item.findings,
                }
            )
        if len(files) > capacity:
            raise ValueError(
                f"bucket part-{bucket_index + 1} has {len(files)} files; cap is {capacity}"
            )
        unique_files.update(files)
        dependency_indices = sorted(dependency_sets[bucket_index])
        buckets.append(
            {
                "id": f"part-{bucket_index + 1}",
                "files": files,
                "file_count": len(files),
                "items": item_infos,
                "findings": findings,
                "depends_on": [
                    f"part-{index + 1}" for index in dependency_indices
                ],
                "base_strategy": (
                    "base"
                    if not dependency_indices
                    else ("single" if len(dependency_indices) == 1 else "merge")
                ),
            }
        )

    packed_total = sum(bucket["file_count"] for bucket in buckets)
    if packed_total != len(unique_files):
        warnings.append(
            {
                "type": "file_overlap",
                "note": "A file appears in more than one bucket; the plan is not file-disjoint.",
            }
        )

    return {
        "max_files": capacity,
        "hard_max_files": HARD_MAX_FILES,
        "N": len(unique_files),
        "packed_file_count": packed_total,
        "lower_bound": lower,
        "K_min": len(buckets),
        "optimal": optimal,
        "reason": reason,
        "warnings": warnings,
        "buckets": buckets,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--units", required=True, help="path to units JSON, or - for stdin")
    parser.add_argument("--max-files", type=int, default=HARD_MAX_FILES)
    parser.add_argument("--time-limit", type=float, default=DEFAULT_TIME_LIMIT)
    args = parser.parse_args()

    if args.max_files < 1 or args.max_files > HARD_MAX_FILES:
        raise ValueError(
            f"--max-files must be between 1 and {HARD_MAX_FILES}; the hard cap cannot be raised"
        )

    units = load_units(args.units)
    items, warnings = cluster_units(units, args.max_files)
    for item in items:
        if item.size > args.max_files:
            raise ValueError(f"item {item.id} has {item.size} files; cap is {args.max_files}")

    lower = math.ceil(sum(item.size for item in items) / args.max_files) if items else 0
    count, bins, optimal, reason = compute_plan(items, args.max_files, args.time_limit)
    count = len(bins)

    auto_split = any(warning.get("type") == "split_unit" for warning in warnings)
    if auto_split and count > lower:
        optimal = False
        reason = (
            f"For the current auto-split parts, {count} is the best packing found."
            " A unit larger than the cap was split at file boundaries; pre-split"
            " it by dependency layers and re-run to prove the minimum."
        )

    output = build_output(
        bins, args.max_files, lower, optimal, reason, warnings
    )
    output["auto_split"] = auto_split
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        print(f"pack-prs: {exc}", file=sys.stderr)
        raise SystemExit(2)
    except KeyboardInterrupt:
        raise SystemExit(130)
