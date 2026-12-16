#!/usr/bin/env python3
"""Tests for state.py. Run: python3 -m unittest discover -s scripts/tests"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STATE = Path(__file__).resolve().parents[1] / "state.py"


class StateTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tempdir.name) / "audit.json"
        self.env = {**os.environ, "OPENCODE_AUDIT_STATE": str(self.state_path)}

    def tearDown(self):
        self.tempdir.cleanup()

    def run_state(self, *args, check=True):
        result = subprocess.run(
            [sys.executable, str(STATE), *args],
            capture_output=True,
            text=True,
            env=self.env,
        )
        if check and result.returncode != 0:
            raise AssertionError(
                f"state.py {' '.join(args)} failed ({result.returncode}): {result.stderr}"
            )
        return result

    def load(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def test_unknown_repo_is_empty(self):
        self.assertEqual(json.loads(self.run_state("get", "repo").stdout), {})

    def test_begin_add_pr_finish(self):
        run_id = self.run_state(
            "begin",
            "repo",
            "--mode",
            "incremental",
            "--audited-ref",
            "abc123",
            "--base-branch",
            "main",
            "--repo-root",
            "/tmp/repo",
            "--remote",
            "origin",
        ).stdout.strip()
        self.assertTrue(run_id)

        self.run_state(
            "add-pr",
            "repo",
            "--run-id",
            run_id,
            "--url",
            "https://example.com/pr/1",
            "--number",
            "1",
            "--head",
            "audit/x",
            "--base",
            "main",
            "--files",
            "42",
        )
        self.run_state(
            "defer",
            "repo",
            "--run-id",
            run_id,
            "--finding-id",
            "F-1",
            "--file",
            "src/a.ts",
            "--line",
            "10",
            "--reason",
            "needs a repro",
        )
        self.run_state(
            "finish",
            "repo",
            "--run-id",
            run_id,
            "--status",
            "completed",
            "--findings-total",
            "2",
            "--findings-fixed",
            "1",
            "--findings-deferred",
            "1",
        )

        data = self.load()
        repo = data["repos"]["repo"]
        self.assertEqual(repo["last_commit"], "abc123")
        run = repo["runs"][0]
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["prs"][0]["files"], 42)
        self.assertEqual(run["deferred_findings"][0]["id"], "F-1")

    def test_last_completed_run(self):
        first = self.run_state(
            "begin", "repo", "--mode", "incremental", "--audited-ref", "old"
        ).stdout.strip()
        self.run_state("finish", "repo", "--run-id", first, "--status", "completed")
        second = self.run_state(
            "begin", "repo", "--mode", "incremental", "--audited-ref", "new"
        ).stdout.strip()
        self.run_state("finish", "repo", "--run-id", second, "--status", "partial")
        completed = json.loads(
            self.run_state("last", "repo", "--completed").stdout
        )
        self.assertEqual(completed["id"], first)
        latest = json.loads(self.run_state("last", "repo").stdout)
        self.assertEqual(latest["id"], second)

    def test_partial_does_not_advance_last_commit(self):
        first = self.run_state(
            "begin",
            "repo",
            "--mode",
            "incremental",
            "--audited-ref",
            "old",
        ).stdout.strip()
        self.run_state(
            "finish",
            "repo",
            "--run-id",
            first,
            "--status",
            "completed",
        )
        second = self.run_state(
            "begin",
            "repo",
            "--mode",
            "incremental",
            "--audited-ref",
            "new",
        ).stdout.strip()
        self.run_state(
            "finish",
            "repo",
            "--run-id",
            second,
            "--status",
            "partial",
        )
        repo = self.load()["repos"]["repo"]
        self.assertEqual(repo["last_commit"], "old")
        self.assertEqual(repo["last_run_id"], second)

    def test_research_does_not_advance_last_commit(self):
        first = self.run_state(
            "begin",
            "repo",
            "--mode",
            "incremental",
            "--audited-ref",
            "old",
        ).stdout.strip()
        self.run_state(
            "finish",
            "repo",
            "--run-id",
            first,
            "--status",
            "completed",
        )
        research = self.run_state(
            "begin",
            "repo",
            "--mode",
            "incremental",
            "--audited-ref",
            "new",
        ).stdout.strip()
        self.run_state(
            "finish",
            "repo",
            "--run-id",
            research,
            "--status",
            "research",
            "--findings-total",
            "3",
            "--findings-reported",
            "3",
            "--areas-json",
            '{"A":{"status":"completed","findings":2},'
            '"B":{"status":"completed","findings":1}}',
        )
        repo = self.load()["repos"]["repo"]
        self.assertEqual(repo["last_commit"], "old")
        self.assertEqual(repo["last_run_id"], research)
        run = repo["runs"][-1]
        self.assertEqual(run["status"], "research")
        self.assertEqual(run["findings"]["reported"], 3)
        self.assertEqual(run["areas"]["A"]["findings"], 2)
        completed = json.loads(
            self.run_state("last", "repo", "--completed").stdout
        )
        self.assertEqual(completed["id"], first)

    def test_invalid_areas_json_is_rejected(self):
        run_id = self.run_state(
            "begin", "repo", "--mode", "incremental", "--audited-ref", "a"
        ).stdout.strip()
        result = self.run_state(
            "finish",
            "repo",
            "--run-id",
            run_id,
            "--status",
            "research",
            "--areas-json",
            "not json",
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid --areas-json", result.stderr)
        # The run must not be half-finished.
        repo = self.load()["repos"]["repo"]
        self.assertEqual(repo["runs"][0]["status"], "in_progress")

    def test_suppress_replaces_by_fingerprint(self):
        self.run_state(
            "suppress",
            "repo",
            "--fingerprint",
            "fp1",
            "--reason",
            "first",
        )
        self.run_state(
            "suppress",
            "repo",
            "--fingerprint",
            "fp1",
            "--reason",
            "second",
        )
        suppressions = self.load()["repos"]["repo"]["suppressions"]
        self.assertEqual(len(suppressions), 1)
        self.assertEqual(suppressions[0]["reason"], "second")

    def test_legacy_migration(self):
        legacy = {
            "/repo": {
                "last_commit": "deadbeef",
                "timestamp": "2026-01-01T00:00:00Z",
                "mode": "full",
                "prs_created": ["https://example.com/pr/9"],
            }
        }
        self.state_path.write_text(json.dumps(legacy), encoding="utf-8")
        repo = json.loads(self.run_state("get", "/repo").stdout)
        self.assertEqual(repo["last_commit"], "deadbeef")
        self.assertEqual(repo["runs"][0]["audited_ref"], "deadbeef")
        self.assertEqual(repo["runs"][0]["prs"][0]["url"], "https://example.com/pr/9")

    def test_corrupt_state_is_quarantined(self):
        self.state_path.write_text("not json", encoding="utf-8")
        result = self.run_state("get", "repo")
        self.assertEqual(json.loads(result.stdout), {})
        corrupt = list(self.state_path.parent.glob("audit.json.corrupt-*"))
        self.assertEqual(len(corrupt), 1)
        self.assertEqual(
            json.loads(self.state_path.read_text(encoding="utf-8")),
            {"schema_version": 1, "repos": {}},
        )

    def test_concurrent_begins_are_serialized(self):
        processes = [
            subprocess.Popen(
                [
                    sys.executable,
                    str(STATE),
                    "begin",
                    "repo",
                    "--mode",
                    "full",
                    "--audited-ref",
                    f"ref-{index}",
                    "--run-id",
                    f"run-{index}",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=self.env,
            )
            for index in range(4)
        ]
        for process in processes:
            process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0)
        runs = self.load()["repos"]["repo"]["runs"]
        self.assertEqual(sorted(run["id"] for run in runs), [f"run-{i}" for i in range(4)])

    def test_duplicate_run_id_is_rejected(self):
        self.run_state(
            "begin",
            "repo",
            "--mode",
            "full",
            "--audited-ref",
            "a",
            "--run-id",
            "same",
        )
        result = self.run_state(
            "begin",
            "repo",
            "--mode",
            "full",
            "--audited-ref",
            "b",
            "--run-id",
            "same",
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tempdir.name) / "audit.json"
        self.env = {**os.environ, "OPENCODE_AUDIT_STATE": str(self.state_path)}
        self.repo = Path(self.tempdir.name) / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        subprocess.run(
            ["git", "-c", "user.email=a@b", "-c", "user.name=t", "config",
             "user.email", "a@b"],
            cwd=self.repo,
            check=True,
        )
        subprocess.run(
            ["git", "-c", "user.email=a@b", "-c", "user.name=t", "config",
             "user.name", "t"],
            cwd=self.repo,
            check=True,
        )
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        (self.repo / "b.txt").write_text("b\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo, check=True)
        subprocess.run(
            ["git", "commit", "-qm", "one"], cwd=self.repo, check=True
        )
        self.first = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True,
            text=True, check=True,
        ).stdout.strip()

    def tearDown(self):
        self.tempdir.cleanup()

    def run_state(self, *args):
        result = subprocess.run(
            [sys.executable, str(STATE), *args],
            capture_output=True,
            text=True,
            env=self.env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_snapshot_and_changed(self):
        self.run_state("snapshot", "repo", "--repo", str(self.repo), "--ref", self.first)
        (self.repo / "a.txt").write_text("a2\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-qm", "two"], cwd=self.repo, check=True)
        changed = json.loads(
            self.run_state(
                "changed", "repo", "--repo", str(self.repo), "--ref", "HEAD"
            ).stdout
        )
        self.assertEqual(changed["changed"], ["a.txt"])
        self.assertEqual(changed["unchanged_count"], 1)

    def test_save_findings_carries_forward(self):
        run_id = self.run_state(
            "begin", "repo", "--mode", "incremental", "--audited-ref", self.first
        ).stdout.strip()
        ledger = Path(self.tempdir.name) / "findings.json"
        ledger.write_text(
            json.dumps({"findings": [{"id": "F-1", "file": "a.txt",
                                      "root_cause": "r", "status": "confirmed"}]}),
            encoding="utf-8",
        )
        self.run_state(
            "save-findings", "repo", "--run-id", run_id,
            "--findings", str(ledger),
        )
        repo = json.loads(self.run_state("get", "repo").stdout)
        self.assertEqual(repo["findings"][0]["id"], "F-1")
        self.assertEqual(len(repo["baseline_files"] if "baseline_files" in repo else []), 0)


if __name__ == "__main__":
    unittest.main()
