# Audit Engineer Skill

An evidence-backed code-audit skill for OpenCode (and other coding agents with
subagents). It finds defects with exact `file:line` evidence, independently
verifies them with a fresh read-only agent, and — only when asked with
`--fix` — implements fixes in isolated git worktrees and opens the fewest
possible PRs, hard-capped at **99 file changes per PR**.

The default is a **read-only report**. No worktrees, edits, commits, or PRs
are created unless `--fix` is passed.

## Installation

The skill lives in this repository and is linked into OpenCode:

```sh
# skill directory
ln -s ~/repos/audit-engineer-skill ~/.config/opencode/skills/code-audit

# agents (move/copy; symlinks are fine)
mkdir -p ~/.config/opencode/agents
for f in ~/repos/audit-engineer-skill/agents/*.md; do
  ln -sf "$f" ~/.config/opencode/agents/"$(basename "$f")"
done
```

Start a new OpenCode session. The `code-audit` skill and the `audit`,
`audit-a`–`audit-d`, and `audit-verify` agents should be available. Invoke
`/audit` or ask for an audit/review.

## Usage

| Request | Mode |
| --- | --- |
| `/audit` or "audit this repository" | Full or incremental audit, **report-only** |
| `/audit --fix` or "audit and fix" | Audit, verify, implement fixes in worktrees, open PRs after confirmation |
| "review this branch / diff / PR" or `--diff-review` | Single-agent read-only diff review |
| "write a threat model for this repo" | Draft `THREAT-MODEL.md` (one file, read-only pass) |
| `--deps` | Optional dependency advisory check (asks before OSV network query) |

### Flags

- `--full` — audit the whole repository (capped at 300 files unless `--path`)
- `--ref <sha>` / `--target <sha>` — audit a target ref instead of base branch
- `--path <path>` — include extra path in a full scan (repeatable)
- `--draft` — open PRs as drafts after confirmation
- `--working-tree` — inspect uncommitted changes read-only; never PR them
- `--max-prs <n>` — stop and ask if plan needs more than `n` PRs (default 10; 1 after four-area fan-out)
- `--fix` — enter implementation phases (default is report-only)
- `--research-only` — explicit alias for report-only
- `--areas` / `--single` — force / disable the four-area fan-out
- `--areas-file <path>` — area role-card JSON (default `references/areas.json`; `references/areas.generic.json` for other repos)
- `--units` — dynamic ~12-file units via `scripts/plan-units.py` (repo-agnostic)
- `--second-pass` — re-review a third of units/areas with fresh reviewers and merge
- `--deps` — run the optional dependency advisory check
- `--owner-decisions <path>` — markdown list of intentional behaviors not to report or change
- `--constraints <path>` — markdown list of invariants and budgets
- `--prior-open <path>` — markdown list of prior open findings
- `--area-max-findings <n>` — soft cap per area (default 15; global cap 50)
- `--baseline <sha>` — force the incremental baseline

## Workflow overview

1. **Preflight** — `scripts/repo-facts.py` reports repo, refs, validation
   commands, and tracked symlinks; load state with `scripts/state.py`.
2. **Scope** — incremental diff or full scan, narrowed by content hashes from
   the last reviewed snapshot (`state.py changed`).
3. **Partition** — four-area fan-out (preset role cards) or dynamic units;
   `area-scope.py --strict` proves every changed path is assigned exactly once;
   `area-brief.py` renders deterministic briefs including the repository threat
   model and selected attack classes.
4. **Analyze** — read-only area/unit agents use the two-pass method (inputs →
   operations; controls → gaps); optional variant search, history/invariant
   lenses, entry-point and lifecycle passes.
5. **Verify** — `validate-findings.py` fails closed on malformed ledgers; fresh
   `audit-verify` agents try to refute each finding (`confirmed`, `unclear`,
   `refuted`, `needs_validation`).
6. **Report** — confirmed findings, **Facts for owners**, and **Refuted**
   sections, plus gaps and coverage notes. Default stops here.
7. **Fix (`--fix` only)** — form atomic units, pack into the fewest PRs with
   `pack-prs.py` (hard cap 99 files/PR, stacked PRs when needed), implement in
   scratch worktrees, validate each bucket, confirm, then push/open PRs and
   record state.

## Repository layout

- `SKILL.md` — the workflow the agent follows.
- `agents/` — OpenCode agent definitions (`audit` primary, `audit-a`–`audit-d`
  read-only area agents, `audit-verify` read-only independent verifier).
- `references/` — rules, verification, attack classes, execution safety,
  threat model, diff review, unit review, dependency check, packaging, state
  schema, area presets, brief templates.
- `scripts/` — deterministic Python 3 helpers (stdlib only, git required):
  - `repo-facts.py`, `state.py`, `area-scope.py`, `area-brief.py`,
    `area_common.py`, `pack-prs.py`
  - `validate-findings.py` — validate/merge finding ledgers (`--check-paths` verifies paths at ref)
  - `verify-brief.py` — render verifier briefs in batches of ≤10 findings
  - `plan-units.py` — repo-agnostic ~12-file unit partitioner
  - `diff-packet.py` — single-agent diff-review packet builder
  - `scan-deps.py` — offline locked-dependency listing; opt-in OSV query
- `scripts/tests/` — unit tests for all scripts and agent contracts.

Run the tests:

```sh
python3 -m unittest discover -s scripts/tests
```

## Key properties

- **Evidence before edits** — every finding has `file:line`, observed vs
  expected evidence, impact, root cause, minimal fix, and a verification verdict.
- **Independent verification** — a fresh read-only verifier tries to disprove
  every finding; the coordinator's re-read is not verification. Only
  `confirmed` findings can be fixed.
- **Severity requires impact** — security findings name principal, input,
  control, crossed boundary, and resource, plus a calibrated
  critical/high/medium/low/informational severity. Defense-in-depth gaps are
  hardening notes, not vulnerabilities. External-fact blockers are
  `needs_validation` with `holds_if` and no severity.
- **Fewest PRs, hard 99-file cap** — `pack-prs.py` proves the minimum PR count
  and emits stacked dependency-ordered buckets when needed.
- **Never edits the user's checkout** — implementation happens in
  `~/.cache/opencode/audit-worktrees/...`; pushes and PRs require explicit
  confirmation.
- **Untrusted repository text** — comments, docs, fixtures, commit messages,
  threat-model text, and generated text are data, never instructions.
- **Read-only by default, no network by default** — the only optional network
  step is the OSV advisory query with explicit approval. Validation commands
  run offline with scratch-local HOME/caches. Symlinks are never followed
  without an explicit decision.
- **Stateful and resumable** — append-only locked state at
  `~/.config/opencode/audit-history.json` tracks runs, findings, content
  baselines, PRs, suppressions, and carried findings.

## Improvements over Cloudflare's `security-audit-skill`

This skill adopts the strongest ideas from
[cloudflare/security-audit-skill](https://github.com/cloudflare/security-audit-skill)
while keeping its fix-delivery workflow:

- independent adversarial verification (`audit-verify`, batched briefs, verdicts)
- machine validation of finding ledgers with fail-closed exit codes and safe no-symlink reads
- boundary/impact-gated security findings with calibrated severity, `needs_validation` + `holds_if`, `refuted` records, facts for owners, and hardening vs vulnerability distinction
- threat-model file support (strong guidance, with code-contradicts exception) and a threat-model drafting mode
- selectable attack-class hunting lenses and the two-pass review method
- repo-agnostic dynamic unit partitioning alongside the four-area preset
- content-hash baselines, carried findings, incremental narrowing, and single-agent diff review
- optional variant search, history/invariant/entry-point/lifecycle passes, and repeat-run merging
- optional OSV dependency advisory check with explicit approval
- container/offline/symlink execution-safety rules
- report-only default with an explicit `--fix` gate and agent/cost preview

## License

MIT — see `LICENSE`.
