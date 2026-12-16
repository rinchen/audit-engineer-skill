# Dynamic Unit Review

Use dynamic units when the repository does not match the four-area preset
(`references/areas.json`), or when you want simple, guaranteed coverage without
writing an assignment file. `plan-units.py` partitions the tracked (or changed)
files into deterministic units of about 12 files each, repo-agnostically.

## Partitioning

```sh
python3 <skill-dir>/scripts/plan-units.py \
  --repo <repo_root> [--baseline <sha>] --target <sha> \
  --unit-size 12 --out <run-dir>/units.json
```

The script applies the ignore set (vendored dirs, lockfiles, minified files,
secret files, binaries, fixtures, files over 100 KB, and `--max-files`).

If git tracks symlinks it exits 11 and lists them. Ask the user whether to pass
`--accept-symlinks` or `--skip-symlinks`; never choose silently.

## Reviewing units

- One read-only reviewer per unit, in parallel (use `audit-a` as a generic
  read-only area agent with an area-key override, or any read-only subagent
  allowed in the harness).
- Each unit brief must contain:
  - unit id, baseline/target, assigned file list;
  - repo guidance files;
  - the repository threat model (if present) with the trust rules;
  - attack classes selected by `select_attack_classes` for the unit's paths
    (`references/attack-classes.md`);
  - the two-pass review method (inputs → operations; controls → gaps);
  - owner decisions, constraints/budgets, and prior open findings;
  - the finding schema (including boundary/security_severity/status rules) and
    untrusted-repository-text rule.
- Reviewer IDs use the unit id prefix (e.g. `U001-001`), one JSON ledger per
  unit.
- After all units return: validate each ledger with
  `validate-findings.py`, merge with `validate-findings.py --merge <ledgers>`,
  deduplicate, and run independent verification (`references/verification.md`).

## Second pass for high-stakes code

One reviewer pass finds roughly half of what repeated passes find together.
For high-stakes code, either:

- re-review a third of the units (rank by open questions, low confidence, or
  highest-risk paths) with fresh reviewers and merge results before
  verification; or
- run the whole audit twice into different output directories and merge the
  two ledgers with `validate-findings.py --merge`.

Both are additive; the merged ledger keeps one finding per file + root cause and
records other IDs under `corroborated_by`. Never claim a single pass exhausts
the target.

## Extra passes (optional, in order)

After verification, add the passes that fit the target:

- **Variant search** — for each confirmed security finding of medium severity
  or above (up to 10), search for the same root cause elsewhere with
  `codegraph explore` / `ast-grep` (e.g. other call sites with the same
  missing guard) and file additional findings or note "no variants found".
- **History lens** — inspect recent commits that fixed security defects
  (`git log --grep` and history of the affected files) for incomplete fixes or
  the same root cause elsewhere.
- **Stated invariants** — take properties stated in docs/threat model and
  check whether every path enforces them.
- **Entry-point outlier pass** — map entry points/routes/handlers and their
  controls, group peers, and check outliers that lack a control their peers
  apply.
- **Lifecycle pass** — for code storing sessions, tokens, grants, codes,
  factors, or identity links: check expired/revoked/rebound states still
  accepted, races against expiry/revocation, and alternate paths skipping a
  check.
- **Dependency check** — optional, with user approval; see
  `references/dependency-check.md`.
