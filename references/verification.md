# Independent Verification

A finding produced by a reviewer is a lead until a different agent tries to
disprove it. Same-context re-checking by the coordinator is not independent
verification. Run this step after merging area/unit findings and before any
fix plan, worktree, or PR.

## Verifier setup

1. Validate the merged ledger with `scripts/validate-findings.py`.
2. Render verifier briefs in batches of at most 10 findings:

   ```sh
   python3 <skill-dir>/scripts/verify-brief.py <merged-findings.json> \
     --repo <repo_root> --target <target-sha> --max-per-agent 10 \
     --out <run-dir>/verify
   ```

3. Launch one `audit-verify` subagent per batch in a single batch (read-only
   agent; never substitute a writable agent). Each verifier starts with fresh
   context and only sees its brief.
4. Parse each returned JSON block. Missing IDs, malformed JSON, or unknown
   verdicts mean that batch failed: retry once, then record the gap.
5. Apply verdicts to the merged ledger:
   - `confirmed` — keep the finding; adopt any corrected `security_severity`.
   - `unclear` — keep, marked `second_check: unclear` and low confidence;
     never implemented in the same pass.
   - `refuted` — set `status: refuted`, record the verifier's `reason`, keep it
     in the report's **Refuted** section so the user can check the checker.
   - `needs_validation` — set `status: needs_validation`, record `holds_if`,
     remove `security_severity`, and list it under **Facts for owners**.
   - `primitive: true` — record `primitive: true`; it stays a real weakness
     but is not a standalone vulnerability. Chain two or more primitives when
     they combine into an attack path.
6. Re-run `validate-findings.py` on the final ledger. Only validated ledgers
   proceed to Phase 4.

## Verdict standard

- **confirmed**: an independent reader re-opened the cited lines, walked the
  exact execution path or ran the safe repro, and the impact holds under the
  stated preconditions.
- **unclear**: source is insufficient to decide and the gap is not one simple
  outside fact. Reported, never implemented.
- **refuted**: a guard, caller, type, unreachable precondition, or wrong
  reading disproves the claim. Record why, concisely.
- **needs_validation**: one exact fact outside the repository (deployment
  configuration, proxy behavior, provider setting, another repo) decides it.
  Name the fact in `holds_if`; no security severity.

## Severity calibration

- **critical** — unauthenticated actor gains code execution, full data-store
  access, or takeover of arbitrary accounts.
- **high** — actor fully defeats an explicit security control with real
  consequences (auth bypass, cross-tenant read/write, stored script execution
  affecting other users, authenticated code execution, unauthenticated remote
  stop of a shared service).
- **medium** — real boundary violation with limited blast radius, uncommon
  preconditions, or consequences confined to a narrow resource set.
- **low** — disclosure of non-secret internals, or minimal effect requiring
  sustained effort.
- **informational** — confirmed but minimal-impact observation, useful mainly
  as a prerequisite inside a larger finding.

Severity requires demonstrated impact; overall severity cannot exceed the
impact the evidence shows. Defense-in-depth gaps whose outer layer blocks the
attack are hardening notes under `notes`, not vulnerabilities.

## Coverage reality

One reviewer pass finds roughly half of what repeated passes find together.
For high-stakes code, add a second pass (see SKILL.md `--second-pass`) or run
the audit twice and merge with `validate-findings.py --merge`. Never claim a
single pass exhausts the target.
