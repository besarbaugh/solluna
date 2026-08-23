# SolLuna Durable Supervisor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task-by-task. Track every checkbox. Do not launch the contents-claim handoff or install a scheduled task.

**Goal:** Build a reusable Windows supervisor that gives one bounded Markdown handoff to a fresh Luna context, preserves durable state, and asks read-only Sol to review and size the next run.

**Architecture:** Deterministic Python owns state, locks, budgets, process leases, logs, and recovery. Luna and Sol are separate ephemeral `codex exec` processes with JSON-schema outputs. Windows Task Scheduler supplies an hourly recovery heartbeat; active-run monitoring is local and spends no model tokens.

**Tech Stack:** Python 3.11, `psutil`, `jsonschema`, `pytest`, PowerShell 7, Task Scheduler, Codex CLI 0.146.1+.

**Spec:** The Design Contract below is authoritative and self-contained.

## Global Constraints

- Code root: `%USERPROFILE%\workspaces\solluna`.
- Runtime root: `%LOCALAPPDATA%\SolLuna`; work products remain in configured worktrees.
- `%USERPROFILE%\workspaces\contents-claim` is immutable source evidence.
- Contents-claim work root: `%USERPROFILE%\workspaces\contents-claim-reconciliation-wt`.
- Every Luna handoff starts a fresh `--ephemeral` context. Never resume an old session.
- Sol is read-only. Only controller code may persist a Sol decision or next handoff.
- Sol chooses `30`, `60`, `90`, `180`, or `240` minutes; 240 is the hard ceiling.
- Every crash, timeout, forced stop, stale PID, or reboot recovery receives Sol review before another Luna.
- External writes, destructive actions, credentials, schedule mutations, and writes outside allowed roots stop for a human. Version 1 performs none.
- Do not log secrets, environment dumps, hidden reasoning, raw email bodies, image bytes, or attachment bytes.
- Maximums: handoff 6,000 estimated tokens; cross-run state 1,500; role result 800; six Luna starts and 1,000,000 observed tokens per project/day.
- One mechanical launch retry and one Sol-directed revision are allowed; the next failure pauses.
- Use TDD and make the specified commit after each passing task.

## Design Contract

### Roles and lifecycle

- **Controller:** validates paths/schemas, owns state transitions, launches processes, enforces limits, and appends events.
- **Luna (`gpt-5.6-luna`):** bounded worker, writable only inside `work_root`, checkpointing after meaningful units.
- **Sol (`gpt-5.6-sol`):** read-only product owner using acceptance evidence and compact history.
- **Human:** unpauses work and authorizes blocked effects.

Legal flow:

```text
PAUSED --human--> IDLE -> SOL_SIZING -> READY -> LUNA_RUNNING -> SOL_REVIEW
                       ^                                      |
                       +-- accepted continuation -------------+
                                                              +-> PAUSED
                                                              +-> COMPLETE
LUNA_RUNNING --missing process--> RECOVERING -> SOL_REVIEW
```

No edge may bypass Sol between interrupted Luna and a new Luna. One controller tick runs at most one Luna handoff.

### Adaptive leases and rabbit-hole control

Sol chooses a lease from the five allowed values using the task class, acceptance criteria, expected changes, and the last 20 similar runs. The history summary contains median/p80 duration, median observed tokens, timeout rate, and first-pass acceptance rate. The controller rejects invalid leases rather than clamping them.

Luna checkpoints throughout a run. Every 600 seconds a mechanical monitor samples process health, checkpoint/artifact/test activity, Git diff stat, changed paths, and observed usage. It stops Luna early and requests Sol review for: 1,800 seconds without useful progress; one normalized error three times; a path outside writable roots; more than 200 changed files or 50 MiB; run token limit; or an external/forbidden operation marker. At expiry it sends `CTRL_BREAK_EVENT`, waits 120 seconds, revalidates process identity, then terminates descendants. Some false-positive rework is acceptable.

### Durable files and token discipline

```text
%LOCALAPPDATA%/SolLuna/
  controller.lock/  events.jsonl
  projects/<id>/
    project.toml  state.json  decisions.jsonl  metrics.jsonl  dashboard.md
    project.lock/
    queue/<sequence>-<slug>.md
    queue/<sequence>-<slug>.meta.json
    runs/<run-id>/
      handoff.md  launch.json  codex-events.jsonl  codex-stderr.log
      last-message.json  checkpoint.json  diff-summary.txt  result.json  review.json
```

State uses temp-write, flush, `fsync`, and `os.replace`; JSONL is append-only and flushed. Handoffs are copied and SHA-256 checked. Locks are atomic directories; stale recovery validates PID, executable, process creation time, and run ID. Full Codex JSONL stays on disk. Sol receives hashes, paths, tests, diff statistics, warnings, usage totals, and only 20 normalized tail events.

### Scheduler and initial project

The preview-first installer defines `SolLuna Recovery` at logon and hourly, current user, `IgnoreNew`, `StartWhenAvailable`, three five-minute retries, and 5h30 execution limit. It runs `python.exe -m solluna recover --all --once`. Idle/paused projects exit without model calls. `-Apply` is required to change Task Scheduler.

Register `contents-claim` but leave it `PAUSED` and never launch it:

| Anchor | Exact value |
| --- | --- |
| Work root | `%USERPROFILE%\workspaces\contents-claim-reconciliation-wt` |
| Source root | `%USERPROFILE%\workspaces\contents-claim` |
| Handoff | `%USERPROFILE%\workspaces\contents-claim-reconciliation-wt\docs\superpowers\plans\2026-08-23-contents-claim-reconciliation\01-source-freeze-and-control-ledger.md` |
| Handoff SHA-256 | `2914df9f20fd5dd1931358319f5968eeabd32c398710960a9ce84bc530c3ab10` |
| Branch / commit | `feat/contents-claim-reconciliation-2026-08-23` / `9c522b5` |

References: [OpenAI noninteractive Codex](https://developers.openai.com/codex/noninteractive), [OpenAI agent workflows](https://developers.openai.com/codex/guides/agents-sdk), [OpenAI subagent token guidance](https://developers.openai.com/codex/subagents), [LongHorizon-Harness](https://arxiv.org/abs/2608.01964), [codex-prove](https://github.com/yehyakin/codex-prove), [AgentLoop](https://github.com/aiedwardyi/AgentLoop).

## File Map

```text
pyproject.toml  .gitignore  README.md
src/solluna/{__init__,__main__,cli,config,contracts,storage,locks,processes,
             codex,prompts,telemetry,controller,dashboard}.py
schemas/{luna-result,sol-decision}.schema.json
templates/{luna,sol-size,sol-review}.md
scripts/{install-scheduled-task,uninstall-scheduled-task}.ps1
tests/{test_config,test_storage,test_locks,test_processes,test_codex,
       test_telemetry,test_controller,test_cli,test_scheduler}.py
tests/fixtures/{codex-success,codex-repeated-error}.jsonl
docs/operations.md
```

## Task 1: Scaffold and Configuration Contract

**Files:** Create `pyproject.toml`, `.gitignore`, `README.md`, `src/solluna/{__init__,__main__,contracts,config}.py`, `tests/test_config.py`.

**Interfaces:** `APPROVED_LEASES`, `ProjectStatus`, `SolVerdict`, `ProjectConfig`, `ProjectState`, `default_runtime_root() -> Path`, `load_project_config(path: Path) -> ProjectConfig`.

- [ ] Write tests for valid TOML, resolved roots, missing `LOCALAPPDATA`, external writes set true, and lease option 45. Valid status is `PAUSED`; exact leases are `(30, 60, 90, 180, 240)`.
- [ ] Run `python -m pytest tests/test_config.py -q`; expect missing-module failure.
- [ ] Implement these exact values and fields:

```python
from collections.abc import Sequence


APPROVED_LEASES = (30, 60, 90, 180, 240)

class ProjectStatus(StrEnum):
    PAUSED="PAUSED"; IDLE="IDLE"; SOL_SIZING="SOL_SIZING"; READY="READY"
    LUNA_RUNNING="LUNA_RUNNING"; RECOVERING="RECOVERING"
    SOL_REVIEW="SOL_REVIEW"; COMPLETE="COMPLETE"

class SolVerdict(StrEnum):
    RUN="RUN"; ACCEPT="ACCEPT"; REVISE="REVISE"; BLOCKED="BLOCKED"; COMPLETE="COMPLETE"

@dataclass(frozen=True)
class ProjectConfig:
    project_id: str; work_root: Path; read_only_roots: Sequence[Path]
    initial_status: ProjectStatus; external_writes_allowed: bool
    luna_model: str; sol_model: str; reasoning_effort: str
    lease_options: Sequence[int]; hard_lease_minutes: int
    monitor_interval_seconds: int; stalled_progress_seconds: int
    graceful_stop_seconds: int; max_changed_files: int; max_changed_bytes: int
    max_runs_per_day: int; max_tokens_per_day: int; max_tokens_per_run: int
```

Use `tomllib`, `Path.resolve(strict=True)`, explicit keys, and reject external writes, nonpositive limits, any lease list other than `APPROVED_LEASES`, or hard ceiling other than 240. Runtime dependencies are `psutil>=6,<8` and `jsonschema>=4,<5`; test extra is `pytest>=8,<10`; console script is `solluna = "solluna.cli:main"`.

- [ ] Add `.gitignore` entries `.venv/`, `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `*.egg-info/`, `build/`, `dist/`, `.env*`, `*.log`; document roles and safety defaults.
- [ ] Run `python -m pip install -e ".[test]"` and `python -m pytest tests/test_config.py -q`; commit `feat: define solluna project contracts`.

## Task 2: Atomic Storage and Locks

**Files:** Create `src/solluna/{storage,locks}.py`, `tests/{test_storage,test_locks}.py`.

**Interfaces:** `atomic_write_json(path, value)`, `append_jsonl(path, value)`, `read_state(path, expected_project_id)`, `ProjectLock.acquire()`, `ProjectLock.release()`.

- [ ] Test JSON replacement/no temp residue, two parseable JSONL lines, enum round-trip, project mismatch, competing live lock, safe release, and dead-owner reclamation.
- [ ] Run `python -m pytest tests/test_storage.py tests/test_locks.py -q`; expect missing-module failure.
- [ ] Implement same-directory `<name>.<uuid>.tmp`, UTF-8 sorted JSON, trailing newline, flush, `os.fsync`, `os.replace`; append and flush one JSONL object per line.
- [ ] Acquire locks with atomic `Path.mkdir`. `owner.json` contains schema, project/run IDs, PID, creation time, executable, and UTC acquisition time. If the owner does not match a live process, rename the directory to `.stale-<timestamp>-<uuid>` and retry once; never delete an occupied lock. Release only the caller's run ID.
- [ ] Run focused tests; commit `feat: persist durable state and leases`.

## Task 3: Codex Process and Lease Supervisor

**Files:** Create `src/solluna/{processes,codex}.py`, `tests/{test_processes,test_codex}.py`.

**Interfaces:** `ProcessIdentity`, `process_matches`, `terminate_tree`, `CodexInvocation`, `CompletedCodexRun`, `build_luna_invocation`, `build_sol_invocation`, `run_invocation`.

- [ ] Test exact PID/executable/create-time matching, PID-reuse refusal, graceful expiry/kill, warning stop, and command construction without real model calls.
- [ ] Run focused tests; expect missing-module failure.
- [ ] Implement dataclasses and the exact callable contracts `build_luna_invocation(config: ProjectConfig, run_dir: Path, prompt: str, lease_minutes: int) -> CodexInvocation`, `build_sol_invocation(config: ProjectConfig, run_dir: Path, prompt: str, mode: str) -> CodexInvocation`, and `run_invocation(invocation: CodexInvocation, graceful_stop_seconds: int, warning_probe: Callable[[], str | None]) -> CompletedCodexRun`.

Both use `codex exec --ephemeral --json --output-schema <schema> --output-last-message <file> -m <model> -c model_reasoning_effort="high" -a never -C <work-root> -`; Luna forces `-s workspace-write`, Sol forces `-s read-only`. Prompts go through stdin and never command arguments. Resolve `codex` with `shutil.which`; use `CREATE_NEW_PROCESS_GROUP`; stream stdout/stderr to run files; never use `shell=True`.

- [ ] On expiry/warning, validate identity, send `CTRL_BREAK_EVENT`, wait 120 seconds, validate again, terminate descendants deepest-first, and kill survivors. A unit test may construct a 0.02-minute invocation directly; production builders accept only approved integer leases.
- [ ] Run focused tests; commit `feat: supervise bounded codex processes`.

## Task 4: Structured Role Prompts and Schemas

**Files:** Create `schemas/{luna-result,sol-decision}.schema.json`, `templates/{luna,sol-size,sol-review}.md`, `src/solluna/prompts.py`; modify `tests/test_codex.py`.

**Interfaces:** `render_luna_prompt`, `render_sol_size_prompt`, `render_sol_review_prompt`, `validate_luna_result`, `validate_sol_decision`.

- [ ] Test `additionalProperties: false`, result size limits, approved leases, required next handoff for `RUN`/`REVISE`, empty next handoff for `BLOCKED`/`COMPLETE`, and stable prompt prefixes.
- [ ] Run focused tests; expect missing functions.
- [ ] Luna schema fields: `schema_version`, `status` (`complete|partial|blocked`), `summary`, `artifacts[]`, `tests[{command,outcome}]`, `checkpoint_path`, `warnings[]`, `requested_followup`. Sol fields: `schema_version`, `mode` (`size|review`), `verdict`, `lease_minutes`, `task_class`, `reason_code`, `summary`, `acceptance_findings[]`, `next_handoff_markdown`, `human_question`.
- [ ] Templates state role, write/read-only roots, deadline, checkpoint rule, acceptance criteria, external-write prohibition, and schema-only return. Render via `string.Template`, normalize LF, estimate tokens as `(len(text)+3)//4`, and enforce 6,000/1,500/800 limits. Sol sees paths, hashes, tests, warnings, diff stats, history, and 20 normalized events, not transcripts.
- [ ] Run focused tests; commit `feat: constrain luna and sol handoffs`.

## Task 5: Telemetry, Warnings, and Dashboard

**Files:** Create `src/solluna/{telemetry,dashboard}.py`, both JSONL fixtures, `tests/test_telemetry.py`.

**Interfaces:** `RunSnapshot`, `detect_warnings`, `record_run_metric`, `summarize_history`, `render_dashboard`.

- [ ] Test usage extraction, secret redaction, repeated-error detection, all six warning rules, path canonicalization, newest-20 selection, nearest-rank p80, and dashboard fields.
- [ ] Run focused tests; expect missing-module failure.
- [ ] Parse JSONL defensively and replace values under `token`, `authorization`, `cookie`, `password`, or `api_key` keys with `[REDACTED]`. Poll Git with argument arrays. Resolve/case-normalize paths before allowed-root comparison.
- [ ] Metrics fields: run/project/task IDs, estimated lease, actual minutes, exit reason, input/cached/output tokens, changed count/bytes, warnings, Sol verdict, revision, first-pass acceptance. History reports sample size, median/p80 minutes, median tokens, timeout rate, and first-pass rate. Dashboard shows state, active deadline, checkpoint, budgets, last verdict, five runs, and history.
- [ ] Run focused tests; commit `feat: add observable adaptive run telemetry`.

## Task 6: Controller and Mandatory Recovery Review

**Files:** Create `src/solluna/controller.py`, `tests/test_controller.py`.

**Interfaces:** `Controller.tick`, `recover`, `pause`, `unpause`, `enqueue`.

- [ ] With fake runners, test happy sequence `IDLE -> SOL_SIZING -> READY -> LUNA_RUNNING -> SOL_REVIEW -> IDLE`; accepted continuation is queued but not launched in the same tick.
- [ ] Test absent PID to `RECOVERING -> SOL_REVIEW`; timeout/warning preservation; one revision then pause; one malformed-output retry then pause; invalid lease 45; daily budgets; blocked external effect; and terminal completion.
- [ ] Run focused tests; expect missing-module failure.
- [ ] Implement an explicit allowed-transition map. Each run directory is `<UTC>-<uuid4>`. Copy/hash the queue handoff before sizing. Record every transition globally and per project. Validate Sol output, token/path/effect policy, and revision budget before atomically writing a new queue item. Never mutate the original queue file.
- [ ] For stale process, timeout, nonzero exit, forced stop, warning, or reboot: set `RECOVERING`, snapshot preserved work, then call fresh read-only Sol. There is no `RECOVERING -> Luna` path. If Sol fails twice, pause and preserve both attempts. Run tests; commit `feat: orchestrate bounded worker review cycles`.

## Task 7: CLI and Paused Contents-Claim Registration

**Files:** Create `src/solluna/cli.py`, `tests/test_cli.py`; create runtime config/state/immutable queue copy.

**Interfaces:** `register`, `enqueue`, `tick`, `recover`, `status`, `pause`, `unpause`, `dashboard`.

- [ ] With temporary `LOCALAPPDATA`, test paused registration makes zero runner calls; JSON status; reason-required unpause; exit codes 0 success/2 paused/3 error; idle recovery skips models; digest-race rejection.
- [ ] Run focused tests; expect missing CLI.
- [ ] Implement with `argparse`. Mutations acquire global/project locks. Registration never launches or unpauses. Config replacement requires `PAUSED`, no active run, and explicit `--replace-config`.
- [ ] Register exact roots/handoff from the Design Contract plus read-only iCloud/Takeout roots already named by that handoff. Models are Luna/Sol, effort high; timing is 600/1800/120 seconds; limits are 200 files, 52,428,800 bytes, 6 runs/day, 1,000,000 tokens/day, 300,000/run. Verify handoff hash and `PAUSED` with null active run. Do not add `%LOCALAPPDATA%` to Git.
- [ ] Run `python -m pytest tests/test_cli.py -q`, `solluna status contents-claim --json`, and `Get-FileHash` on the queue copy; commit `feat: add safe project operator commands`.

## Task 8: Scheduler, End-to-End Tests, and Operations

**Files:** Create both scheduler scripts, `tests/test_scheduler.py`, `docs/operations.md`; modify `README.md`, controller/CLI tests.

- [ ] Test installer requires `-Apply`, exact task name/action/triggers/settings, resolved interpreter, and exact-name uninstall. Test complete fake flow and interrupted recovery with no network/model call; assert read-only root unchanged and recovery's first role is Sol.
- [ ] Run scheduler and end-to-end tests; expect missing scripts/docs behavior.
- [ ] Implement preview-first Task Scheduler scripts exactly as the Design Contract. Uninstall also requires `-Apply` and removes only the exact task; neither script deletes state. Do not invoke either with `-Apply` in this handoff.
- [ ] Document `status`, `dashboard`, reasoned `unpause`, `tick`, reasoned `pause`, `recover --all --once`, installer preview/apply, log paths, reboot recovery, budget pauses, and external-action human gates.
- [ ] Run:

```powershell
python -m pytest -q
python -m compileall -q src
solluna status contents-claim --json
pwsh -File scripts/install-scheduled-task.ps1
git -C %USERPROFILE%\workspaces\contents-claim status --porcelain=v2
git -C %USERPROFILE%\workspaces\contents-claim-reconciliation-wt status --short
git status --short
```

Expect all tests/compilation to pass, scheduler preview only, contents project `PAUSED`, no active Codex run, evidence source unchanged from the executor's preflight status, claim worktree unchanged, and only intended SolLuna files staged. Commit `docs: verify solluna operating workflow`.

## Final Acceptance and Stop Boundary

- [ ] Fresh Luna receives one immutable Markdown handoff; Sol sizes it with one approved lease.
- [ ] Sol reviews normal completion and every warning/interruption before any next Luna.
- [ ] Atomic state, append-only events, locks, budgets, retry/revision caps, compact history, and dashboard are verified.
- [ ] Scheduler is previewed but not installed; `contents-claim` is registered `PAUSED` with verified Phase 1 hash.
- [ ] Source evidence and claim worktree remain unchanged; no Gmail/Drive/iCloud mutation or external message occurred.

Stop after implementing and verifying SolLuna and creating the paused registration. Do not run claim Phase 1, install the task, contact anyone, or reconcile highlighted rows.
