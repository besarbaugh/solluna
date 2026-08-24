# SolLuna Supervisor

SolLuna 0.2.1 is a Windows-only durable supervisor for one bounded, fresh Luna implementation handoff followed by mandatory read-only Sol review. Deterministic Python—not either model—owns state, queues, budgets, process leases, integrity checks, recovery, commit evidence, and operator gates.

Projects register `PAUSED`. SolLuna never self-hosts its own development or resumes a model session. Each strict project configuration chooses Luna's `workspace-write` repository lane or an explicit `danger-full-access` external-operations lane and may enable web search. Sol stays filesystem `read-only` as product owner, architect, and mandatory reviewer. External spending is always forbidden.

## Install

Build a wheel, create the pinned environment, and install the wheel rather than using an editable import:

```powershell
uv build --wheel
uv venv --python 3.11.15 .venv
uv pip install --python .venv\Scripts\python.exe (Get-ChildItem dist\solluna-0.2.0-*.whl | Select-Object -First 1).FullName
.\.venv\Scripts\solluna.exe --help
```

The stable agent-facing entry point is `.venv\Scripts\solluna.exe`. Runtime state defaults to `%LOCALAPPDATA%\SolLuna`; repository work stays in the registered worktree.

## Lifecycle

```text
PAUSED → IDLE → SOL_SIZING → READY → LUNA_RUNNING → SOL_REVIEW
                                               ↘ RECOVERING ↗
```

Sol may complete, block, request the single permitted revision, or queue a bounded continuation for a later cycle. A cycle launches at most one handoff (plus one mechanical launch retry only if the worktree did not change). Every timeout, warning, missing process, nonzero exit, malformed result, forced stop, or reboot recovery passes through read-only Sol review before another Luna.

See [operations](docs/operations.md) for configuration, probe manifests, budgets, recovery, logs, scheduling, and human gates.
