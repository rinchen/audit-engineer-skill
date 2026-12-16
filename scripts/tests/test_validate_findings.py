#!/usr/bin/env python3
"""Tests for validate-findings.py. Run: python3 -m unittest discover -s scripts/tests"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
VALIDATOR = SCRIPTS / "validate-findings.py"
sys.path.insert(0, str(SCRIPTS))

from area_common import safe_read_text  # type: ignore  # noqa: E402


def finding(**overrides):
    base = {
        "id": "A-001",
        "title": "Missing auth check on admin route",
        "severity": "P0",
        "security_severity": "high",
        "category": "security",
        "file": "src/a.ts",
        "line": 10,
        "evidence": {
            "repro": "",
            "observed": "route returns data",
            "expected": "401",
            "confidence": "high",
        },
        "boundary": {
            "principal": "unauthenticated user",
            "input": "GET /admin",
            "control": "auth middleware",
            "crossed": "route boundary",
            "resource": "admin data",
        },
        "impact": "anyone reads admin data",
        "root_cause": "handler mounted before auth",
        "fix": "apply auth middleware",
        "files": ["src/a.ts"],
        "status": "confirmed",
    }
    base.update(overrides)
    return base


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, name, data):
        path = self.dir / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def run_validator(self, *args):
        return subprocess.run(
            [sys.executable, str(VALIDATOR), *map(str, args)],
            capture_output=True,
            text=True,
        )

    def test_valid_ledger(self):
        path = self.write("a.json", {"area": "A", "findings": [finding()]})
        result = self.run_validator(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["findings"], 1)

    def test_security_finding_requires_boundary_and_severity(self):
        bad = finding()
        del bad["boundary"]
        del bad["security_severity"]
        path = self.write("bad.json", {"findings": [bad]})
        result = self.run_validator(path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("boundary", result.stderr)
        self.assertIn("security_severity", result.stderr)

    def test_needs_validation_requires_holds_if_and_no_security_severity(self):
        item = finding(status="needs_validation", holds_if="")
        path = self.write("nv.json", {"findings": [item]})
        result = self.run_validator(path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("holds_if", result.stderr)
        self.assertIn("security_severity", result.stderr)

    def test_refuted_requires_reason(self):
        item = finding(status="refuted")
        path = self.write("r.json", {"findings": [item]})
        result = self.run_validator(path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("reason", result.stderr)

    def test_duplicate_id_and_bad_id(self):
        path = self.write(
            "dup.json", {"findings": [finding(), finding(title="other")]}
        )
        result = self.run_validator(path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate id", result.stderr)
        bad = self.write("badid.json", {"findings": [finding(id="nope")]})
        result = self.run_validator(bad)
        self.assertEqual(result.returncode, 1)
        self.assertIn("id must match", result.stderr)

    def test_merge_dedupes_by_file_and_root_cause(self):
        first = self.write("a.json", {"findings": [finding()]})
        second = self.write(
            "b.json",
            {"findings": [finding(id="B-001", title="same root cause")]},
        )
        result = self.run_validator(first, second, "--merge")
        self.assertEqual(result.returncode, 0, result.stderr)
        merged = json.loads(result.stdout)
        self.assertEqual(len(merged["findings"]), 1)
        self.assertEqual(merged["findings"][0]["corroborated_by"], ["B-001"])

    def test_check_paths(self):
        path = self.write("a.json", {"findings": [finding()]})
        repo = self.dir / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(
            ["git", "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-q",
             "--allow-empty", "-m", "init"],
            cwd=repo,
            check=True,
        )
        result = self.run_validator(path, "--check-paths", "--repo", repo, "--ref", "HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not exist", result.stderr)

    def test_refuses_symlink_input(self):
        real = self.write("real.json", {"findings": [finding()]})
        link = self.dir / "link.json"
        link.symlink_to(real)
        result = self.run_validator(link)
        self.assertEqual(result.returncode, 2)
        self.assertIn("symlink", result.stderr)
        with self.assertRaises(ValueError):
            safe_read_text(link)


if __name__ == "__main__":
    unittest.main()
