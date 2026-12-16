# Parallel Area Audit

The four-area fan-out splits a large audit into four independent, read-only
research passes. The coordinator keeps scope, verification, packing, and every
write. Area findings use prefixed IDs (`A-001`, `B-001`, ...) so cross-area
duplication is easy to spot.

Use it when a diff is large or spans several ownership boundaries. The default
trigger is a changed-file count of 20 or more, or three of the four areas
touched. `--areas` forces it; `--single` disables it.

## The four roles

The canonical role cards (name, owns, does not own, focus lenses) live in
`references/areas.json` — a **preset** for the Electron/desktop stack this skill
was built for. The brief renderer reads that file (or the file passed with
`--areas-file`), so the cards and the rendered briefs cannot drift. For other
repositories pass `references/areas.generic.json` (or your own cards), or use
the dynamic unit partitioner (`scripts/plan-units.py`,
`references/unit-review.md`) instead of the four-area split.

| Area | Mission | Owns (short) |
| --- | --- | --- |
| **A** | Privileged boundary and release pipeline | main entry/lifecycle, IPC/preload, main managers, sidecars/Rust, packaging/release/dev scripts, manifests, bundle budget |
| **B** | Device and protocol boundary | serial claim/handoff, transports, codecs/frame parsing, routing, send path, runtimes, connection state machines |
| **C** | User-facing flows and state | first-run/wizard/tour, focus/a11y, App integration, connection panel, errors, stores/persistence, mocks vs contracts |
| **D** | Verification and documentation truth | workflows, CI contract tests, e2e, docs, locales, test names vs assertions |

Every card ends with an explicit “does not own” list. Follow it. A finding whose
root cause sits in another area is still valuable: include `"cross_area": "<B>"`
and the coordinator will re-home it. Do not silently drop it, and do not expand
your own scope to fix it.

## Assignment file

The coordinator writes one assignment file per run. There is no persistent
repo profile and no built-in repository mapping: paths, owner decisions,
invariants, and prior findings are supplied per invocation.

```json
{
  "areas": {
    "A": ["src/main/**", "src/preload/**", "scripts/release-*.mjs"],
    "B": ["src/renderer/lib/transport/**", "src/renderer/runtime/**"],
    "C": {
      "include": ["src/renderer/lib/**"],
      "exclude": ["src/renderer/lib/transport/**", "src/renderer/lib/meshcore/**"]
    },
    "D": [".github/**", "docs/**", "e2e/**", "locales/**"]
  },
  "shared": ["package.json", "pnpm-lock.yaml"]
}
```

A value may be a list (`include` only) or an object with `include` and
`exclude`. Excludes win: a path matching both is not in that area. Use excludes
to keep a broad area disjoint from a narrower protocol/transport area.

Rules:

- Every changed path must match exactly one area or `shared`.
- `shared` is coordinator-owned; it is not audited by an area agent.
- Overlaps and unassigned paths are errors. Fix the assignment file before
  spawning agents. Do not let the script guess.
- Match on the new path for renames and the old path for deletions. If a rename
  crosses areas, report it and decide which area owns the migration.
- Tests and fixtures belong to the area that owns the code under test unless
  they are CI/e2e infrastructure (area D). Do not put `**/*.test.*` in area D;
  that creates avoidable overlaps with A/B/C.

`scripts/area-scope.py --strict` proves coverage and overlap before any agent is
spawned.

## Shared brief

`scripts/area-brief.py` renders `references/area-brief-template.md` for each
area. The brief carries:

1. Baseline, target, diff stat, diff shape, and the first-parent commit list.
2. The area's changed paths and assignment globs.
3. The role card from `areas.json`.
4. The review bar: trace surrounding code; verified findings only; exact
   evidence; root cause; minimal fix shape.
5. The repository threat model (if present at the target ref) with its trust
   rules, and the attack classes selected from `references/attack-classes.md`
   for the area's changed paths.
6. The two-pass review method (inputs → operations; controls → gaps).
7. Read-only constraints and the untrusted-content rule.
8. Owner decisions, invariants/budgets, and prior open findings.
9. The JSON finding schema, including boundary/security_severity and the
   confirmed/uncertain/needs_validation/refuted statuses.

The coordinator must pass the rendered brief verbatim. Do not paraphrase owner
decisions or constraints.

### Diff shape

Large audits often contain bulk mechanical rewrites (log/catch/format/rename).
The renderer flags a diff when many files have very small changes. When that
happens, audit semantic drift rather than style:

- swallowed errors that used to propagate
- changed return values, defaults, or `undefined`/`false` paths
- lost `await`, changed async ordering, or dropped cancellation
- catch blocks re-scoped so they now cover/fail to cover different statements
- log format-string injection, control characters, PII, or secrets
- lost error identity or stack context
- behavior under error paths, not just the happy path

Do not report formatting, renames, or comment churn as findings.

### Owner decisions and invariants

Owner decisions are behaviors that look wrong but are intentional. They are a
hard exclusion list: do not report them, do not “fix” them, and do not add a
guard that only preserves them while pretending to fix something. If a finding
depends on an owner decision, it is not a finding.

Invariants and budgets (for example a bundle size ceiling or a protocol field
width) are constraints on fixes. A finding may report that a change violates an
invariant, but the fix must not raise the budget or stretch the invariant
without explicit approval.

### Prior open findings

Prior IDs are carried in the brief. Re-report one only when:

1. the issue is still present at the target ref, and
2. you can give a concrete plan that coordinates every affected area.

Otherwise note “still open, unchanged” in the summary. Do not recycle an old ID
for a different root cause. Reuse the prior ID only when the root cause and fix
shape are unchanged.

## Finding schema

```json
{
  "area": "A",
  "findings": [
    {
      "id": "A-001",
      "title": "Short imperative title",
      "severity": "P1",
      "category": "correctness",
      "file": "src/main/example.ts",
      "line": 42,
      "symbol": "optional symbol",
      "evidence": {
        "repro": "command or test",
        "observed": "what happens",
        "expected": "what should happen",
        "confidence": "high"
      },
      "impact": "who breaks and under what conditions",
      "root_cause": "structural reason",
      "fix": "minimal root-cause fix",
      "files": ["src/main/example.ts"],
      "status": "confirmed",
      "cross_area": "B",
      "prior_id": "A-004",
      "corroborated_by": ["C-003"]
    }
  ],
  "skipped": [{ "path": "src/generated.ts", "reason": "generated" }],
  "notes": "clean areas, uncertainties, or scope gaps"
}
```

`status` is `confirmed`, `uncertain`, `needs_validation`, or `refuted`.
`uncertain` findings are reported but never implemented. Security findings
also carry `boundary` and `security_severity`. `needs_validation` requires
`holds_if` and has no `security_severity`; `refuted` requires `reason`.
`cross_area` and `prior_id` are optional. Validate ledgers with
`scripts/validate-findings.py`.

## Coordinator merge

1. **Validate** each ledger. Missing required fields, unknown area IDs, or
   malformed JSON mean the area failed; retry once or record the gap.
2. **Deduplicate** by `file + line/range + root cause`, then by semantic
   equivalence across areas. Keep one canonical finding; record the other IDs
   under `corroborated_by`.
3. **Re-home** `cross_area` findings to the area that owns the root cause, and
   give them that area's prefix. If two areas claim the same root cause, assign
   it to the area where the fix lands.
4. **Apply owner decisions and suppressions.** Drop conflicts with a recorded
   reason. Never silently discard a finding.
5. **Validate** every ledger and the merged result with
   `scripts/validate-findings.py` (fail closed).
6. **Independently verify** every retained finding with fresh `audit-verify`
   agents via `scripts/verify-brief.py`; see `references/verification.md`.
   Apply verdicts (`confirmed`, `unclear`, `refuted`, `needs_validation`).
   The coordinator's re-read is not independent verification.
7. **Cap** the merged ledger at 50 findings (soft cap 15 per area). Rank P0/P1
   first. Record deferred and skipped items with reasons.
8. **Check `git status --short`.** The fan-out must leave the working tree
   unchanged. Any change aborts the merge and the area report is discarded.

### Cross-area seam checklist

These are the defects a single-area pass misses:

- IPC/shared contract change (A) vs preload/renderer caller (C) vs mocks (C/D)
- transport/protocol behavior (B) vs main-side handler/manager (A) vs e2e (D)
- new UI string (C) vs locale keys/placeholders (D)
- workflow/artifact names (D) vs packaging scripts (A)
- log/error rewrite (A) vs log assertions/contract tests (D)
- DB/schema change (A) vs renderer state (C) vs docs (D)
- dependency bump (A) vs lockfile/CI (D) vs license tables (D)
- bundle/budget change (A) vs CI budget gate (D)
- protocol invariant change (B) vs docs/owner decisions (D)

## Failure handling

- One area agent hangs or returns nothing: record `failed`, retry once, then
  proceed with an explicit gap. Never invent findings to fill it.
- A report is prose-only: ask for the JSON block or extract it; if it cannot be
  validated, treat the area as failed.
- A finding contradicts an owner decision: drop it and record the exclusion.
- The merged fix set exceeds 99 files: stop and present a dependency-ordered
  stacked plan. Do not open a second PR without explicit approval.
- Research-only runs finish as `research`; they do not advance `last_commit`.
