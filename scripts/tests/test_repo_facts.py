#!/usr/bin/env python3
"""Tests for repo-facts.py. Run: python3 -m unittest discover -s scripts/tests"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FACTS = Path(__file__).resolve().parents[1] / "repo-facts.py"


class RepoFactsTests(unittest.TestCase):
    def run_facts(self, cwd):
        return subprocess.run(
            [sys.executable, str(FACTS)],
            cwd=cwd,
            capture_output=True,
            text=True,
        )

    def test_outside_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_facts(directory)
            self.assertEqual(result.returncode, 0, result.stderr)
            facts = json.loads(result.stdout)
            self.assertFalse(facts["inside_worktree"])
            self.assertEqual(facts["repo_root"], "")

    def test_repository_facts_and_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(
                ["git", "config", "user.email", "audit@example.com"],
                cwd=root,
                check=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Audit Test"], cwd=root, check=True
            )
            (root / "package.json").write_text(
                json.dumps(
                    {
                        "scripts": {
                            "lint": "eslint .",
                            "test": "vitest",
                            "typecheck": "tsc --noEmit",
                        }
                    }
                ),
                encoding="utf-8",
            )
            (root / "Makefile").write_text(
                "format:\n\techo format\n\nlint:\n\techo lint\n", encoding="utf-8"
            )
            (root / "src").mkdir()
            (root / "src" / "a.ts").write_text("export const a = 1;\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True)
            subprocess.run(["git", "branch", "-M", "main"], cwd=root, check=True)

            result = self.run_facts(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            facts = json.loads(result.stdout)
            self.assertTrue(facts["inside_worktree"])
            self.assertEqual(facts["base_branch"], "main")
            self.assertEqual(facts["target_ref"], "main")
            self.assertEqual(len(facts["target_sha"]), 40)
            self.assertEqual(facts["dirty"], 0)
            commands = {candidate["command"] for candidate in facts["validation_candidates"]}
            self.assertIn("npm run lint", commands)
            self.assertIn("make format", commands)
            self.assertTrue(facts["repo_key"])

    def test_dirty_count(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(
                ["git", "config", "user.email", "audit@example.com"],
                cwd=root,
                check=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Audit Test"], cwd=root, check=True
            )
            (root / "a.txt").write_text("a\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True)
            (root / "a.txt").write_text("changed\n", encoding="utf-8")
            (root / "new.txt").write_text("new\n", encoding="utf-8")
            facts = json.loads(self.run_facts(root).stdout)
            self.assertEqual(facts["dirty"], 2)


if __name__ == "__main__":
    unittest.main()
