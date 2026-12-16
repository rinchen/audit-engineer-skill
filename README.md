# Audit Engineer Skill

An evidence-backed code-audit skill for OpenCode (and other coding agents with
subagents). It finds defects with exact `file:line` evidence, independently
verifies them with a fresh read-only agent, and — only when asked with
`--fix` — implements fixes in isolated git worktrees and opens the fewest
possible PRs, hard-capped at **99 file changes per PR** to stay under the free
limits of open source/free reviewers like CodeRabbitAI.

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
  and emits stacked dependency-ordered buckets when needed. The 99-file cap
  comes from the free-tier file limit of many open source/free code reviewers
  such as CodeRabbitAI, so each PR stays within those free limits.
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

## Feature comparison

Comparison with [Cloudflare's `security-audit-skill`](https://github.com/cloudflare/security-audit-skill).
**As of 2026-12-16** (based on the upstream repository's `main` at that date).

| Feature | This skill (`audit-engineer-skill`) | Cloudflare `security-audit-skill` |
| --- | --- | --- |
| Primary purpose | Evidence-backed code audit (correctness, security, resources, maintainability) with optional fix/PR delivery | Security-focused vulnerability audit, diff review, and threat modeling |
| Operating modes | Report-only full/incremental audit (default), `--fix` implementation, single-agent diff review, threat-model draft | Guidance, threat-model draft, unit review (full/incremental), diff review, six-phase audit |
| Read-only reviewer fan-out | Four-area preset (`audit-a`–`audit-d`) or repo-agnostic dynamic units (~12 files, `plan-units.py`) | Unit review (~12 files per unit, parallel reviewers) and six-phase isolated hunters |
| Independent verification | Fresh `audit-verify` agents per ≤10 findings; `confirmed` / `unclear` / `refuted` / `needs_validation` verdicts | Second check of findings; six-phase fresh verifiers and independent record verification |
| Machine validation | `validate-findings.py` with fail-closed checks, `--merge`, `--check-paths`; no-symlink safe reads | `report-schema.json`, `validate-findings.cjs`, `validate-coverage-ledger.cjs`, `safe-open.cjs` |
| Threat model | Repo `THREAT-MODEL.md` as strong guidance with trust rules and high-severity exception; drafting procedure | Repo threat-model files across locations; drafting procedure; shared by all modes |
| Attack-class guidance | One selectable `attack-classes.md` keyed by path signals | Multiple domain companion files (web/auth, client-side, supply chain, data isolation, LLM, native, etc.) selected per unit |
| Two-pass review method | Yes (inputs → operations; controls → gaps) | Yes |
| Extra security passes | Variant search, history/invariant lenses, entry-point outlier, lifecycle passes documented as optional | Built-in lifecycle, dependency, dependency-parser, entry-point, variant, chain, history, stated-invariant passes |
| Coverage ledger / sandboxed reproduction | No coverage ledger; no OS-enforced reproduction sandbox (differs in scope) | `coverage-ledger.json` and OS-enforced sandbox with promotion procedure for reproduced findings |
| Incremental baseline | Git blob hashes per reviewed file, carried findings, `state.py changed`, designed for diff-review suppression | `baseline.json` content ids, incremental audit (`--stale-only`), diff-review baseline suppression |
| Finding statuses & severity | `confirmed` / `uncertain` / `needs_validation` / `refuted`; `P0`–`P2` acceptance priority plus calibrated `security_severity` on security findings | `confirmed` / `needs_validation` / `rejected`; calibrated severity only on confirmed findings; primitives and chains |
| Fix implementation & PR delivery | Scratch worktrees, optimal PR packing, hard 99-file cap, stacked PRs, confirmation gate, PR state tracking | Audit describes fixes; does not modify target source or open PRs |
| Diff review tooling | `diff-packet.py` builds single-agent packet; gate policy documented | `build-packet.cjs`, `gate.cjs`, SARIF / Code Quality output, GitLab CI and GitHub Actions examples |
| Dependency advisory check | `scan-deps.py`: offline lockfile listing; OSV query opt-in only | `deps/scan-deps.cjs`: OSV advisories, registry newer releases, reachability check (with approval) |
| Execution safety | Offline env vars, scratch-local HOME/caches, symlink policy, no-follow validators; no container kit | Container kit, OS-enforced sandbox, allowlisted environment, symlink policy, offline toolchain vars |
| Repeated-run coverage | `--second-pass` and ledger merge via `validate-findings.py --merge` | Ranked second unit pass, `final-report.cjs --also` merge, prior-run ledgers |
| Org context / framework defaults | Not implemented | `ORG-CONTEXT-TEMPLATE.md` + `org-context.cjs`, `FRAMEWORK-DEFAULTS.md` + `framework-defaults.cjs` |
| State / resume | Central locked append-only state (`~/.config/opencode/audit-history.json`) with runs, findings, baselines, PRs, suppressions | Per-run output directories, `baseline.json`, prior ledgers/findings; no central cross-repo state |
| Cost preflight | Coordinator prints mode/scope/agent count before spawning (no scripted estimator) | `advise.cjs` prints recommended steps, agent/hour estimates, warnings, and questions |
| Implementation/tooling | Python 3 stdlib scripts, OpenCode agents/symlinks, 81 `unittest` tests | Node.js ≥18 zero-dependency scripts, agent-neutral delegation docs, Node tests |
| License | MIT | MIT |

## License

MIT — see `LICENSE`.
