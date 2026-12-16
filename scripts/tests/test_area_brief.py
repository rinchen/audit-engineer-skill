#!/usr/bin/env python3
"""Tests for area-brief.py. Run: python3 -m unittest discover -s scripts/tests"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BRIEF = Path(__file__).resolve().parents[1] / "area-brief.py"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def init_repo(root: Path) -> None:
    git(root, "init", "-q")
    git(root, "config", "user.email", "audit@example.com")
    git(root, "config", "user.name", "Audit Test")
    git(root, "checkout", "-q", "-b", "main")


class BriefTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.files_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.files_dir.cleanup)
        init_repo(self.root)

        (self.root / "src" / "main").mkdir(parents=True)
        (self.root / "src" / "renderer").mkdir(parents=True)
        (self.root / ".github").mkdir()
        (self.root / "docs").mkdir()
        (self.root / "src" / "main" / "a.ts").write_text("a\n", encoding="utf-8")
        (self.root / "src" / "renderer" / "c.ts").write_text("c\n", encoding="utf-8")
        (self.root / ".github" / "ci.yml").write_text("ci\n", encoding="utf-8")
        (self.root / "docs" / "guide.md").write_text("guide\n", encoding="utf-8")
        (self.root / "package.json").write_text("{}\n", encoding="utf-8")
        (self.root / "AGENTS.md").write_text("# rules\n", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")

        (self.root / "src" / "main" / "a.ts").write_text("a2\n", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "change one")
        (self.root / ".github" / "ci.yml").write_text("ci2\n", encoding="utf-8")
        (self.root / "package.json").write_text('{"changed":true}\n', encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "change two")

        self.assignments = Path(self.files_dir.name) / "assignments.json"
        self.assignments.write_text(
            json.dumps(
                {
                    "areas": {
                        "A": ["src/main/**"],
                        "B": ["src/transport/**"],
                        "C": ["src/renderer/**"],
                        "D": [".github/**", "docs/**"],
                    },
                    "shared": ["package.json"],
                }
            ),
            encoding="utf-8",
        )
        self.owner = Path(self.files_dir.name) / "owner.md"
        self.owner.write_text(
            "- Do not flag the intentionally disabled button.\n"
            "- Do not change repository settings.\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def run_brief(self, *extra):
        return subprocess.run(
            [
                sys.executable,
                str(BRIEF),
                "--repo",
                str(self.root),
                "--baseline",
                "HEAD~2",
                "--target",
                "HEAD",
                "--assignments",
                str(self.assignments),
                "--owner-decisions",
                str(self.owner),
                *extra,
            ],
            capture_output=True,
            text=True,
        )

    def test_single_brief(self):
        result = self.run_brief("--area", "A")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = result.stdout
        self.assertIn("audit area A", output)
        self.assertIn("prefix `A-`", output)
        self.assertIn("src/main/a.ts", output)
        self.assertIn("change one", output)
        self.assertIn("change two", output)
        self.assertIn("Do not flag the intentionally disabled button.", output)
        self.assertIn("AGENTS.md", output)
        self.assertIn('"id": "A-001"', output)
        self.assertNotIn("{{", output)
        self.assertNotIn("}}", output)

    def test_all_briefs_and_json(self):
        result = self.run_brief("--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        contexts = json.loads(result.stdout)
        self.assertEqual(sorted(contexts), ["A", "B", "C", "D"])
        self.assertEqual(contexts["A"]["file_count"], 1)
        self.assertEqual(contexts["B"]["file_count"], 0)
        self.assertIn("src/main/a.ts", contexts["A"]["files"])
        self.assertIn("none supplied", contexts["A"]["prior_open"].lower())

    def test_out_directory(self):
        out_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(out_tmp.cleanup)
        out = Path(out_tmp.name) / "briefs"
        result = self.run_brief("--out", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in (
            "A.md",
            "B.md",
            "C.md",
            "D.md",
            "context.json",
            "findings.schema.json",
        ):
            self.assertTrue((out / name).exists(), name)
        context = json.loads((out / "context.json").read_text(encoding="utf-8"))
        self.assertEqual(context["D"]["file_count"], 1)
        status = subprocess.run(
            ["git", "status", "--short"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(status.strip(), "")

    def test_dirty_tree_warning(self):
        (self.root / "src" / "main" / "a.ts").write_text("dirty\n", encoding="utf-8")
        result = self.run_brief("--area", "A")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("uncommitted path(s)", result.stdout)
        self.assertIn("git show", result.stdout)
        self.assertIn("Do not report findings from uncommitted changes", result.stdout)

    def test_unknown_area(self):
        result = self.run_brief("--area", "Z")
        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown area", result.stderr)


if __name__ == "__main__":
    unittest.main()
