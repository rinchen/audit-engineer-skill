# Dependency Advisory Check (Optional)

This is the only step that may send data out, and it is off by default.

1. List locked dependencies offline:

   ```sh
   python3 <skill-dir>/scripts/scan-deps.py --repo <repo_root> --format json
   ```

   Supported lockfiles: `package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`
   (basic), `Cargo.lock`, `go.sum`, `requirements.txt`, `poetry.lock`.

2. Show the user the package count and ask explicit permission before
   contacting OSV (`https://api.osv.dev/v1/querybatch`). Only public package
   names and exact locked versions are sent.

   ```sh
   python3 <skill-dir>/scripts/scan-deps.py --repo <repo_root> --osv \
     --severity-min medium --format json
   ```

3. For each advisory, decide reachability from the code under audit:
   - Is the vulnerable function/feature actually used on a path reachable from
     untrusted input or a finding?
   - If the code never reaches it, record it as "not reachable" with the reason.
   - If reachable, file a finding with the advisory id, package@version, the
     call path, and the smallest effective fix (upgrade/patch/workaround). If a
     fix requires a dependency upgrade, stop and ask the user first.
4. Never auto-upgrade dependencies as part of the audit.
