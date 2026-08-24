# SolLuna Operations

## Safety and ownership

SolLuna is the exclusive writer for a registered worktree while a project is active. Do not edit that repository concurrently, launch another automation writer, or manually repair its `.solluna/checkpoint.json`. Pause the project and let the active Luna stop and receive Sol review first.

The immutable handoff and project execution policy jointly define Luna's authority. Repository projects use `workspace-write`; external-operations projects may explicitly use `danger-full-access` for host, guest, browser, network, process, and filesystem work. Broad tool access never expands a handoff's scope. Credentials, product keys, payment, 2FA, production cutover, rollback, and destructive deletion remain human gates. External spending—including purchases, paid subscriptions, billable cloud resources, and financial commitments—is always forbidden. `BLOCKED` persists one human question and pauses; the supervisor never automatically unpauses after a safety blocker.

## Installation and release verification

From the clean SolLuna repository:

```powershell
uv build --wheel
uv venv --python 3.11.15 .venv
$wheel = (Get-ChildItem .\dist\solluna-0.2.0-*.whl | Select-Object -First 1).FullName
uv pip install --python .\.venv\Scripts\python.exe $wheel
.\.venv\Scripts\python.exe -c "import solluna; print(solluna.__version__)"
.\.venv\Scripts\solluna.exe --help
```

Do not use `pip install -e` for the installed verification. The stable entry point is:

```text
C:\Users\besar\workspaces\solluna\.venv\Scripts\solluna.exe
```

## Project configuration

Configuration is strict TOML schema version 1. Unknown keys, overlapping writable/read-only roots, a non-top-level or dirty registration worktree, an unignored checkpoint, inconsistent execution permissions, spending permission, alternate models, altered timing, nonpositive limits, and any lease list other than `30, 60, 90, 180, 240` fail closed. An external-operations project uses:

```toml
schema_version = 1

[project]
project_id = "example"
work_root = "C:\\Users\\name\\workspaces\\example"
read_only_roots = ["C:\\Users\\name\\workspaces\\reference"]
initial_status = "PAUSED"
external_writes_allowed = true
luna_sandbox = "danger-full-access"
web_search_enabled = true
spending_allowed = false
luna_model = "gpt-5.6-luna"
sol_model = "gpt-5.6-sol"
reasoning_effort = "high"
lease_options = [30, 60, 90, 180, 240]
hard_lease_minutes = 240
monitor_interval_seconds = 2
progress_sample_seconds = 600
stalled_progress_seconds = 1800
graceful_stop_seconds = 120
max_changed_files = 200
max_changed_bytes = 52428800
max_runs_per_day = 6
max_tokens_per_day = 1000000
max_tokens_per_run = 300000
checkpoint_path = ".solluna/checkpoint.json"
```

For a repository-only schema-v2 project, set `external_writes_allowed = false`, `luna_permission_profile = ":workspace"`, and choose whether read-only web search is needed. This lane supports a standard repository only: before launch, SolLuna grants Luna exactly the resolved `<work_root>/.git` directory and rejects a missing `.git`, a `.git` gitfile, symlink or reparse-point metadata, or any resolved Git metadata outside `work_root`. Linked worktrees are therefore unsupported in this lane; use a standard repository checkout. `:danger-full-access` and external writes must be enabled together. Sol always launches with a read-only filesystem sandbox; when web search is enabled, both roles may use it.

## Codex launch contract

Each non-interactive Sol or Luna run loads the installed Codex user configuration so existing authentication and native Windows sandbox provisioning/trust state remain available. SolLuna passes `--ignore-rules` so user and project exec-policy rules cannot silently change the role contract. Approval remains `never`, the native Windows sandbox remains `elevated`, and each role keeps its configured model, explicit filesystem sandbox, web-search setting, ephemeral session, structured output, and isolated working directory.

The Codex child receives a copy of the operator environment. Its `PATH` preserves all inherited entries except directories named `WindowsApps` (case-insensitive, at any path depth); on Windows, `%SystemRoot%\\System32\\WindowsPowerShell\\v1.0` is placed first so sandbox-launched PowerShell resolves to the built-in Windows PowerShell rather than a Microsoft Store shim. SolLuna does not modify the parent process environment.

Registration copies the config, immutable handoff, completion contract, handoff metadata/digest, and each probe manifest into the runtime directory. Optional approval grants on sequence 1 are bound to the project, root sequence, root handoff digest, named gates, and reason. It ends paused and makes no model call:

```powershell
solluna register --config .\project.toml --handoff .\handoff.md `
  --completion-contract .\completion-contract.json `
  --approve-gate credential-bootstrap --approve-gate rollback `
  --approval-reason "bounded pilot authorization"
solluna preflight example --json
solluna status example --json
```

Config replacement requires `--replace-config`, a paused project, and no active run.

The registered completion contract names a JSON artifact, its detached signature, and the required final JSON subset. `COMPLETE` requires both files, recorded SHA-256 values, a clean Git worktree, and passing focused/full verification. Review decisions are persisted as prepared transactions; restart recovery materializes the exact continuation and receipts before replacing state, then reconciles the single event and applied marker idempotently.

## Integrity-pinned evidence probes

Integrity-pinned probes remain controller-owned trusted evidence. Each probe fixes one exact PowerShell file, one exact argument vector, and a copied dependency manifest:

```toml
[[project.probes]]
name = "status"
script = "C:\\path\\probe.ps1"
arguments = ["status"]
manifest = "C:\\path\\status.manifest.json"
```

Manifest format:

```json
{"schema_version":1,"files":[{"path":"C:\\path\\probe.ps1","sha256":"64-lowercase-hex"}]}
```

Every dependency—including the script—must be listed. Before every role launch, SolLuna verifies the copied manifest digest and all live dependency hashes, then invokes `pwsh -NoProfile -NonInteractive -File` with only the registered arguments. The 30-second timeout and 64-KiB combined output cap are fixed. Dependency drift, manifest drift, an unapproved argument, nonzero exit, malformed UTF-8/JSON, or scalar JSON pauses before model execution. Sensitive-key fields are replaced with `[REDACTED]`; Luna receives only the sanitized result and its digest. In a `danger-full-access` project, Luna may separately execute external operations authorized by its handoff; those operations do not become integrity-pinned evidence merely because Luna ran them.

After accepted repository changes alter a probe dependency, pause, obtain human review, regenerate the manifest deliberately, and replace the registered config. Never edit the runtime manifest in place.

## Operator workflow

```powershell
solluna status example --json
solluna dashboard example
solluna unpause example --reason "Approved repository-only handoff"
solluna cycle example --once
solluna pause example --reason "Operator stop requested"
solluna recover example --once
solluna retry-review example --reason "Human approved one fresh Sol review"
solluna enqueue example .\next-handoff.md
```

Exit codes are `0` for success, `2` for a specifically requested project that remains paused/blocked, and `3` for an error. `recover --all --once` returns zero when every project is paused or complete and makes no model call for either state.

`retry-review` does not authorize another Luna. It moves a paused review latch into `RECOVERING`; the first role remains fresh read-only Sol. `unpause` requires a reason and refuses to clear a mandatory-review latch.

## Checkpoints and progress supervision

Luna atomically updates the ignored checkpoint after meaningful units:

```json
{
  "schema_version": 1,
  "run_id": "exact-controller-run-id",
  "sequence": 1,
  "timestamp_utc": "2026-08-23T12:00:00Z",
  "summary": "bounded summary",
  "artifacts": ["src/file.py"],
  "tests": [{"command": "pytest -q", "outcome": "passed"}],
  "next_step": "review"
}
```

The process is polled every two seconds and sampled every 600 seconds. A missing/invalid/non-monotonic final checkpoint, 1,800 seconds without checkpoint or Git progress, the same normalized error three times, unauthorized out-of-root paths in repository-only mode, more than 200 worktree files or 50 MiB, the run-token ceiling, or an explicit forbidden-effect warning stops Luna. SolLuna sends a graceful break, waits up to 120 seconds, revalidates PID/executable/creation time, then terminates descendants deepest-first. Sol review is mandatory afterward. In external-operations mode, SolLuna cannot mechanically inventory every host, guest, browser, or network effect; the handoff, Luna's checkpoint, controller events, and mandatory Sol review provide the supervisory boundary.

## Budgets and retry limits

Daily UTC budgets are six Luna starts and 1,000,000 observed tokens by default; the per-run ceiling is 300,000 tokens. Exhaustion pauses before another ordinary model launch. A launch may retry once only when no worktree change occurred. Sol output may be retried once when missing or malformed. Sol may direct one revision; a second revision pauses. Accepted continuation is immutable and waits for a later `cycle`.

## Durable state and recovery

Runtime files live below `%LOCALAPPDATA%\SolLuna`:

```text
events.jsonl
controller.lock\owner.json
projects\<id>\
  project.toml  registration.json  state.json  events.jsonl
  metrics.jsonl  dashboard.md  project.lock\owner.json
  probes\*.manifest.json
  queue\*.md  queue\*.meta.json
  runs\<run-id>\
    queued-handoff.md  handoff.md  *-decision-*.json
    luna-*\launch.json  luna-*\codex-events.jsonl
    luna-*\codex-stderr.log  luna-*\last-message.json
    luna-*\result.json
```

`state.json` uses same-directory temporary writes, flush, `fsync`, and atomic replacement. Event/metric files append one flushed JSON object per line. Locks are atomic directories; stale owners are renamed, never deleted, only after PID, executable, and process creation time fail identity validation.

After a reboot or stale PID, run `solluna recover PROJECT --once` or the all-project heartbeat. `LUNA_RUNNING`, sizing, ready, and recovering states move through `RECOVERING → SOL_REVIEW`; no recovery edge can launch Luna. Inspect `state.json`, `events.jsonl`, the run’s `launch.json`, `result.json`, stderr, events, decisions, and dashboard before clearing any human gate.

## Scheduled recovery

Preview is the default:

```powershell
pwsh -NoProfile -File .\scripts\install-scheduled-task.ps1
```

Installation requires contemporaneous authorization and `-Apply`:

```powershell
pwsh -NoProfile -File .\scripts\install-scheduled-task.ps1 -Apply
```

The exact task is `SolLuna Recovery`, current user with a limited token, `IgnoreNew`, `StartWhenAvailable`, at logon and hourly, three retries five minutes apart, and a 5h30 execution limit. It runs:

```text
.venv\Scripts\python.exe -m solluna recover --all --once
```

Removal is also preview-first and deletes only that exact task; it never deletes runtime state:

```powershell
pwsh -NoProfile -File .\scripts\uninstall-scheduled-task.ps1
pwsh -NoProfile -File .\scripts\uninstall-scheduled-task.ps1 -Apply
```
