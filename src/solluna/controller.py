from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from jsonschema import ValidationError

from .codex import (
    CompletedCodexRun,
    build_luna_invocation,
    build_sol_invocation,
    run_invocation,
)
from .contracts import ProjectConfig, ProjectState, ProjectStatus
from .dashboard import render_dashboard
from .evidence import ProbeIntegrityError, run_probe
from .locks import ProjectLock
from .processes import ProcessIdentity, process_matches
from .prompts import (
    render_luna_prompt,
    render_sol_review_prompt,
    render_sol_size_prompt,
    validate_luna_result,
    validate_sol_decision,
)
from .registry import enqueue_text, load_registered_config, next_queue_item, preflight_project
from .storage import append_jsonl, atomic_write_bytes, atomic_write_json, read_jsonl, read_state
from .telemetry import RunMonitor, git_diff_snapshot, git_head, git_worktree_digest, summarize_history


Runner = Callable[[Any, float, Callable[[], str | None]], CompletedCodexRun]

ALLOWED_TRANSITIONS: dict[ProjectStatus, set[ProjectStatus]] = {
    ProjectStatus.PAUSED: {ProjectStatus.IDLE, ProjectStatus.RECOVERING},
    ProjectStatus.IDLE: {ProjectStatus.SOL_SIZING, ProjectStatus.PAUSED},
    ProjectStatus.SOL_SIZING: {ProjectStatus.READY, ProjectStatus.RECOVERING, ProjectStatus.PAUSED},
    ProjectStatus.READY: {ProjectStatus.LUNA_RUNNING, ProjectStatus.PAUSED, ProjectStatus.RECOVERING},
    ProjectStatus.LUNA_RUNNING: {ProjectStatus.RECOVERING, ProjectStatus.SOL_REVIEW},
    ProjectStatus.RECOVERING: {ProjectStatus.SOL_REVIEW},
    ProjectStatus.SOL_REVIEW: {ProjectStatus.IDLE, ProjectStatus.PAUSED, ProjectStatus.COMPLETE},
    ProjectStatus.COMPLETE: set(),
}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _commits_between(root: Path, baseline: str | None) -> list[str]:
    if not baseline:
        return []
    completed = __import__("subprocess").run(
        ["git", "-C", str(root), "rev-list", "--reverse", f"{baseline}..HEAD"],
        check=True, capture_output=True, text=True,
    )
    return [line for line in completed.stdout.splitlines() if line]


class Controller:
    def __init__(self, runtime_root: Path, project_id: str, *, runner: Runner = run_invocation):
        self.runtime_root = runtime_root
        self.project_id = project_id
        self.project_dir = runtime_root / "projects" / project_id
        self.config = load_registered_config(self.project_dir)
        self.runner = runner

    @property
    def state_path(self) -> Path:
        return self.project_dir / "state.json"

    def status(self) -> ProjectState:
        return read_state(self.state_path, self.project_id)

    def _lock(self, operation: str) -> ProjectLock:
        return ProjectLock(self.project_dir / "project.lock", self.project_id, f"{operation}-{uuid.uuid4()}")

    def _save(self, state: ProjectState) -> None:
        state.generation += 1
        atomic_write_json(self.state_path, state.to_dict())

    def _transition(self, state: ProjectState, target: ProjectStatus, reason: str) -> None:
        source = state.status
        if target not in ALLOWED_TRANSITIONS[source]:
            raise ValueError(f"illegal state transition: {source.value} -> {target.value}")
        state.status = target
        state.last_transition_utc = _utc_now()
        state.event_sequence += 1
        event = {
            "schema_version": 1,
            "sequence": state.event_sequence,
            "timestamp_utc": state.last_transition_utc,
            "project_id": self.project_id,
            "from": source.value,
            "to": target.value,
            "reason": reason,
            "run_id": state.active_run_id,
        }
        self._save(state)
        append_jsonl(self.project_dir / "events.jsonl", event)
        append_jsonl(self.runtime_root / "events.jsonl", event)

    def pause(self, reason: str) -> ProjectState:
        if not reason.strip():
            raise ValueError("pause reason is required")
        with self._lock("pause"):
            state = self.status()
            state.stop_requested = True
            state.review_required = state.status not in {ProjectStatus.IDLE, ProjectStatus.PAUSED, ProjectStatus.COMPLETE}
            state.last_error = reason
            if state.status is ProjectStatus.IDLE:
                self._transition(state, ProjectStatus.PAUSED, reason)
            elif state.status is ProjectStatus.PAUSED:
                self._save(state)
            elif state.status is ProjectStatus.COMPLETE:
                raise ValueError("completed projects cannot be paused")
            else:
                self._save(state)
            return state

    def unpause(self, reason: str) -> ProjectState:
        if not reason.strip():
            raise ValueError("unpause reason is required")
        with self._lock("unpause"):
            state = self.status()
            if state.status is not ProjectStatus.PAUSED:
                raise ValueError("only paused projects can be unpaused")
            if state.review_required:
                raise ValueError("mandatory Sol review is still required")
            state.stop_requested = False
            state.last_error = reason
            self._transition(state, ProjectStatus.IDLE, reason)
            return state

    def retry_review(self, reason: str) -> ProjectState:
        if not reason.strip():
            raise ValueError("retry-review reason is required")
        with self._lock("retry-review"):
            state = self.status()
            if state.status is not ProjectStatus.PAUSED or not state.review_required:
                raise ValueError("retry-review requires a paused project with mandatory review")
            state.stop_requested = False
            state.last_error = reason
            self._transition(state, ProjectStatus.RECOVERING, reason)
            return state

    def enqueue(
        self,
        markdown: Path,
        *,
        approval_gates: tuple[str, ...] = (),
        approval_reason: str | None = None,
    ) -> Path:
        content = markdown.resolve(strict=True).read_text(encoding="utf-8")
        with self._lock("enqueue"):
            state = self.status()
            if state.status not in {ProjectStatus.PAUSED, ProjectStatus.IDLE}:
                raise ValueError("handoffs can be enqueued only while paused or idle")
            path = enqueue_text(
                self.project_dir, state, content, markdown.name,
                approval_gates=approval_gates, approval_reason=approval_reason,
            )
            self._save(state)
            return path

    def _reset_daily_budget(self, state: ProjectState) -> None:
        today = datetime.now(UTC).date().isoformat()
        if state.budget_date != today:
            state.budget_date = today
            state.daily_runs = 0
            state.daily_tokens = 0

    def _pause_policy(self, state: ProjectState, reason: str, *, review_required: bool = False) -> ProjectState:
        state.last_error = reason
        state.review_required = review_required
        state.stop_requested = True
        if state.status is not ProjectStatus.PAUSED:
            self._transition(state, ProjectStatus.PAUSED, reason)
        else:
            self._save(state)
        return state

    def _probe_evidence(self) -> list[dict[str, Any]]:
        preflight_project(self.project_dir)
        return [
            {"name": result.name, "data": result.data, "output_sha256": result.output_sha256}
            for result in (run_probe(probe) for probe in self.config.probes)
        ]

    def _record_usage(self, state: ProjectState, result: CompletedCodexRun) -> None:
        state.daily_tokens += sum(result.usage.values())
        self._save(state)

    def _run_sol(
        self,
        state: ProjectState,
        run_dir: Path,
        prompt_factory: Callable[[list[dict[str, Any]]], str],
        mode: str,
    ) -> dict[str, Any] | None:
        failures: list[str] = []
        for attempt in (1, 2):
            try:
                probes = self._probe_evidence()
                prompt = prompt_factory(probes)
                invocation = build_sol_invocation(
                    self.config, run_dir / f"sol-{mode}-{attempt}", prompt, mode
                )
                result = self.runner(invocation, self.config.graceful_stop_seconds, lambda: None)
                self._record_usage(state, result)
                if result.returncode != 0 or result.last_message is None:
                    raise ValueError(f"Sol {result.exit_reason}")
                decision = validate_sol_decision(result.last_message)
                if mode == "size" and decision["verdict"] not in {"RUN", "BLOCKED"}:
                    raise ValueError("sizing Sol may return only RUN or BLOCKED")
                if mode == "review" and decision["verdict"] == "RUN":
                    raise ValueError("review Sol cannot return RUN")
                atomic_write_json(run_dir / f"{mode}-decision-{attempt}.json", decision)
                return decision
            except (Exception,) as error:
                failures.append(f"attempt {attempt}: {type(error).__name__}: {error}")
        state.review_attempts = 2
        state.review_required = mode == "review"
        state.last_error = "; ".join(failures)
        return None

    def _review_evidence(
        self, state: ProjectState, run_dir: Path, luna_result: dict[str, Any] | None
    ) -> dict[str, Any]:
        changed_files, changed_bytes, changed_paths = git_diff_snapshot(
            self.config.work_root, state.baseline_head
        )
        state.final_head = git_head(self.config.work_root)
        state.commit_range = (
            f"{state.baseline_head}..{state.final_head}" if state.baseline_head else None
        )
        state.clean_tree = not bool(git_diff_snapshot(self.config.work_root)[0])
        state.change_stats = {"files": changed_files, "bytes": changed_bytes}
        state.pending_commit_hashes = _commits_between(self.config.work_root, state.baseline_head)
        metrics = read_jsonl(self.project_dir / "metrics.jsonl")
        return {
            "run_id": state.active_run_id,
            "luna_result": luna_result,
            "warnings": state.warnings,
            "changed_files": changed_files,
            "changed_bytes": changed_bytes,
            "changed_paths": [str(path) for path in changed_paths],
            "baseline_head": state.baseline_head,
            "final_head": state.final_head,
            "commit_range": state.commit_range,
            "clean_tree": state.clean_tree,
            "change_stats": state.change_stats,
            "pending_commit_hashes": state.pending_commit_hashes,
            "accepted_commit_hashes": state.accepted_commit_hashes,
            "history": summarize_history(metrics[-20:]),
        }

    def _clear_active(self, state: ProjectState) -> None:
        state.active_run_id = None
        state.active_role = None
        state.active_pid = None
        state.active_executable = None
        state.active_process_created = None
        state.deadline_utc = None
        state.pending_review_run_id = None
        state.queue_path = None
        state.queue_digest = None
        state.review_required = False
        state.stop_requested = False
        state.active_handoff_digest = None
        state.active_approval_gates = []
        state.active_approval_reason = None

    def _apply_review_decision(
        self, state: ProjectState, decision: dict[str, Any], source_sequence: int
    ) -> ProjectState:
        verdict = decision["verdict"]
        state.last_verdict = verdict
        state.queue_cursor = max(state.queue_cursor, source_sequence)
        if verdict in {"ACCEPT", "COMPLETE"}:
            state.accepted_commit_hashes = list(dict.fromkeys(
                state.accepted_commit_hashes + state.pending_commit_hashes
            ))
        if verdict == "COMPLETE":
            self._clear_active(state)
            self._transition(state, ProjectStatus.COMPLETE, "Sol accepted project completion")
        elif verdict == "BLOCKED":
            self._clear_active(state)
            state.last_error = decision["human_question"]
            self._transition(state, ProjectStatus.PAUSED, "Sol requires human input")
        elif verdict == "REVISE":
            if state.revision_count >= 1:
                self._clear_active(state)
                state.last_error = "Sol-directed revision limit reached"
                self._transition(state, ProjectStatus.PAUSED, state.last_error)
            else:
                state.revision_count += 1
                enqueue_text(
                    self.project_dir,
                    state,
                    decision["next_handoff_markdown"],
                    "sol-revision.md",
                )
                self._clear_active(state)
                self._transition(state, ProjectStatus.IDLE, "Sol queued one bounded revision")
        elif verdict == "ACCEPT":
            enqueue_text(
                self.project_dir,
                state,
                decision["next_handoff_markdown"],
                "sol-continuation.md",
            )
            state.revision_count = 0
            self._clear_active(state)
            self._transition(state, ProjectStatus.IDLE, "Sol queued accepted continuation")
        else:
            raise ValueError(f"invalid review verdict: {verdict}")
        return state

    def cycle(self) -> ProjectState:
        with self._lock("cycle"):
            state = self.status()
            if state.status in {ProjectStatus.PAUSED, ProjectStatus.COMPLETE}:
                return state
            if state.status is not ProjectStatus.IDLE:
                return self._recover_locked(state)
            self._reset_daily_budget(state)
            if (
                state.daily_runs >= self.config.max_runs_per_day
                or state.daily_tokens >= self.config.max_tokens_per_day
            ):
                return self._pause_policy(state, "daily model budget exhausted")
            try:
                self._probe_evidence()
                queued = next_queue_item(self.project_dir, state.queue_cursor)
            except (Exception,) as error:
                return self._pause_policy(state, f"preflight failed: {type(error).__name__}: {error}")
            if queued is None:
                return self._pause_policy(state, "no immutable handoff is queued")
            sequence, handoff_path, digest = queued
            handoff = handoff_path.read_text(encoding="utf-8")
            run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4()}"
            run_dir = self.project_dir / "runs" / run_id
            run_dir.mkdir(parents=True)
            atomic_write_bytes(run_dir / "queued-handoff.md", handoff.encode("utf-8"), replace=False)
            state.active_run_id = run_id
            state.pending_review_run_id = run_id
            state.active_role = "sol-size"
            state.queue_path = str(handoff_path)
            state.queue_digest = digest
            meta = json.loads(handoff_path.with_suffix(".meta.json").read_text(encoding="utf-8"))
            state.active_handoff_digest = digest
            state.active_approval_gates = list(meta.get("approval_gates", []))
            state.active_approval_reason = meta.get("approval_reason")
            self._transition(state, ProjectStatus.SOL_SIZING, "size next immutable handoff")
            size_evidence = {
                "handoff_path": str(handoff_path),
                "handoff_sha256": digest,
                "history": summarize_history(read_jsonl(self.project_dir / "metrics.jsonl")[-20:]),
            }
            checkpoint_schema = (
                Path(__file__).resolve().parent / "schemas" / "checkpoint.schema.json"
            ).read_text(encoding="utf-8")
            decision = self._run_sol(
                state,
                run_dir,
                lambda probes: render_sol_size_prompt(
                    run_id=run_id,
                    checkpoint_path=self.config.checkpoint_path,
                    checkpoint_schema=checkpoint_schema,
                    evidence=json.dumps({**size_evidence, "probes": probes}, sort_keys=True),
                    handoff=handoff,
                ),
                "size",
            )
            if decision is None:
                return self._pause_policy(state, state.last_error or "Sol sizing failed")
            if decision["verdict"] == "BLOCKED":
                state.last_error = decision["human_question"]
                return self._pause_policy(state, "Sol sizing requires human input")
            lease = decision["lease_minutes"]
            bounded_handoff = decision["next_handoff_markdown"]
            atomic_write_bytes(run_dir / "handoff.md", bounded_handoff.encode("utf-8"), replace=False)
            execution_policy = (
                "Unrestricted host, guest, browser, network, process, and filesystem operations "
                "are allowed only when the immutable handoff authorizes them. External writes "
                "are allowed, but read-only reference roots remain immutable."
                if self.config.external_writes_allowed
                else "Write only inside the configured work root. Do not perform external effects."
            )
            try:
                probes = self._probe_evidence()
                state.baseline_head = git_head(self.config.work_root)
                state.baseline_worktree_digest = git_worktree_digest(self.config.work_root)
                luna_prompt = render_luna_prompt(
                    work_root=self.config.work_root,
                    read_only_roots=", ".join(str(root) for root in self.config.read_only_roots),
                    deadline=(datetime.now(UTC) + timedelta(minutes=lease)).isoformat().replace("+00:00", "Z"),
                    checkpoint_path=self.config.checkpoint_path,
                    run_id=run_id,
                    checkpoint_schema=checkpoint_schema,
                    probe_results=json.dumps(probes, sort_keys=True),
                    execution_policy=execution_policy,
                    handoff=bounded_handoff,
                )
                invocation = build_luna_invocation(self.config, run_dir / "luna-1", luna_prompt, lease)
            except (Exception,) as error:
                self._clear_active(state)
                return self._pause_policy(
                    state, f"pre-Luna validation failed: {type(error).__name__}: {error}"
                )
            if state.active_approval_gates:
                atomic_write_json(run_dir / "approval-consumption.json", {
                    "handoff_sha256": digest,
                    "gates": state.active_approval_gates,
                    "reason": state.active_approval_reason,
                    "consumed_utc": _utc_now(),
                })
                state.consumed_approval_gates = list(dict.fromkeys(
                    state.consumed_approval_gates + state.active_approval_gates
                ))
                self._save(state)
            state.active_role = "luna"
            self._transition(state, ProjectStatus.READY, f"approved {lease}-minute lease")
            state.daily_runs += 1
            self._transition(state, ProjectStatus.LUNA_RUNNING, "launch one Luna handoff")
            monitor = RunMonitor(
                self.config,
                run_id,
                invocation.run_dir / "codex-events.jsonl",
                self.config.work_root / self.config.checkpoint_path,
            )

            def warning_probe() -> str | None:
                try:
                    warning = monitor.sample()
                    if monitor.checkpoint_sequence > state.checkpoint_sequence:
                        state.checkpoint_sequence = monitor.checkpoint_sequence
                        state.checkpoint_path = str(self.config.checkpoint_path)
                        self._save(state)
                    current = read_state(self.state_path, self.project_id)
                    if current.stop_requested:
                        return "operator-stop"
                    return warning
                except Exception:
                    return "monitor-error"

            luna_run = self.runner(
                invocation, self.config.graceful_stop_seconds, warning_probe
            )
            self._record_usage(state, luna_run)
            luna_result: dict[str, Any] | None = None
            try:
                if luna_run.returncode == 0 and luna_run.last_message is not None:
                    luna_result = validate_luna_result(luna_run.last_message)
            except (ValidationError, ValueError):
                luna_result = None
            safe_retry = (
                luna_result is None
                and state.retry_count < 1
                and state.daily_runs < self.config.max_runs_per_day
                and git_worktree_digest(self.config.work_root) == state.baseline_worktree_digest
                and git_head(self.config.work_root) == state.baseline_head
                and not state.active_approval_gates
            )
            if safe_retry:
                state.retry_count += 1
                state.daily_runs += 1
                self._save(state)
                invocation = build_luna_invocation(self.config, run_dir / "luna-retry", luna_prompt, lease)
                retry_monitor = RunMonitor(
                    self.config,
                    run_id,
                    invocation.run_dir / "codex-events.jsonl",
                    self.config.work_root / self.config.checkpoint_path,
                )
                luna_run = self.runner(
                    invocation,
                    self.config.graceful_stop_seconds,
                    lambda: retry_monitor.sample(),
                )
                self._record_usage(state, luna_run)
                try:
                    if luna_run.returncode == 0 and luna_run.last_message is not None:
                        luna_result = validate_luna_result(luna_run.last_message)
                except (ValidationError, ValueError):
                    luna_result = None
            post_warning = monitor.finalize() if state.retry_count == 0 else retry_monitor.finalize()
            if post_warning:
                luna_run.warnings.append(post_warning)
            state.checkpoint_sequence = max(
                state.checkpoint_sequence,
                monitor.checkpoint_sequence if state.retry_count == 0 else retry_monitor.checkpoint_sequence,
            )
            state.warnings = list(dict.fromkeys(luna_run.warnings + ([] if luna_result else ["malformed-result"])))
            interrupted = (
                luna_run.exit_reason != "completed"
                or luna_run.returncode != 0
                or luna_result is None
                or bool(state.warnings)
            )
            if interrupted:
                state.review_required = True
                self._transition(state, ProjectStatus.RECOVERING, "preserve interrupted Luna attempt")
                self._transition(state, ProjectStatus.SOL_REVIEW, "mandatory interruption review")
            else:
                self._transition(state, ProjectStatus.SOL_REVIEW, "review completed Luna attempt")
            evidence = self._review_evidence(state, run_dir, luna_result)
            review = self._run_sol(
                state,
                run_dir,
                lambda probes: render_sol_review_prompt(
                    evidence=json.dumps({**evidence, "probes": probes}, sort_keys=True)
                ),
                "review",
            )
            if review is None:
                return self._pause_policy(
                    state, state.last_error or "Sol review failed", review_required=True
                )
            metric = {
                "schema_version": 1,
                "project_id": self.project_id,
                "run_id": run_id,
                "task_id": str(sequence),
                "estimated_lease": lease,
                "actual_minutes": 0,
                "exit_reason": luna_run.exit_reason,
                **luna_run.usage,
                "changed_count": evidence["changed_files"],
                "changed_bytes": evidence["changed_bytes"],
                "warnings": state.warnings,
                "sol_verdict": review["verdict"],
                "revision": state.revision_count,
                "first_pass_acceptance": review["verdict"] in {"ACCEPT", "COMPLETE"} and state.revision_count == 0,
            }
            append_jsonl(self.project_dir / "metrics.jsonl", metric)
            return self._apply_review_decision(state, review, sequence)

    def _active_process_matches(self, state: ProjectState) -> bool:
        if state.active_pid and state.active_executable and state.active_process_created:
            return process_matches(
                ProcessIdentity(state.active_pid, state.active_executable, state.active_process_created)
            )
        if not state.active_run_id:
            return False
        launch_paths = list((self.project_dir / "runs" / state.active_run_id).glob("luna*/launch.json"))
        if not launch_paths:
            return False
        try:
            launch = json.loads(max(launch_paths, key=lambda path: path.stat().st_mtime).read_text(encoding="utf-8"))
            return process_matches(
                ProcessIdentity(launch["pid"], launch["executable"], launch["process_created"])
            )
        except (OSError, KeyError, ValueError, json.JSONDecodeError):
            return False

    def _recover_locked(self, state: ProjectState) -> ProjectState:
        if state.status in {ProjectStatus.PAUSED, ProjectStatus.COMPLETE, ProjectStatus.IDLE}:
            return state
        if state.status is ProjectStatus.LUNA_RUNNING and self._active_process_matches(state):
            return state
        if state.status is not ProjectStatus.RECOVERING:
            self._transition(state, ProjectStatus.RECOVERING, "stale or interrupted active role")
        self._transition(state, ProjectStatus.SOL_REVIEW, "mandatory recovery review before Luna")
        run_id = state.active_run_id or f"recovery-{uuid.uuid4()}"
        run_dir = self.project_dir / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        evidence = self._review_evidence(state, run_dir, None)
        review = self._run_sol(
            state,
            run_dir,
            lambda probes: render_sol_review_prompt(
                evidence=json.dumps({**evidence, "probes": probes}, sort_keys=True)
            ),
            "review",
        )
        if review is None:
            return self._pause_policy(state, state.last_error or "recovery review failed", review_required=True)
        source_sequence = state.queue_cursor + 1 if state.queue_cursor < state.queue_sequence else state.queue_cursor
        return self._apply_review_decision(state, review, source_sequence)

    def recover(self) -> ProjectState:
        with self._lock("recover"):
            return self._recover_locked(self.status())

    def dashboard(self) -> tuple[str, dict[str, Any]]:
        state = self.status()
        metrics = read_jsonl(self.project_dir / "metrics.jsonl")
        history = summarize_history(metrics)
        markdown = render_dashboard(state, metrics, history)
        atomic_write_bytes(self.project_dir / "dashboard.md", markdown.encode("utf-8"))
        return markdown, {"state": state.to_dict(), "recent_runs": metrics[-5:], "history": history}
