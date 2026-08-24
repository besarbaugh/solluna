# SolLuna Next-Steps Planner Handoff

> **For planner agents:** Read this handoff together with `docs/superpowers/plans/2026-08-23-solluna-durable-supervisor.md` and `docs/operations.md`. Treat all live scheduler, credential, Hyper-V, activation, browser, and cutover actions as gated operations; do not infer permission from this document alone.

**Current objective:** Determine the safest, smallest sequence of next steps from the completed local SolLuna 0.2.1 supervisor implementation toward the remaining disposable recovery drill, scheduler validation, and separately scoped `agent-vm-ops` pilot.

## Completed local work

- Version is 0.2.1 in `pyproject.toml`, `src/solluna/__init__.py`, and `README.md`.
- Queue metadata supports repeatable approval gates:
  - `credential-bootstrap`
  - `product-key`
  - `production-cutover`
  - `rollback`
- `enqueue` accepts `--approve-gate` repeatedly and requires `--approval-reason` when gates are present.
- Approval consumption is recorded against the queued handoff SHA-256 in each run.
- Review evidence includes baseline HEAD, final HEAD, commit range, clean-tree status, combined change statistics, pending commit hashes, and accepted commit hashes.
- A changed HEAD disables mechanical Luna retry.
- Accepted/complete Sol reviews persist newly observed commit hashes.
- Dashboard output reports commit and tree evidence.
- Tests cover committed Luna progress, approval metadata, and CLI approval validation.

## Fresh verification evidence

Run from `C:\Users\besar\workspaces\solluna`:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m compileall -q src
git diff --check
```

Observed result at handoff time: `68 passed`, compileall succeeded, and diff check produced no errors. A 0.2.1 wheel was built with `uv build --wheel --out-dir .wheelhouse` and installed non-editably into `.venv`.

## Important gaps

1. No disposable real-model commit smoke was run. The existing tests use fake runners; a planner must define an isolated fixture and a credential-safe model execution procedure before attempting it.
2. No stale-process recovery drill was run against a cloned completed runtime. The required acceptance condition is `RECOVERING → SOL_REVIEW`, one fresh read-only Sol call, no Luna launch/retry, unchanged HEAD and sibling hash, and no active worker.
3. The scheduler installer was only preview-tested. It was not applied or manually triggered. The exact task is `SolLuna Recovery`; it must run the installed `.venv\Scripts\python.exe -m solluna recover --all --once` with current-user limited execution, logon/hourly triggers, `IgnoreNew`, `StartWhenAvailable`, three five-minute retries, and a 5h30 limit.
4. The requested `%LOCALAPPDATA%\SolLuna\projects\contents-claim` archive was not performed. If it exists, inventory and hash it first, then move it intact under `%LOCALAPPDATA%\SolLuna\archive\legacy-bootstrap\contents-claim-<UTC>`. Delete nothing.
5. No `agent-vm-ops` implementation or live Hyper-V pilot exists in this repository. The planner should first locate the authoritative agent-vm project/tooling and split that work into its own plan. Do not simulate completion by changing SolLuna tests or state.
6. No local release commits were created by the previous implementation pass. If release history is required, create two reviewed local commits with the requested messages only after deciding how to split the already mixed diff safely.

## Recommended planning sequence

### Phase A: close the SolLuna-only gates

- Inspect current runtime roots, registered projects, Hyper-V availability, and whether the exact contents-claim directory exists. Read-only checks first.
- Create a disposable isolated Git fixture containing a deliberately failing test and an immutable sibling repository. Keep all fixture paths outside the product repository.
- Define the real-model smoke contract, model/account authorization, token budget, and artifact retention before launching any model.
- Run the commit smoke and record: Luna result, test output, exactly one new commit, checkpoint validity, clean tree, fresh Sol acceptance, and accepted hash.
- Clone the completed runtime, inject stale `LUNA_RUNNING` state with a nonexistent PID atomically, run installed `recover --all --once`, and verify the recovery acceptance criteria above.
- Hash/inventory and archive legacy `contents-claim` state only if present and only after confirming the target archive path.
- Preview the scheduler, then request/confirm the explicit apply gate. After applying, manually trigger it with an empty projects directory and verify `LastTaskResult=0` and `Ready`. On failure, uninstall only `SolLuna Recovery`.

### Phase B: plan `agent-vm-ops` independently

Before any external operation, produce a separate implementation plan covering:

- project registration and read-only sibling roots;
- transactional state and idempotent recovery;
- official Microsoft media acquisition and signature/hash verification;
- encrypted backup/export and rollback artifacts;
- Generation 2/vTPM/Secure Boot/BitLocker provisioning;
- guest bootstrap, SSH policy, browser broker, CUA/CDP tunnels, and leases;
- validation JSON plus detached HMAC;
- activation handoff and secret migration constraints;
- browser profile confirmation requiring user sign-in/2FA;
- production cutover and automatic rollback;
- maintenance and pressure hysteresis;
- Pester coverage and `-WhatIf` coverage for every mutating command.

The plan must identify the exact scripts, project roots, identities, ports, MAC/IP values, backup paths, and rollback checkpoints from the live environment rather than guessing them.

## Non-negotiable safety constraints

- Never push, purchase, disclose the product key, or modify `kindling` or `curbscout`.
- Keep payment, 2FA, destructive deletion, VM deletion, and credential handling outside Luna delegation.
- Use only official Microsoft media; pause if human download interaction is required.
- Do not delete the legacy VM or encrypted export; retain both for at least seven days after a successful cutover.
- Stop progression on any failed recovery, scheduler, encryption, activation, validation, or rollback gate.
- Every accepted code cycle must be one tested commit, reviewed by fresh Sol, linear from the original HEAD, and leave a clean tree.

## Planner deliverable

Return a two-part plan:

1. A command-level SolLuna recovery/scheduler runbook with explicit preconditions, expected outputs, stop conditions, and rollback for each step.
2. A separate `agent-vm-ops` implementation and live-pilot plan that names the authoritative files/tools, test gates, required human approvals, and the exact point where execution must pause for user input.

Do not claim the overall task is complete until both plans have executable evidence and every live gate has passed.
