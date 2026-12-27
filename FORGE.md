# Jinja Forge · 1.0 preview

Run from a new project directory on Windows with Python 3.11+ on PATH. The offline demo uses only the Python standard library. No account or model download is needed.

```powershell
$forge = "C:\path\to\Jinja\forge.ps1"
& $forge demo-cut
& $forge status
& $forge resume
& $forge verify
'["  Blue   SKY  "]' | Set-Content -Encoding utf8 inputs.json
& $forge apply inputs.json
Get-Content forge-values.local.json
& $forge rollback
```

The first command intentionally exits 1 after the first checkpoint. An uninterrupted run uses `demo`. If PowerShell scripts are unavailable, use `python path/to/Jinja/forge.py demo`. Apply writes a new private output and refuses to overwrite existing values.

## Bring your own task

Use `/forge run plan.json` inside Jinja or `& $forge run plan.json`. Commands use the active folder. One run owns each folder. Use `/forge status`, `/forge resume`, `/forge verify`, and `/forge rollback` there. An explicit step effort overrides the current tab effort. The standalone default is medium. The launcher treats plan paths as data. It never interpolates task text into PowerShell.

```json
{"engine":"astra","steps":[{"work":"Return the input integer plus seven.","effort":"medium"}],
 "cases":[[3,10],[5,12],[7,14]],"hidden":[[-12,-5],[0,7]]}
```

Every row supplies an input and the expected result after each step. Use at least two distinct public and two unseen inputs for every step. Only the current step and visible pairs go to the worker. Design contracts with synthetic, non-sensitive data. The coordinator tests hidden inputs locally. The chain advances only after typed output equality. A returned mismatch permits two new implementations. Dispatch errors stop immediately. Review the cause before resume, which may incur another charge for unfinished work. Offline primitives are trim, normalize (casefold), uppercase, title, spaces and reverse. The native engine uses the existing Codex desktop profile. Astra uses a strict local Astra lane. Both require the DAG toolchain and isolated glue verification.

```mermaid
flowchart LR
    A[Plan and held-out cases] --> B[Local coordinator]
    B -->|One visible contract| C[Isolated worker]
    C --> D[RED / harness digest / GREEN]
    D --> E[Local glue and unseen cases]
    E -->|Pass| F[(SQLite checkpoint)]
    F -->|Next step| B
    F --> G[Cold verification]
    G --> H[Atomic artifact]
```

## Optional online setup

Keep Jinja, sse-dev-proxy and dag-packer in sibling folders or set SSE_PROXY_HOME and DAG_PACKER_HOME. Install Jinja/requirements.txt in the active Python environment. Install dag-packer/requirements.txt into dag-packer/.venv. Install the proxy from its folder with pip into sse-dev-proxy/.venv. Configure your own local routes, authentication and proxy config privately before enabling online work. WSL2 and bubblewrap are required for isolated glue on Windows. Use /doctor for discovery. It checks executable presence and proxy health, not credentials or end-to-end readiness. Do not change an existing Codex profile to try the demo.

## Privacy and recovery

The local SQLite journal under LOCALAPPDATA/JinjaForge contains the plan, fixtures, stage artifacts and original forge-result.json bytes. Keep that directory private. Use a disposable project and synthetic data. Exclude forge-result.json, plans, inputs and generated values from source control. Status gives stage index, status, elapsed milliseconds and outcome code. No account material is needed in the plan. A run snapshots only forge-result.json. Rollback restores the original bytes or absence and leaves applied values and unrelated files alone. If the output has been edited, move the edits to a safe location and restore the verified bytes before rollback. The journal is local recovery state, not a defense against a malicious local account. Preserve the project and journal together if moving the workstation.

## Release notes and contribution

Preview adds sequential Forge contracts, a PowerShell coordinator, local verification, resume and rollback. The proxy adds SQLite reservations, optional operation deduplication for 24 hours, request IDs and bounded lane streaming. Use only one proxy version against a live ledger. Stop writes before migrating a ledger or restoring its JSON and SQLite files together.

Run `python -m unittest test_forge` from Jinja. Run `python benchmark.py` with pwsh installed to print offline measurements. Contributions should include a minimal synthetic regression, behavior before and after, and a rollback test. Report sensitive issues privately to the maintainer with reproduction steps and versions. Omit raw traffic, profiles, keys and project data. Distribution rights require owner review before publication. MIT is proposed for original code subject to dependency and contributor rights review.
