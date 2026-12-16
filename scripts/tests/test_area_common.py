#!/usr/bin/env python3
"""Tests for area_common.py. Run: python3 -m unittest discover -s scripts/tests"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from area_common import (  # type: ignore  # noqa: E402
    assign_entries,
    changed_files,
    diff_shape,
    first_parent_commits,
    glob_to_regex,
    repo_guidance,
    sanitize_display,
    working_tree_dirty,
)


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def init_repo(root: Path) -> None:
    git(root, "init", "-q")
    git(root, "config", "user.email", "audit@example.com")
    git(root, "config", "user.name", "Audit Test")
    git(root, "checkout", "-q", "-b", "main")


class GlobTests(unittest.TestCase):
    def assertMatches(self, pattern: str, path: str) -> None:
        self.assertIsNotNone(
            glob_to_regex(pattern).match(path), f"{pattern!r} should match {path!r}"
        )

    def assertNoMatch(self, pattern: str, path: str) -> None:
        self.assertIsNone(
            glob_to_regex(pattern).match(path), f"{pattern!r} should not match {path!r}"
        )

    def test_double_star(self):
        self.assertMatches("src/**", "src/a.ts")
        self.assertMatches("src/**", "src/a/b.ts")
        self.assertNoMatch("src/**", "lib/a.ts")

    def test_double_star_directory(self):
        self.assertMatches("src/**/*.ts", "src/a.ts")
        self.assertMatches("src/**/*.ts", "src/a/b.ts")
        self.assertNoMatch("src/**/*.ts", "src/a/b.js")
        self.assertMatches("**/*.test.ts", "a.test.ts")
        self.assertMatches("**/*.test.ts", "src/a/b.test.ts")

    def test_single_star(self):
        self.assertMatches("src/*.ts", "src/a.ts")
        self.assertNoMatch("src/*.ts", "src/a/b.ts")

    def test_question_and_class(self):
        self.assertMatches("src/?.ts", "src/a.ts")
        self.assertNoMatch("src/?.ts", "src/ab.ts")
        self.assertMatches("src/[ab].ts", "src/a.ts")
        self.assertMatches("src/[!a].ts", "src/b.ts")
        self.assertNoMatch("src/[!a].ts", "src/a.ts")

    def test_windows_and_dot_prefix(self):
        self.assertMatches(".\\src\\main\\**", "src/main/a.ts")
        self.assertMatches("./src/**", "src/a.ts")

    def test_sanitize_display(self):
        self.assertEqual(sanitize_display("a\nb\tc"), "a\\x0ab\\x09c")
        self.assertEqual(sanitize_display("normal/path.ts"), "normal/path.ts")


class AssignTests(unittest.TestCase):
    def setUp(self):
        self.assignments = {
            "areas": {
                "A": ["src/main/**"],
                "B": ["src/transport/**"],
                "C": ["src/renderer/**"],
                "D": [".github/**", "**/*.spec.ts"],
            },
            "shared": ["package.json"],
        }

    def test_clean_assignment(self):
        entries = [
            {"status": "M", "path": "src/main/a.ts"},
            {"status": "M", "path": "src/transport/b.ts"},
            {"status": "A", "path": "src/renderer/c.ts"},
            {"status": "M", "path": ".github/workflows/ci.yml"},
            {"status": "M", "path": "package.json"},
        ]
        result = assign_entries(entries, self.assignments)
        self.assertTrue(result["clean"])
        self.assertEqual(result["areas"]["A"], ["src/main/a.ts"])
        self.assertEqual(result["shared"], ["package.json"])
        self.assertEqual(result["unassigned"], [])
        self.assertEqual(result["overlaps"], [])

    def test_unassigned_and_overlap(self):
        entries = [
            {"status": "M", "path": "other.txt"},
            {"status": "M", "path": "src/main/a.spec.ts"},
        ]
        result = assign_entries(entries, self.assignments)
        self.assertFalse(result["clean"])
        self.assertEqual(result["unassigned"], ["other.txt"])
        self.assertEqual(len(result["overlaps"]), 1)
        self.assertEqual(result["overlaps"][0]["areas"], ["A", "D"])

    def test_exclude_makes_broad_area_disjoint(self):
        assignments = {
            "areas": {
                "B": ["src/renderer/lib/meshcore/**"],
                "C": {
                    "include": ["src/renderer/lib/**"],
                    "exclude": ["src/renderer/lib/meshcore/**"],
                },
            },
            "shared": [],
        }
        entries = [
            {"status": "M", "path": "src/renderer/lib/meshcore/a.ts"},
            {"status": "M", "path": "src/renderer/lib/other.ts"},
        ]
        result = assign_entries(entries, assignments)
        self.assertTrue(result["clean"])
        self.assertEqual(result["areas"]["B"], ["src/renderer/lib/meshcore/a.ts"])
        self.assertEqual(result["areas"]["C"], ["src/renderer/lib/other.ts"])

    def test_rename_crossing_areas(self):
        entries = [
            {
                "status": "R",
                "path": "src/transport/new.ts",
                "old_path": "src/main/old.ts",
            }
        ]
        result = assign_entries(entries, self.assignments)
        self.assertEqual(len(result["renamed"]), 1)
        self.assertTrue(result["warnings"])
        self.assertEqual(result["areas"]["B"], ["src/transport/new.ts"])


class GitTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        init_repo(self.root)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_changed_files(self):
        (self.root / "a.txt").write_text("a\n", encoding="utf-8")
        (self.root / "b.txt").write_text("b\n", encoding="utf-8")
        (self.root / "e.txt").write_text("e\n", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")
        git(self.root, "mv", "a.txt", "c.txt")
        (self.root / "b.txt").write_text("b2\n", encoding="utf-8")
        (self.root / "d.txt").write_text("d\n", encoding="utf-8")
        git(self.root, "rm", "-q", "e.txt")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "change")

        entries = changed_files(self.root, "HEAD~1", "HEAD")
        by_status = {}
        for entry in entries:
            by_status.setdefault(entry["status"], []).append(entry)
        self.assertIn("R", by_status)
        rename = by_status["R"][0]
        self.assertEqual(rename["old_path"], "a.txt")
        self.assertEqual(rename["path"], "c.txt")
        self.assertIn("b.txt", [entry["path"] for entry in by_status["M"]])
        self.assertIn("d.txt", [entry["path"] for entry in by_status["A"]])
        self.assertIn("e.txt", [entry["path"] for entry in by_status["D"]])

    def test_first_parent_commits(self):
        (self.root / "base.txt").write_text("base\n", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")
        base = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

        git(self.root, "checkout", "-q", "-b", "side")
        (self.root / "side.txt").write_text("side\n", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "side change")
        git(self.root, "checkout", "-q", "main")
        (self.root / "main.txt").write_text("main\n", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "main change")
        git(self.root, "merge", "--no-ff", "-m", "merge side", "side")

        commits = first_parent_commits(self.root, base, "HEAD")
        subjects = [commit["subject"] for commit in commits]
        self.assertIn("merge side", subjects)
        self.assertIn("main change", subjects)
        self.assertNotIn("side change", subjects)

    def test_diff_shape_mechanical(self):
        for index in range(30):
            (self.root / f"f{index}.txt").write_text("\n", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")
        base = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for index in range(30):
            (self.root / f"f{index}.txt").write_text("changed\n", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "mechanical")
        shape = diff_shape(self.root, base, "HEAD")
        self.assertIn("bulk mechanical rewrite", shape)

    def test_repo_guidance(self):
        (self.root / "AGENTS.md").write_text("# rules\n", encoding="utf-8")
        self.assertIn("AGENTS.md", repo_guidance(self.root))

    def test_working_tree_dirty(self):
        (self.root / "untracked.txt").write_text("x\n", encoding="utf-8")
        self.assertTrue(working_tree_dirty(self.root))


if __name__ == "__main__":
    unittest.main()
