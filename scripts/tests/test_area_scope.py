#!/usr/bin/env python3
"""Tests for area-scope.py. Run: python3 -m unittest discover -s scripts/tests"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCOPE = Path(__file__).resolve().parents[1] / "area-scope.py"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def init_repo(root: Path) -> None:
    git(root, "init", "-q")
    git(root, "config", "user.email", "audit@example.com")
    git(root, "config", "user.name", "Audit Test")
    git(root, "checkout", "-q", "-b", "main")


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        init_repo(self.root)
        (self.root / "src").mkdir()
        (self.root / "src" / "a.ts").write_text("a\n", encoding="utf-8")
        (self.root / ".github").mkdir()
        (self.root / ".github" / "ci.yml").write_text("ci\n", encoding="utf-8")
        (self.root / "package.json").write_text("{}\n", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")
        (self.root / "src" / "a.ts").write_text("a2\n", encoding="utf-8")
        (self.root / "src" / "b.ts").write_text("b\n", encoding="utf-8")
        (self.root / ".github" / "ci.yml").write_text("ci2\n", encoding="utf-8")
        (self.root / "package.json").write_text('{"changed":true}\n', encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "change")

    def tearDown(self):
        self.tempdir.cleanup()

    def write_assignments(self, data):
        path = self.root / "assignments.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def run_scope(self, assignments, *extra):
        return subprocess.run(
            [
                sys.executable,
                str(SCOPE),
                "--repo",
                str(self.root),
                "--baseline",
                "HEAD~1",
                "--target",
                "HEAD",
                "--assignments",
                str(assignments),
                *extra,
            ],
            capture_output=True,
            text=True,
        )

    def test_clean_json(self):
        assignments = self.write_assignments(
            {
                "areas": {
                    "A": ["src/**"],
                    "B": ["lib/**"],
                    "C": ["ui/**"],
                    "D": [".github/**"],
                },
                "shared": ["package.json"],
            }
        )
        result = self.run_scope(assignments)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["clean"])
        self.assertEqual(report["changed"], 4)
        self.assertEqual(report["areas"]["A"]["count"], 2)
        self.assertEqual(report["areas"]["D"]["count"], 1)
        self.assertEqual(report["shared"], ["package.json"])
        self.assertEqual(report["unassigned"], [])

    def test_strict_unassigned(self):
        (self.root / "other.txt").write_text("other\n", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "unassigned")
        assignments = self.write_assignments({"areas": {"A": ["src/**"]}, "shared": []})
        result = self.run_scope(
            assignments,
            "--baseline",
            "HEAD~2",
            "--target",
            "HEAD",
            "--strict",
        )
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertFalse(report["clean"])
        self.assertIn("other.txt", report["unassigned"])

    def test_exclude(self):
        assignments = self.write_assignments(
            {
                "areas": {
                    "A": {"include": ["src/**"], "exclude": ["src/a.ts"]},
                    "C": ["src/a.ts"],
                },
                "shared": [".github/**", "package.json"],
            }
        )
        result = self.run_scope(assignments, "--strict")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["clean"])
        self.assertEqual(report["areas"]["A"]["files"], ["src/b.ts"])
        self.assertEqual(report["areas"]["C"]["files"], ["src/a.ts"])

    def test_overlap(self):
        assignments = self.write_assignments(
            {"areas": {"A": ["src/**"], "D": ["src/**"]}, "shared": []}
        )
        result = self.run_scope(assignments, "--strict")
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertEqual(len(report["overlaps"]), 2)
        self.assertEqual(report["overlaps"][0]["areas"], ["A", "D"])

    def test_text_format(self):
        assignments = self.write_assignments(
            {"areas": {"A": ["src/**"]}, "shared": [".github/**", "package.json"]}
        )
        result = self.run_scope(assignments, "--format", "text")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("clean: yes", result.stdout)
        self.assertIn("area A: 2 files", result.stdout)

    def test_rename_and_delete(self):
        git(self.root, "mv", "src/a.ts", "src/c.ts")
        git(self.root, "rm", "-q", "src/b.ts")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "rename and delete")
        assignments = self.write_assignments(
            {"areas": {"A": ["src/**"]}, "shared": [".github/**", "package.json"]}
        )
        result = subprocess.run(
            [
                sys.executable,
                str(SCOPE),
                "--repo",
                str(self.root),
                "--baseline",
                "HEAD~1",
                "--target",
                "HEAD",
                "--assignments",
                str(assignments),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["renamed"])
        self.assertEqual(report["renamed"][0]["from"], "src/a.ts")
        self.assertEqual(report["renamed"][0]["to"], "src/c.ts")
        self.assertIn("src/b.ts", report["deleted"])

    def test_invalid_json(self):
        path = self.root / "bad.json"
        path.write_text("not json", encoding="utf-8")
        result = self.run_scope(path)
        self.assertEqual(result.returncode, 2)
        self.assertIn("area-scope", result.stderr)


if __name__ == "__main__":
    unittest.main()
