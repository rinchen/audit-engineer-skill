# Audit State

State is global across repositories and lives at:

```text
~/.config/opencode/audit-history.json
```

Override with `OPENCODE_AUDIT_STATE`. The file is append-only with respect to
runs: never delete a prior run to “clean up.” Keep only deferred findings and
suppressions that are still relevant.

## Schema

```json
{
  "schema_version": 1,
  "repos": {
    "/absolute/repo/root": {
      "repo_root": "/absolute/repo/root",
      "remote": "origin",
      "base_branch": "main",
      "runs": [
        {
          "id": "20261126-143000-abc1234",
          "mode": "incremental",
          "audited_ref": "<sha>",
          "target_ref": "<sha>",
          "base_branch": "main",
          "started_at": "2026-11-26T14:30:00Z",
          "finished_at": "2026-11-26T14:42:10Z",
          "status": "completed",
          "findings": {
            "total": 12,
            "fixed": 9,
            "deferred": 3,
            "reported": 0
          },
          "areas": {
            "A": { "status": "completed", "findings": 4 },
            "B": { "status": "completed", "findings": 3 },
            "C": { "status": "completed", "findings": 3 },
            "D": { "status": "completed", "findings": 2 }
          },
          "prs": [
            {
              "url": "https://github.com/org/repo/pull/42",
              "number": 42,
              "head": "audit/20261126-143000-abc1234-part-1",
              "base": "main",
              "files": 87,
              "status": "open",
              "depends_on": [],
              "title": "audit: ...",
              "recorded_at": "2026-11-26T14:40:00Z"
            }
          ],
          "deferred_findings": [
            {
              "id": "F-003",
              "file": "src/x.ts",
              "line": 42,
              "severity": "P2",
              "reason": "needs a repro"
            }
          ]
        }
      ],
      "suppressions": [
        {
          "fingerprint": "<file + rule + snippet hash>",
          "reason": "intentional compatibility shim",
          "expires": "2026-12-31",
          "created_at": "2026-11-26T14:42:10Z"
        }
      ],
      "last_commit": "<sha>",
      "last_run_id": "20261126-143000-abc1234",
      "baseline_ref": "<reviewed sha>",
      "baseline_files": {
        "src/a.ts": "<git blob sha at baseline_ref>"
      },
      "findings": [
        { "id": "F-001", "file": "src/a.ts", "root_cause": "...", "status": "confirmed" }
      ]
    }
  }
}
```

`baseline_files` maps every git-tracked blob at the reviewed ref to its git
blob id (content hash). `findings` carries the latest merged ledger forward so
the next audit can avoid re-reporting unchanged findings in touched files.
Both are optional for older state files; `state.py` fills defaults on read.

### Status values

Run status: `in_progress`, `research`, `completed`, `partial`, `failed`.

PR status: `open`, `draft`, `failed`, `merged`, `closed`.

Only a `completed` run advances `last_commit`. A `research` run delivered
findings without fixing them, and a `partial` or `failed` run did not finish, so
all three leave the previous `last_commit` intact and the next incremental
audit retries the same range.

`findings.reported` counts research-only findings handed to the coordinator. It
is separate from `fixed` and `deferred`. `areas` is optional and records per-area
status for a fan-out run.

## Repository key

Key by the **main worktree**, not the current linked worktree:

```sh
git worktree list --porcelain | sed -n 's/^worktree //p' | head -n 1
```

Normalize with `pwd -P` / `realpath`. This prevents linked worktrees from
appearing as separate repositories.

## Commands

```sh
python3 state.py get <repo_key>
python3 state.py last <repo_key> --completed
python3 state.py begin <repo_key> --mode incremental|full \
  --audited-ref <sha> --target-ref <sha> --base-branch <name> \
  --repo-root <path> --remote origin
python3 state.py add-pr <repo_key> --run-id <id> --url <url> --number 42 \
  --head <branch> --base <base> --files 87 --status open \
  --depends-on <branch> --title "..."
python3 state.py defer <repo_key> --run-id <id> --finding-id F-003 \
  --file src/x.ts --line 42 --severity P2 --reason "needs a repro"
python3 state.py finish <repo_key> --run-id <id> --status completed \
  --findings-total 12 --findings-fixed 9 --findings-deferred 3
python3 state.py finish <repo_key> --run-id <id> --status research \
  --findings-total 8 --findings-reported 8 \
  --areas-json '{"A":{"status":"completed","findings":3}}'
python3 state.py suppress <repo_key> --fingerprint <fp> --reason "..." \
  --expires 2026-12-31
python3 state.py migrate
python3 state.py list
python3 state.py path
python3 state.py snapshot <repo_key> --repo <path> --ref <sha>
python3 state.py changed <repo_key> --repo <path> --ref <sha>
python3 state.py save-findings <repo_key> --run-id <id> --findings <ledger.json>
```

`begin` prints the generated run id. Pass that id to every later command.

## Migration

The legacy shape was a flat map:

```json
{
  "/repo": {
    "last_commit": "<sha>",
    "timestamp": "<iso>",
    "mode": "incremental",
    "prs_created": ["<url>"]
  }
}
```

`state.py` migrates this into a single completed run under `repos`. The current
file is `{}`, which initializes to `{"schema_version": 1, "repos": {}}`.

## Locking and atomic writes

- Every mutation takes an exclusive `fcntl.flock` on `audit-history.json.lock`.
- Writes go to a temp file in the same directory, are fsynced, and replaced
  with `os.replace`.
- The previous file is copied to `audit-history.json.bak`.
- Corrupt JSON is renamed to `audit-history.json.corrupt-<timestamp>` and a
  warning is printed; it is never silently discarded.
- Concurrent sessions are safe: each `begin`/`add-pr`/`finish` is a read-modify-
  write under the lock.

## Resume rules

- If a run is `in_progress` for the same `audited_ref`, resume it instead of
  starting a duplicate.
- If open PRs exist for the same bucket, update/skip rather than re-create.
- If `last_commit` is not an ancestor of the target, fall back to a full audit
  and say why.
- A `research` run is resumable from its per-area `areas` and
  `deferred_findings`; only `completed` moves the baseline.
- Record every failed bucket with its worktree path so a retry can inspect it.

## Suppression fingerprints

Use a stable fingerprint such as:

```text
sha256(file + ":" + rule_id + ":" + normalized_snippet)
```

Normalize whitespace before hashing. Suppressions are per repository. An
expired suppression is ignored; do not extend one without a new reason.
