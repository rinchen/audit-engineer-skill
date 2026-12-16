# PR Packaging

Two hard rules govern packaging:

1. **As few PRs as possible.** Pack unrelated findings together. PR grouping is
   not a thematic exercise.
2. **Never more than 99 file changes in one PR.** No override exists. A PR with
   100+ files is a failed run.

The skill uses `scripts/pack-prs.py` to prove the count and produce the buckets.
Do not hand-wave the packing.

Area prefixes are an ID namespace, not a PR boundary. A finding's area does not
decide which PR it lands in; file overlap and dependencies do. In a four-area
run, default to **one bundled PR**. If the packer needs more than one, stop and
present the dependency-ordered stack instead of silently opening a second PR.

## Definitions

- **Fix unit** — an atomic set of changes that must ship together (for example,
  an interface change and all callers, or a shared module and its tests). A unit
  is not a PR.
- **Cluster** — units merged because they share a file or have a dependency
  edge. Clusters are file-disjoint.
- **Item** — a cluster small enough to fit in one PR, or one part of a cluster
  that had to be split because it exceeded the cap.
- **`N`** — unique files across all items.
- **`L`** — `ceil(N / 99)`, the theoretical lower bound.
- **`K_min`** — the smallest feasible PR count. It can exceed `L` when atomic
  items cannot be packed without exceeding 99.

## What the packer does

`pack-prs.py`:

1. Validates units and merges any units that share a file or have a dependency.
2. Topologically orders the units inside each cluster.
3. Splits a cluster larger than 99 into ordered parts. Prefer pre-splitting
   large units into dependency layers before calling the packer.
4. Runs First-Fit Decreasing to get a valid upper bound.
5. If the FFD count is above `L`, runs an exact branch-and-bound search for
   `L, L+1, ...` until it finds a feasible packing or proves the FFD count
   minimal. The search is time-limited; on timeout it reports
   `optimal: false` rather than claiming a minimum it did not prove.
6. Emits buckets with `files`, `file_count`, `items`, `findings`,
   `depends_on`, and `base_strategy`.

Never accept the plan if any bucket has `file_count > 99`. Abort and re-plan.

## Minimum-count examples

- `N = 0` → 0 PRs.
- `N = 90` → 1 PR.
- `N = 100`, split 50 + 50 → 2 PRs (50 + 50 cannot share one 99-file PR).
- `N = 150`, three 50-file units → `L = 2`, but two 50-file units cannot fit in
  99 files, so `K_min = 3`.
- One 100-file unit → split 99 + 1, stacked, 2 PRs.
- `N = 200`, four 50-file units → `L = 3`, but each 99-file PR can hold at most
  one 50-file unit, so `K_min = 4`.

Report `K_min > L` as the true minimum, with the reason. Do not create a
100-file PR to chase `L`.

## Splitting a unit larger than 99

A single logical change can exceed 99 files. It cannot be one PR, so:

1. Split it into dependency-ordered layers using `codegraph` or the repo’s
   structure. Typical order: add compatibility surface → migrate callers →
   remove the old path.
2. Represent each layer as a unit with `depends_on` pointing at the previous
   layer, then re-run `pack-prs.py`. This gives the packer meaningful parts and
   a provable minimum.
3. If the layers cannot be separated, let the packer auto-split at file
   boundaries and open a **stacked** PR sequence. Treat the result as
   `optimal: false` unless `K_min == L`; state that intermediate PRs are not
   independently mergeable.

Each file belongs to exactly one part. Do not split a single file’s changes
across stacked parts unless there is no alternative; if you must, count that
file in both PRs and re-check the cap.

## Stacked PRs

- Part 1 is based on the audited base branch.
- Part N is based on part N-1’s branch.
- `base_strategy: "single"` means base the bucket on its one dependency.
- `base_strategy: "merge"` means create an integration branch from the base,
  merge all dependency branches in order, then base the bucket on the
  integration branch. This is needed when a bucket depends on two independent
  chains.
- After a base PR merges, retarget descendants to the base branch. If a base PR
  closes, close or re-plan descendants; never silently include a base that was
  not merged.
- Re-check `git diff --name-only --diff-filter=ACMRD <base>...HEAD | sort -u |
  wc -l` after every retarget or rebase.

## Worktrees

Never implement in the user’s checkout. Use:

```sh
git worktree add -b audit/<run-id>-scratch \
  ~/.cache/opencode/audit-worktrees/<repo-slug>/<run-id>/scratch \
  <audited-ref>
```

Implement and commit all units in the scratch worktree. Then create one
worktree per bucket from its base:

```sh
git worktree add -b audit/<run-id>-part-<i> \
  ~/.cache/opencode/audit-worktrees/<repo-slug>/<run-id>/part-<i> \
  <bucket-base>
```

Apply only that bucket’s files:

```sh
# modified or added files
git checkout <scratch-branch> -- path/to/file

# deleted files
git rm path/to/file
```

Never copy a file that belongs to another bucket. If a file appears in two
buckets, the packing is wrong; re-plan instead of resolving it by hand. For a
rename, checkout the new path from the scratch branch and `git rm` the old path;
a rename counts as one file change.

Clean up with `git worktree remove <path>` and `git worktree prune`. Do not use
`--force` without approval. Keep the worktree and report its path if a bucket
fails validation or push.

## Validation per bucket

Run, in order:

1. format check
2. lint
3. typecheck
4. build
5. targeted tests, then the broader relevant suite

Use the commands recorded at baseline. A bucket that fails validation does not
get a PR. A pre-existing failure is reported, not “fixed” as part of the audit.

Then verify:

```sh
git diff --name-only --diff-filter=ACMRD <base>...HEAD | sort -u | wc -l
git diff --check
git status --short
```

The count must be `<= 99`. `git status` must show only the bucket’s intended
files. Scan for secrets and generated artifacts.

## Branch and commit naming

- Branch: `audit/<YYYYMMDD-HHMMSS>-<shortsha>-part-<i>`
- Commit: follow the repo’s convention; otherwise
  `fix(audit): <root cause> (part i/K)`
- PR title: `audit: <summary> (part i/K)`
- Never add a `Co-authored-by:` trailer to an audit commit or PR body. If the
  repository strips such trailers, do not work around it.

## PR template

```markdown
## Root causes

- `F-001` — <root cause and evidence>
- `F-002` — ...

## Changes

- <structural change>

## Evidence

- `<command>` → <observed result>
- `<test>` → <result>

## Validation

- format: <command/result>
- lint: <command/result>
- typecheck: <command/result>
- build: <command/result>
- tests: <command/result>

## Risk and rollback

<behavioral risk, rollout notes, rollback>

## Stack

- depends on: <PR/branch or none>
- base strategy: base | single | merge

Files changed: **X / 99**

No `Co-authored-by:` trailers.
```

## Deduplication and resume

Before creating anything, search open `audit/*` branches and PRs. If an open PR
already covers the same bucket, update it or skip it. Record per-PR status in
the state file. A rerun should resume a partial run rather than open duplicates.

## Failure handling

- Validation fails → keep the worktree, record `failed`, do not open the PR.
- Push fails → record `failed`, keep the branch, report the exact error.
- PR creation fails → record `failed`, keep the branch, report the exact error.
- File count exceeds 99 after hooks or retargeting → close the PR, record
  `failed`, re-plan.
- A base PR closes → close or re-plan descendants.

Never report a partial run as completed.
