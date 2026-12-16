#!/usr/bin/env python3
"""Tests for pack-prs.py. Run: python3 -m unittest discover -s scripts/tests"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACK = Path(__file__).resolve().parents[1] / "pack-prs.py"


def files(prefix: str, count: int) -> list[str]:
    return [f"{prefix}/{index}.txt" for index in range(count)]


def run_pack(units, cap=99, time_limit=2.0):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
        json.dump({"units": units}, handle)
        path = handle.name
    try:
        return subprocess.run(
            [
                sys.executable,
                str(PACK),
                "--units",
                path,
                "--max-files",
                str(cap),
                "--time-limit",
                str(time_limit),
            ],
            capture_output=True,
            text=True,
        )
    finally:
        os.unlink(path)


def parse(result):
    if result.returncode != 0:
        raise AssertionError(f"pack-prs failed ({result.returncode}): {result.stderr}")
    return json.loads(result.stdout)


class PackTests(unittest.TestCase):
    def assert_cap(self, plan):
        for bucket in plan["buckets"]:
            self.assertLessEqual(bucket["file_count"], plan["max_files"])
            self.assertEqual(bucket["file_count"], len(bucket["files"]))

    def test_empty(self):
        plan = parse(run_pack([]))
        self.assertEqual(plan["N"], 0)
        self.assertEqual(plan["K_min"], 0)
        self.assertEqual(plan["buckets"], [])
        self.assertTrue(plan["optimal"])

    def test_single_unit(self):
        plan = parse(run_pack([{"id": "U1", "files": files("a", 90)}]))
        self.assertEqual(plan["N"], 90)
        self.assertEqual(plan["K_min"], 1)
        self.assertEqual(plan["buckets"][0]["file_count"], 90)
        self.assertEqual(plan["buckets"][0]["base_strategy"], "base")
        self.assert_cap(plan)

    def test_two_units_fifty(self):
        plan = parse(
            run_pack(
                [
                    {"id": "U1", "files": files("a", 50)},
                    {"id": "U2", "files": files("b", 50)},
                ]
            )
        )
        self.assertEqual(plan["N"], 100)
        self.assertEqual(plan["lower_bound"], 2)
        self.assertEqual(plan["K_min"], 2)
        self.assertTrue(plan["optimal"])
        self.assert_cap(plan)

    def test_three_units_fifty_forces_three(self):
        plan = parse(
            run_pack(
                [
                    {"id": "U1", "files": files("a", 50)},
                    {"id": "U2", "files": files("b", 50)},
                    {"id": "U3", "files": files("c", 50)},
                ]
            )
        )
        self.assertEqual(plan["N"], 150)
        self.assertEqual(plan["lower_bound"], 2)
        self.assertEqual(plan["K_min"], 3)
        self.assertTrue(plan["optimal"])
        self.assert_cap(plan)

    def test_four_units_fifty_forces_four(self):
        plan = parse(
            run_pack(
                [
                    {"id": f"U{index}", "files": files(chr(97 + index), 50)}
                    for index in range(4)
                ]
            )
        )
        self.assertEqual(plan["N"], 200)
        self.assertEqual(plan["lower_bound"], 3)
        self.assertEqual(plan["K_min"], 4)
        self.assertTrue(plan["optimal"])
        self.assert_cap(plan)

    def test_single_unit_over_cap_is_stacked(self):
        plan = parse(run_pack([{"id": "U1", "files": files("a", 100)}]))
        self.assertEqual(plan["N"], 100)
        self.assertEqual(plan["K_min"], 2)
        self.assertTrue(plan["auto_split"])
        self.assert_cap(plan)
        self.assertEqual(plan["buckets"][1]["depends_on"], ["part-1"])
        self.assertEqual(plan["buckets"][1]["base_strategy"], "single")

    def test_large_unit_three_hundred(self):
        plan = parse(run_pack([{"id": "U1", "files": files("a", 300)}]))
        self.assertEqual(plan["N"], 300)
        self.assertEqual(plan["lower_bound"], 4)
        self.assertEqual(plan["K_min"], 4)
        self.assertTrue(plan["optimal"])
        self.assert_cap(plan)

    def test_shared_file_merges_units(self):
        plan = parse(
            run_pack(
                [
                    {"id": "U1", "files": ["shared.txt", "a.txt"]},
                    {"id": "U2", "files": ["shared.txt", "b.txt"]},
                ]
            )
        )
        self.assertEqual(plan["N"], 3)
        self.assertEqual(plan["K_min"], 1)
        self.assertEqual(len(plan["buckets"][0]["items"]), 1)

    def test_dependency_merges_units(self):
        plan = parse(
            run_pack(
                [
                    {"id": "U1", "files": files("a", 10)},
                    {
                        "id": "U2",
                        "files": files("b", 20),
                        "depends_on": ["U1"],
                    },
                ]
            )
        )
        self.assertEqual(plan["N"], 30)
        self.assertEqual(plan["K_min"], 1)

    def test_packing_fills_gaps(self):
        plan = parse(
            run_pack(
                [
                    {"id": "U1", "files": files("a", 60)},
                    {"id": "U2", "files": files("b", 30)},
                    {"id": "U3", "files": files("c", 10)},
                ]
            )
        )
        self.assertEqual(plan["N"], 100)
        self.assertEqual(plan["K_min"], 2)
        self.assertEqual(
            sorted(bucket["file_count"] for bucket in plan["buckets"]), [10, 90]
        )
        self.assert_cap(plan)

    def test_large_unit_fills_current_gap(self):
        plan = parse(
            run_pack(
                [
                    {
                        "id": "A",
                        "files": files("a", 120),
                        "depends_on": ["B", "C"],
                    },
                    {"id": "B", "files": files("b", 20)},
                    {"id": "C", "files": files("c", 20)},
                ]
            )
        )
        self.assertEqual(plan["N"], 160)
        self.assertEqual(plan["lower_bound"], 2)
        self.assertEqual(plan["K_min"], 2)
        self.assertTrue(plan["optimal"])
        self.assertEqual(
            sorted(bucket["file_count"] for bucket in plan["buckets"]), [61, 99]
        )
        self.assert_cap(plan)

    def test_auto_split_is_not_claimed_minimal(self):
        # A 100-file unit auto-splits into 99 + 1. Three independent 50-file
        # units force 4 PRs for those parts, but a 49 + 49 + 2 split of the
        # 100-file unit could reach the 3-PR lower bound.
        plan = parse(
            run_pack(
                [
                    {"id": "A", "files": files("a", 100)},
                    {"id": "B", "files": files("b", 50)},
                    {"id": "C", "files": files("c", 50)},
                    {"id": "D", "files": files("d", 50)},
                ]
            )
        )
        self.assertEqual(plan["N"], 250)
        self.assertEqual(plan["lower_bound"], 3)
        self.assertEqual(plan["K_min"], 4)
        self.assertFalse(plan["optimal"])
        self.assertTrue(plan["auto_split"])
        self.assertIn("auto-split", plan["reason"])
        self.assert_cap(plan)

    def test_exact_search_beats_ffd(self):
        # FFD needs 3 bins here; the exact search finds the optimal 2.
        units = [
            {"id": f"U{index}", "files": files(f"u{index}", size)}
            for index, size in enumerate([2, 2, 2, 3, 5, 6])
        ]
        plan = parse(run_pack(units, cap=10))
        self.assertEqual(plan["N"], 20)
        self.assertEqual(plan["lower_bound"], 2)
        self.assertEqual(plan["K_min"], 2)
        self.assertTrue(plan["optimal"])
        self.assert_cap(plan)

    def test_multiple_dependencies_use_merge_strategy(self):
        plan = parse(
            run_pack(
                [
                    {"id": "A", "files": files("a", 120)},
                    {"id": "B", "files": files("b", 120)},
                    {"id": "C", "files": files("c", 50)},
                ]
            )
        )
        self.assertEqual(plan["N"], 290)
        self.assertEqual(plan["K_min"], 3)
        self.assertIn("merge", [bucket["base_strategy"] for bucket in plan["buckets"]])
        self.assert_cap(plan)

    def test_cycle_is_rejected(self):
        result = run_pack(
            [
                {"id": "A", "files": ["a"], "depends_on": ["B"]},
                {"id": "B", "files": ["b"], "depends_on": ["A"]},
            ]
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cycle", result.stderr.lower())

    def test_missing_dependency_is_rejected(self):
        result = run_pack(
            [{"id": "A", "files": ["a"], "depends_on": ["missing"]}]
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown unit", result.stderr.lower())

    def test_cap_cannot_exceed_99(self):
        result = run_pack([{"id": "A", "files": ["a"]}], cap=100)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hard cap", result.stderr.lower())

    def test_every_bucket_respects_cap(self):
        units = [
            {"id": f"U{index}", "files": files(f"u{index}", 37)}
            for index in range(8)
        ]
        plan = parse(run_pack(units))
        self.assert_cap(plan)
        self.assertEqual(plan["N"], 296)


if __name__ == "__main__":
    unittest.main()
