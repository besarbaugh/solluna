from __future__ import annotations

import hashlib
import json
import os
import copy
import shutil
import subprocess
import time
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
    validate_checkpoint,
    validate_luna_result,
    validate_sol_decision,
)
from .registry import (
    enqueue_text,
    load_registered_completion_contract,
    load_registered_config,
    materialize_queue_item,
    next_queue_item,
    preflight_project,
)
from .storage import append_jsonl, atomic_write_bytes, atomic_write_json, read_jsonl, read_state
from .telemetry import RunMonitor, git_diff_snapshot, git_head, git_worktree_digest, summarize_history


Runner = Callable[[Any, float, Callable[[], str | None]], CompletedCodexRun]
_BOM = b"\xef\xbb\xbf"


def _parse_checkpoint_timestamp(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("checkpoint timestamp must be a UTC timestamp string")
    candidate = value.strip()
    try:
        if candidate.endswith("Z"):
            candidate = candidate[:-1] + "+00:00"
        parsed = datetime.fromisoformat(candidate)
    except ValueError as error:
        raise ValueError("checkpoint timestamp must be ISO-8601 UTC") from error
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("checkpoint timestamp must be UTC")
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")

ALLOWED_TRANSITIONS: dict[ProjectStatus, set[ProjectStatus]] = {
    ProjectStatus.PAUSED: {ProjectStatus.IDLE, ProjectStatus.RECOVERING},
    ProjectStatus.IDLE: {ProjectStatus.PREFLIGHT, ProjectStatus.PAUSED},
    ProjectStatus.PREFLIGHT: {ProjectStatus.SOL_SIZING, ProjectStatus.PAUSED},
    ProjectStatus.SOL_SIZING: {
        ProjectStatus.READY,
        ProjectStatus.LUNA_RUNNING,
        ProjectStatus.PAUSED,
        ProjectStatus.RECOVERING,
    },
    ProjectStatus.READY: {ProjectStatus.LUNA_RUNNING, ProjectStatus.PAUSED, ProjectStatus.RECOVERING},
    ProjectStatus.LUNA_RUNNING: {ProjectStatus.VERIFYING, ProjectStatus.PAUSED, ProjectStatus.RECOVERING},
    ProjectStatus.VERIFY_READY: {ProjectStatus.VERIFYING, ProjectStatus.PAUSED},
    ProjectStatus.VERIFYING: {ProjectStatus.SOL_REVIEW, ProjectStatus.PAUSED},
    ProjectStatus.RECOVERING: {ProjectStatus.SOL_REVIEW},
    ProjectStatus.SOL_REVIEW: {ProjectStatus.IDLE, ProjectStatus.PAUSED, ProjectStatus.COMPLETE},
    ProjectStatus.COMPLETE: set(),
}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _canonical_json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def _json_digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json_bytes(value)).hexdigest()


def _dict_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    return {key: after[key] for key in after if before.get(key) != after[key]}


def _required_subset_matches(value: Any, subset: Any) -> bool:
    if isinstance(subset, dict):
        return isinstance(value, dict) and all(
            key in value and _required_subset_matches(value[key], expected)
            for key, expected in subset.items()
        )
    return value == subset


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

    def _transaction_fault(self, stage: str) -> None:
        """Test seam for simulating process loss at durable transaction boundaries."""

    def _write_immutable_json(self, path: Path, value: Any) -> None:
        payload = _canonical_json_bytes(value)
        if path.exists():
            if path.read_bytes() != payload:
                raise ValueError(f"immutable transaction artifact conflicts: {path}")
            return
        atomic_write_bytes(path, payload, replace=False)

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

    def _check_preflight_budget(self, state: ProjectState) -> None:
        if state.daily_runs >= self.config.max_luna_starts_per_day:
            raise ValueError("daily Luna start budget exhausted")
        remaining = self.config.max_tokens_per_day - state.daily_tokens
        if remaining <= self.config.mandatory_review_reserve_tokens:
            raise ValueError("daily model token budget exhausted")

    def _check_phase_budget(self, state: ProjectState) -> None:
        if state.last_phase_usage_processed_tokens > self.config.max_tokens_per_model_phase:
            raise ValueError("model phase budget exceeded")

    def _write_preflight_diagnostic(self, state: ProjectState, run_id: str | None, *, ok: bool, error: Exception | None = None, payload: dict[str, Any] | None = None) -> None:
        value: dict[str, Any] = {
            "schema_version": 1,
            "project_id": self.project_id,
            "run_id": run_id,
            "timestamp_utc": _utc_now(),
            "ok": ok,
            "checks": payload or {},
        }
        if error is not None:
            value["error"] = {"code": type(error).__name__, "detail": str(error)}
            state.preflight_diagnostic = f"{type(error).__name__}: {error}"
        state.last_preflight_payload = value
        atomic_write_json(self.project_dir / "preflight.json", value)
        self._save(state)

    def _run_verification(self, state: ProjectState, run_dir: Path) -> dict[str, Any]:
        verification = self.config.verification
        if verification is None:
            raise ValueError("verification configuration is required")
        results: list[dict[str, Any]] = []
        for suite in verification.suites:
            paths = [str(path) for path in suite.paths]
            script = "Invoke-Pester -Path @(" + ",".join(repr(path) for path in paths) + ")"
            if suite.full_name_filters:
                script += " -FullName @(" + ",".join(repr(item) for item in suite.full_name_filters) + ")"
            script += " -PassThru | ConvertTo-Json -Compress"
            command = [verification.powershell_command, "-NoProfile", "-Command", script]
            started = time.monotonic()
            try:
                completed = subprocess.run(
                    command,
                    cwd=self.config.work_root,
                    capture_output=True,
                    text=True,
                    timeout=suite.timeout_seconds,
                    check=False,
                )
                status = "passed" if completed.returncode == 0 else "failed"
                stdout, stderr = completed.stdout, completed.stderr
                error = None
            except subprocess.TimeoutExpired as exc:
                status, stdout, stderr, error = "timeout", str(exc.stdout or ""), str(exc.stderr or ""), "timeout"
            except OSError as exc:
                status, stdout, stderr, error = "error", "", "", str(exc)
            artifact = run_dir / f"verification-{suite.id}.log"
            atomic_write_bytes(artifact, (stdout + ("\n" + stderr if stderr else "")).encode("utf-8", errors="replace"))
            results.append({
                "id": suite.id,
                "status": status,
                "passed": status == "passed",
                "command": command,
                "duration_seconds": round(time.monotonic() - started, 3),
                "timeout_seconds": suite.timeout_seconds,
                "error": error,
                "log_path": str(artifact),
            })
        payload = {
            "schema_version": 1,
            "project_id": self.project_id,
            "run_id": state.active_run_id,
            "environment": {
                "powershell_command": verification.powershell_command,
                "powershell_major": verification.powershell_major,
                "pester_version": verification.pester_version,
            },
            "suites": results,
            "focused_passed": next((item["passed"] for item in results if item["id"] == "focused"), False),
            "full_passed": next((item["passed"] for item in results if item["id"] == "full"), False),
        }
        state.last_verification_payload = payload
        state.verification_diagnostic = None if all(item["passed"] for item in results) else "verification failed"
        atomic_write_json(run_dir / "verification.json", payload)
        self._save(state)
        return payload

    def _checkpoint_payload_path(self) -> Path:
        return self.config.work_root / self.config.checkpoint_path

    def _expected_checkpoint_sequence(self, state: ProjectState) -> int:
        return state.checkpoint_sequence + 1

    def _write_checkpoint(self, state: ProjectState, run_id: str, sequence: int, evidence: dict[str, Any]) -> None:
        payload = validate_checkpoint({
            "schema_version": 1,
            "run_id": run_id,
            "sequence": sequence,
            "timestamp_utc": _parse_checkpoint_timestamp(_utc_now()),
            **evidence,
        })
        path = self._checkpoint_payload_path()
        atomic_write_json(path, payload)
        reread = json.loads(path.read_text(encoding="utf-8"))
        validate_checkpoint(reread)
        if reread["run_id"] != run_id or reread["sequence"] != sequence:
            raise RuntimeError("checkpoint verification after write failed")
        state.checkpoint_path = str(self.config.checkpoint_path)
        state.checkpoint_sequence = sequence
        state.last_error = None
        self._save(state)

    def _load_checkpoint_payload(self, path: Path) -> dict[str, Any]:
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise ValueError("invalid UTF-8 checkpoint payload") from error
        if raw.startswith(_BOM):
            text = raw.decode("utf-8-sig")
        try:
            value: dict[str, Any] = json.loads(text)
        except json.JSONDecodeError as error:
            raise ValueError("malformed checkpoint JSON") from error
        if not isinstance(value, dict):
            raise ValueError("checkpoint payload must be an object")
        return value

    def update_checkpoint(self, run_id: str, sequence: int, input_path: Path) -> ProjectState:
        with self._lock("checkpoint-update"):
            state = self.status()
            if state.active_run_id != run_id:
                raise ValueError("checkpoint run-id does not match active run")
            expected = self._expected_checkpoint_sequence(state)
            if sequence != expected:
                raise ValueError(
                    f"checkpoint sequence must be exactly {expected}"
                )
            evidence = self._load_checkpoint_payload(input_path)
            allowed = {"summary", "artifacts", "tests", "next_step"}
            unknown = set(evidence) - allowed
            if unknown:
                raise ValueError(f"unknown checkpoint fields: {sorted(unknown)}")
            missing = allowed - set(evidence)
            if missing:
                raise ValueError(f"checkpoint missing fields: {sorted(missing)}")
            evidence_payload = {
                "schema_version": 1,
                "run_id": run_id,
                "sequence": sequence,
                "timestamp_utc": _parse_checkpoint_timestamp(_utc_now()),
                "summary": evidence["summary"],
                "artifacts": evidence["artifacts"],
                "tests": evidence["tests"],
                "next_step": evidence["next_step"],
            }
            payload = validate_checkpoint(evidence_payload)
            payload["timestamp_utc"] = _parse_checkpoint_timestamp(payload["timestamp_utc"])
            validate_checkpoint(payload)
            path = self._checkpoint_payload_path()
            atomic_write_json(path, payload)
            reread = self._load_checkpoint_payload(path)
            validate_checkpoint(reread)
            if reread["run_id"] != run_id:
                raise ValueError("checkpoint run-id mismatch")
            if reread["sequence"] != sequence:
                raise ValueError("checkpoint sequence mismatch")
            state.checkpoint_path = str(self.config.checkpoint_path)
            state.checkpoint_sequence = sequence
            self._save(state)
            return state

    def _probe_evidence(self) -> list[dict[str, Any]]:
        preflight_project(self.project_dir)
        return [
            {"name": result.name, "data": result.data, "output_sha256": result.output_sha256}
            for result in (run_probe(probe) for probe in self.config.probes)
        ]

    def _record_usage(self, state: ProjectState, result: CompletedCodexRun) -> None:
        input_tokens = result.usage.get("input_tokens", 0)
        cached_input_tokens = result.usage.get("cached_input_tokens", 0)
        output_tokens = result.usage.get("output_tokens", 0)
        processed_tokens = input_tokens + output_tokens
        state.daily_tokens += processed_tokens
        state.last_phase_usage_input_tokens = input_tokens
        state.last_phase_usage_cached_input_tokens = cached_input_tokens
        state.last_phase_usage_output_tokens = output_tokens
        state.last_phase_usage_processed_tokens = processed_tokens
        state.last_phase_label = state.active_role or "model-phase"
        self._check_phase_budget(state)
        self._save(state)

    def _run_sol(
        self,
        state: ProjectState,
        run_dir: Path,
        prompt_factory: Callable[[list[dict[str, Any]]], str],
        mode: str,
        *, allow_repair: bool = True,
    ) -> dict[str, Any] | None:
        failures: list[str] = []
        for attempt in (1, 2):
            state.last_phase_usage_input_tokens = 0
            state.last_phase_usage_cached_input_tokens = 0
            state.last_phase_usage_output_tokens = 0
            state.last_phase_usage_processed_tokens = 0
            state.last_phase_label = f"sol-{mode}"
            self._save(state)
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
                try:
                    decision = validate_sol_decision(result.last_message)
                except ValidationError as error:
                    if allow_repair and state.reconsideration_count == 0:
                        repaired = self._attempt_sol_schema_repair(run_dir, mode, result.last_message, error)
                        if repaired is None:
                            raise
                        decision = validate_sol_decision(repaired)
                        result.last_message = repaired
                    else:
                        raise
                if mode == "size" and decision["verdict"] not in {"RUN", "BLOCKED"}:
                    raise ValueError("sizing Sol may return only RUN or BLOCKED")
                if mode == "review" and decision["verdict"] == "RUN":
                    raise ValueError("review Sol cannot return RUN")
                atomic_write_json(run_dir / f"{mode}-decision-{attempt}.json", decision)
                return decision
            except (Exception,) as error:
                failures.append(f"attempt {attempt}: {type(error).__name__}: {error}")
                if isinstance(error, ValidationError):
                    break
            state.last_phase_usage_input_tokens = 0
            state.last_phase_usage_cached_input_tokens = 0
            state.last_phase_usage_output_tokens = 0
            state.last_phase_usage_processed_tokens = 0
        state.review_attempts = 2
        state.review_required = mode == "review"
        state.last_error = "; ".join(failures)
        return None

    def _attempt_sol_schema_repair(
        self,
        run_dir: Path,
        mode: str,
        candidate: dict[str, Any],
        validation_error: ValidationError,
    ) -> dict[str, Any] | None:
        path = run_dir / f"{mode}-repair-attempt.json"
        payload = {
            "schema_version": candidate.get("schema_version", 2),
            "mode": mode,
            "error": str(validation_error),
            "candidate": candidate,
        }
        atomic_write_json(path, payload)
        # A schema repair is deliberately field-local.  The only safe
        # controller-side repair is removing one field identified by an
        # additionalProperties validator; substantive edits stay rejected.
        message = str(validation_error)
        marker = "Additional properties are not allowed ("
        if marker not in message:
            return None
        raw = message.split(marker, 1)[1].split(")", 1)[0].strip("'\"")
        if raw not in candidate:
            return None
        repaired = dict(candidate)
        repaired.pop(raw)
        atomic_write_json(run_dir / f"{mode}-repair-result.json", repaired)
        return repaired

    def _collect_verification_payload(self, state: ProjectState, result: CompletedCodexRun, suites: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "run_id": state.active_run_id,
            "task_id": f"{state.queue_cursor + 1}",
            "focused": suites[0] if suites else {},
            "full": suites[1] if len(suites) > 1 else {},
            "focused_passed": all(item["outcome"] == "passed" for item in suites if item["suite_id"] == "focused"),
            "full_passed": all(item["outcome"] == "passed" for item in suites if item["suite_id"] == "full"),
            "luna_exit_reason": result.exit_reason,
            "warnings": state.warnings,
        }

    def _review_evidence(
        self,
        state: ProjectState,
        run_dir: Path,
        luna_result: dict[str, Any] | None,
        *,
        verification_payload: dict[str, Any] | None = None,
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
            "verification_payload": verification_payload,
            "history": summarize_history(metrics[-20:]),
        }

    def _build_acceptance_gates(
        self,
        state: ProjectState,
        *,
        verdict: str,
        evidence: dict[str, Any],
        verification_payload: dict[str, Any],
        verification_only: bool = False,
        luna_result: dict[str, Any] | None = None,
        sequence: int = 0,
    ) -> list[str]:
        gates: list[str] = []
        if verdict in {"ACCEPT", "COMPLETE"}:
            if not state.baseline_head:
                gates.append("missing-baseline")
            if not state.final_head:
                gates.append("missing-final-head")
            if not state.clean_tree:
                gates.append("working-tree-not-clean")
            if sequence <= 0:
                gates.append("invalid-source-queue-sequence")
            if not state.checkpoint_sequence:
                gates.append("missing-checkpoint")
            if not verification_payload:
                gates.append("verification-not-run")
            else:
                if not bool(verification_payload.get("focused_passed")):
                    gates.append("focused-verification-failed")
                if not bool(verification_payload.get("full_passed")):
                    gates.append("full-verification-failed")
            if verification_only:
                if state.pending_commit_hashes:
                    gates.append("unexpected-commit-in-verification-only")
                if state.final_head != state.baseline_head:
                    gates.append("verification-only-modified-worktree")
            if evidence.get("warnings"):
                for warning in evidence["warnings"]:
                    if warning in {"forbidden-effect", "path-outside-root", "stalled", "token-limit"}:
                        gates.append(warning)
            if state.stop_requested:
                gates.append("operator-stop")
        return sorted(set(gates))

    def _completion_contract_evidence(self) -> tuple[list[str], dict[str, Any]]:
        contract = load_registered_completion_contract(self.project_dir)
        evidence: dict[str, Any] = {"contract": contract, "files": {}}
        gates: list[str] = []
        paths = {
            "artifact": self.config.work_root / contract["artifact"],
            "signature": self.config.work_root / contract["signature"],
        }
        for name, path in paths.items():
            try:
                resolved = path.resolve(strict=True)
                resolved.relative_to(self.config.work_root.resolve(strict=True))
                if not resolved.is_file():
                    raise FileNotFoundError(path)
                evidence["files"][name] = {
                    "path": str(resolved),
                    "sha256": hashlib.sha256(resolved.read_bytes()).hexdigest(),
                }
            except (FileNotFoundError, OSError, ValueError):
                gates.append(f"completion-{name}-missing")
        artifact = paths["artifact"]
        if "completion-artifact-missing" not in gates:
            try:
                value = json.loads(artifact.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                gates.append("completion-artifact-invalid-json")
            else:
                evidence["artifact_json"] = value
                if not _required_subset_matches(value, contract["required_json_subset"]):
                    gates.append("completion-contract-subset-mismatch")
        return sorted(set(gates)), evidence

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

    def _apply_sizing_blocked(
        self,
        state: ProjectState,
        decision: dict[str, Any],
        source_sequence: int,
    ) -> ProjectState:
        state.last_verdict = "BLOCKED"
        state.last_verdict_payload = decision
        return self._pause_policy(state, decision["human_question"])

    def _active_approval_capability(self, state: ProjectState) -> dict[str, Any] | None:
        if not state.queue_path:
            return None
        meta_path = Path(state.queue_path).with_suffix(".meta.json")
        if not meta_path.exists():
            return None
        value = json.loads(meta_path.read_text(encoding="utf-8"))
        capability = value.get("approval_capability")
        return capability if isinstance(capability, dict) else None

    def _derived_approval_capability(
        self, state: ProjectState, source_sequence: int
    ) -> dict[str, Any] | None:
        parent = self._active_approval_capability(state)
        if parent is None:
            return None
        return {
            "schema_version": 1,
            "project_id": parent.get("project_id"),
            "root_sequence": parent.get("root_sequence"),
            "root_handoff_sha256": parent.get("root_handoff_sha256"),
            "approved_gates": list(parent.get("approved_gates", [])),
            "reason": parent.get("reason"),
            "parent_sequence": source_sequence,
            "parent_handoff_sha256": state.active_handoff_digest or state.queue_digest,
        }

    def _build_launch_capability_receipt(
        self,
        state: ProjectState,
        *,
        sequence: int,
        handoff_digest: str,
        deadline_utc: str,
    ) -> dict[str, Any] | None:
        if not state.active_approval_gates:
            return None
        capability = self._active_approval_capability(state)
        if capability is None:
            raise ValueError("missing approval capability")
        if capability.get("project_id") != self.project_id:
            raise ValueError("approval capability targets the wrong project")
        root_sequence = capability.get("root_sequence")
        if not isinstance(root_sequence, int) or root_sequence <= 0 or root_sequence > sequence:
            raise ValueError("approval capability has an invalid root sequence")
        root_path = self.project_dir / "approvals" / f"root-{root_sequence:06d}.json"
        if not root_path.exists():
            raise ValueError("missing approval capability root grant")
        root = json.loads(root_path.read_text(encoding="utf-8"))
        bound_root = {
            key: capability.get(key)
            for key in (
                "schema_version",
                "project_id",
                "root_sequence",
                "root_handoff_sha256",
                "approved_gates",
                "reason",
            )
        }
        if bound_root != root:
            raise ValueError("approval capability root binding mismatch")
        approved = root.get("approved_gates")
        if not isinstance(approved, list) or any(
            gate not in approved for gate in state.active_approval_gates
        ):
            raise ValueError("approval capability requests an unauthorized gate")
        if sequence == root_sequence:
            if root.get("root_handoff_sha256") != handoff_digest:
                raise ValueError("approval capability has the wrong handoff digest")
        else:
            parent_sequence = capability.get("parent_sequence")
            parent_digest = capability.get("parent_handoff_sha256")
            if (
                not isinstance(parent_sequence, int)
                or parent_sequence < root_sequence
                or parent_sequence >= sequence
                or not isinstance(parent_digest, str)
                or len(parent_digest) != 64
            ):
                raise ValueError("approval capability has invalid parent lineage")
        deadline = datetime.fromisoformat(deadline_utc.replace("Z", "+00:00"))
        if deadline <= datetime.now(UTC):
            raise ValueError("approval capability is expired")
        return {
            "schema_version": 1,
            "project_id": self.project_id,
            "sequence": sequence,
            "handoff_sha256": handoff_digest,
            "lease_deadline_utc": deadline_utc,
            "approved_gates": list(state.active_approval_gates),
            "reason": root["reason"],
            "root_sequence": root_sequence,
            "root_handoff_sha256": root["root_handoff_sha256"],
            "parent_sequence": capability.get("parent_sequence"),
            "parent_handoff_sha256": capability.get("parent_handoff_sha256"),
            "issued_utc": _utc_now(),
        }

    def _materialize_launch_capability_receipt(
        self, run_dir: Path, name: str, receipt: dict[str, Any] | None
    ) -> None:
        if receipt is not None:
            self._write_immutable_json(run_dir / name, receipt)

    def _prepare_review_transaction(
        self,
        state: ProjectState,
        decision: dict[str, Any],
        source_sequence: int,
        *,
        luna_result: dict[str, Any] | None,
    ) -> dict[str, Any]:
        verdict = decision["verdict"]
        verification_payload = state.last_verification_payload or {}
        gates: list[str] = []
        completion_evidence: dict[str, Any] | None = None
        if verdict in {"ACCEPT", "COMPLETE"}:
            gates.extend(
                self._build_acceptance_gates(
                    state,
                    verdict=verdict,
                    sequence=source_sequence,
                    evidence={"warnings": state.warnings},
                    verification_payload=verification_payload,
                    verification_only=state.verification_only_mode == "verification_only",
                    luna_result=luna_result,
                )
            )
        if verdict == "COMPLETE":
            contract_gates, completion_evidence = self._completion_contract_evidence()
            gates.extend(contract_gates)
        gates = sorted(set(gates))

        continuation: dict[str, Any] | None = None
        revision_rejected = verdict == "REVISE" and state.revision_count >= 1
        if verdict in {"ACCEPT", "REVISE"} and not gates and not revision_rejected:
            content = decision["next_handoff_markdown"].encode("utf-8")
            sequence = state.queue_sequence + 1
            source_name = "sol-continuation.md" if verdict == "ACCEPT" else "sol-revision.md"
            capability = self._derived_approval_capability(state, source_sequence)
            continuation = {
                "sequence": sequence,
                "source_name": source_name,
                "content": content.decode("utf-8"),
                "sha256": hashlib.sha256(content).hexdigest(),
                "approval_gates": list(capability.get("approved_gates", [])) if capability else [],
                "approval_reason": capability.get("reason") if capability else None,
                "approval_capability": capability,
                "path": str(
                    self.project_dir
                    / "queue"
                    / f"{sequence:06d}-{'sol-continuation' if verdict == 'ACCEPT' else 'sol-revision'}.md"
                ),
            }

        before = state.to_dict()
        after = copy.deepcopy(state)
        after.last_verdict = verdict
        after.last_verdict_payload = copy.deepcopy(decision)
        after.last_rejection_reason = None
        reason: str
        if gates:
            after.last_rejection_reason = "; ".join(gates)
            after.last_error = after.last_rejection_reason
            after.review_required = True
            after.stop_requested = True
            target = ProjectStatus.PAUSED
            reason = "Sol acceptance checks failed"
        elif verdict == "BLOCKED":
            after.last_error = decision["human_question"]
            after.review_required = True
            after.stop_requested = True
            target = ProjectStatus.PAUSED
            reason = "Sol requires human input"
        elif revision_rejected:
            after.last_rejection_reason = "Sol-directed revision limit reached"
            after.last_error = after.last_rejection_reason
            after.review_required = True
            after.stop_requested = True
            target = ProjectStatus.PAUSED
            reason = after.last_rejection_reason
        elif verdict in {"ACCEPT", "REVISE", "COMPLETE"}:
            after.accepted_commit_hashes = list(
                dict.fromkeys(after.accepted_commit_hashes + after.pending_commit_hashes)
            )
            after.queue_cursor = max(after.queue_cursor, source_sequence)
            if verdict == "REVISE":
                after.revision_count += 1
            self._clear_active(after)
            after.verification_only_mode = None
            if continuation is not None:
                after.queue_sequence = continuation["sequence"]
                after.queue_path = continuation["path"]
                after.queue_digest = continuation["sha256"]
                target = ProjectStatus.IDLE
                reason = (
                    "Sol queued accepted continuation"
                    if verdict == "ACCEPT"
                    else "Sol queued one bounded revision"
                )
            else:
                target = ProjectStatus.COMPLETE
                reason = "Sol accepted project completion"
        else:
            raise ValueError(f"invalid review verdict: {verdict}")

        if target not in ALLOWED_TRANSITIONS[state.status]:
            raise ValueError(f"illegal state transition: {state.status.value} -> {target.value}")
        timestamp = _utc_now()
        run_id = state.active_run_id
        after.status = target
        after.last_transition_utc = timestamp
        after.event_sequence = state.event_sequence + 1
        after.generation = state.generation + 1
        event = {
            "schema_version": 1,
            "sequence": after.event_sequence,
            "timestamp_utc": timestamp,
            "project_id": self.project_id,
            "from": state.status.value,
            "to": target.value,
            "reason": reason,
            "run_id": run_id,
        }
        decision_digest = _json_digest(decision)
        transaction_id = hashlib.sha256(
            (
                f"{self.project_id}\0{state.generation}\0{run_id}\0{source_sequence}\0"
                f"{state.active_handoff_digest or state.queue_digest}\0{decision_digest}"
            ).encode("utf-8")
        ).hexdigest()
        event["review_transaction_id"] = transaction_id
        report = {
            "schema_version": 2,
            "project_id": self.project_id,
            "run_id": run_id,
            "review_transaction_id": transaction_id,
            "verdict": verdict,
            "gates": gates,
            "verification": verification_payload,
            "completion_evidence": completion_evidence,
            "warnings": state.warnings,
        }
        prepared = {
            "schema_version": 1,
            "transaction_id": transaction_id,
            "project_id": self.project_id,
            "prepared_utc": timestamp,
            "state_generation": state.generation,
            "state_before_sha256": _json_digest(before),
            "state_after_sha256": _json_digest(after.to_dict()),
            "run_id": run_id,
            "queue_sequence": source_sequence,
            "queue_handoff_sha256": state.active_handoff_digest or state.queue_digest,
            "decision_sha256": decision_digest,
            "decision": decision,
            "gates": gates,
            "continuation_sha256": continuation["sha256"] if continuation else None,
            "approval_lineage": continuation["approval_capability"] if continuation else None,
            "intended_state_delta": _dict_delta(before, after.to_dict()),
            "state_after": after.to_dict(),
            "continuation": continuation,
            "receipt": report,
            "event": event,
        }
        path = self.project_dir / "review-transactions" / f"{transaction_id}.prepared.json"
        self._write_immutable_json(path, prepared)
        return prepared

    def _materialize_review_prerequisites(self, prepared: dict[str, Any]) -> None:
        continuation = prepared.get("continuation")
        self._transaction_fault("before_continuation_persistence")
        if continuation is not None:
            path, digest = materialize_queue_item(
                self.project_dir,
                continuation["sequence"],
                continuation["source_name"],
                continuation["content"].encode("utf-8"),
                approval_gates=tuple(continuation["approval_gates"]),
                approval_reason=continuation["approval_reason"],
                approval_capability=continuation["approval_capability"],
            )
            if str(path) != continuation["path"] or digest != continuation["sha256"]:
                raise ValueError("prepared continuation identity mismatch")
        run_id = prepared.get("run_id")
        accepted = (
            not prepared["gates"]
            and prepared["decision"]["verdict"] in {"ACCEPT", "COMPLETE"}
        )
        if run_id and accepted:
            receipt_path = self.project_dir / "runs" / run_id / "acceptance.json"
        elif run_id:
            receipt_path = (
                self.project_dir
                / "runs"
                / run_id
                / f"review-{prepared['transaction_id']}.json"
            )
        else:
            receipt_path = (
                self.project_dir
                / "review-transactions"
                / f"{prepared['transaction_id']}.receipt.json"
            )
        self._write_immutable_json(receipt_path, prepared["receipt"])

    def _append_transaction_event(self, path: Path, event: dict[str, Any]) -> None:
        transaction_id = event["review_transaction_id"]
        if any(item.get("review_transaction_id") == transaction_id for item in read_jsonl(path)):
            return
        append_jsonl(path, event)

    def _apply_prepared_review_transaction(self, prepared: dict[str, Any]) -> ProjectState:
        current = self.status()
        current_digest = _json_digest(current.to_dict())
        before_digest = prepared["state_before_sha256"]
        after_digest = prepared["state_after_sha256"]
        if current_digest == before_digest:
            self._materialize_review_prerequisites(prepared)
            self._transaction_fault("before_state_replacement")
            atomic_write_json(self.state_path, prepared["state_after"])
            self._transaction_fault("after_state_replacement")
            current = self.status()
            current_digest = _json_digest(current.to_dict())
        if current_digest != after_digest:
            current.last_verdict = prepared["decision"]["verdict"]
            current.last_verdict_payload = prepared["decision"]
            paused = self._pause_policy(
                current,
                f"transaction state conflict: {prepared['transaction_id']}",
                review_required=True,
            )
            self._write_immutable_json(
                self.project_dir
                / "review-transactions"
                / f"{prepared['transaction_id']}.conflicted.json",
                {
                    "schema_version": 1,
                    "transaction_id": prepared["transaction_id"],
                    "paused_state_sha256": _json_digest(paused.to_dict()),
                },
            )
            return paused
        self._materialize_review_prerequisites(prepared)
        self._append_transaction_event(self.project_dir / "events.jsonl", prepared["event"])
        self._append_transaction_event(self.runtime_root / "events.jsonl", prepared["event"])
        self._write_immutable_json(
            self.project_dir
            / "review-transactions"
            / f"{prepared['transaction_id']}.applied.json",
            {
                "schema_version": 1,
                "transaction_id": prepared["transaction_id"],
                "state_after_sha256": after_digest,
            },
        )
        return current

    def _recover_prepared_review_transactions(self, state: ProjectState) -> ProjectState:
        transaction_dir = self.project_dir / "review-transactions"
        if not transaction_dir.exists():
            return state
        for path in sorted(transaction_dir.glob("*.prepared.json")):
            transaction_id = path.name.removesuffix(".prepared.json")
            if (
                (transaction_dir / f"{transaction_id}.applied.json").exists()
                or (transaction_dir / f"{transaction_id}.conflicted.json").exists()
            ):
                continue
            prepared = json.loads(path.read_text(encoding="utf-8"))
            state = self._apply_prepared_review_transaction(prepared)
            if state.status is ProjectStatus.PAUSED and "transaction state conflict" in (state.last_error or ""):
                break
        return state

    def _has_unapplied_review_transaction(self) -> bool:
        transaction_dir = self.project_dir / "review-transactions"
        return transaction_dir.exists() and any(
            not (
                transaction_dir
                / f"{path.name.removesuffix('.prepared.json')}.applied.json"
            ).exists()
            and not (
                transaction_dir
                / f"{path.name.removesuffix('.prepared.json')}.conflicted.json"
            ).exists()
            for path in transaction_dir.glob("*.prepared.json")
        )

    def _apply_review_decision(
        self,
        state: ProjectState,
        decision: dict[str, Any],
        source_sequence: int,
        *,
        luna_result: dict[str, Any] | None = None,
    ) -> ProjectState:
        prepared = self._prepare_review_transaction(
            state,
            decision,
            source_sequence,
            luna_result=luna_result,
        )
        return self._apply_prepared_review_transaction(prepared)

    def cycle(self) -> ProjectState:
        with self._lock("cycle"):
            state = self.status()
            had_unapplied = self._has_unapplied_review_transaction()
            state = self._recover_prepared_review_transactions(state)
            if had_unapplied:
                return state
            if state.status in {ProjectStatus.PAUSED, ProjectStatus.COMPLETE}:
                return state
            if state.status is not ProjectStatus.IDLE:
                return self._recover_locked(state)
            self._reset_daily_budget(state)
            try:
                self._check_preflight_budget(state)
            except ValueError as error:
                return self._pause_policy(state, str(error))
            if (
                state.daily_runs >= self.config.max_luna_starts_per_day
                or state.daily_tokens >= self.config.max_tokens_per_day
            ):
                return self._pause_policy(state, "daily model budget exhausted")
            if self.config.schema_version == 1:
                return self._pause_policy(state, "config-upgrade-required")
            try:
                self._transition(state, ProjectStatus.PREFLIGHT, "validate environment and handoff")
                preflight = preflight_project(self.project_dir)
                self._probe_evidence()
                self._write_preflight_diagnostic(state, state.active_run_id, ok=True, payload=preflight)
                queued = next_queue_item(self.project_dir, state.queue_cursor)
            except Exception as error:
                self._write_preflight_diagnostic(state, state.active_run_id, ok=False, error=error)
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
                return self._apply_sizing_blocked(state, decision, sequence)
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
                deadline_utc = (
                    datetime.now(UTC) + timedelta(minutes=lease)
                ).isoformat().replace("+00:00", "Z")
                state.deadline_utc = deadline_utc
                approval_receipt = self._build_launch_capability_receipt(
                    state,
                    sequence=sequence,
                    handoff_digest=digest,
                    deadline_utc=deadline_utc,
                )
                luna_prompt = render_luna_prompt(
                    work_root=self.config.work_root,
                    read_only_roots=", ".join(str(root) for root in self.config.read_only_roots),
                    deadline=deadline_utc,
                    checkpoint_path=self.config.checkpoint_path,
                    run_id=run_id,
                    checkpoint_schema=checkpoint_schema,
                    probe_results=json.dumps(probes, sort_keys=True),
                    execution_policy=execution_policy,
                    approval_capabilities=(
                        json.dumps(approval_receipt, sort_keys=True)
                        if approval_receipt is not None
                        else "No approval capabilities are active for this queue item."
                    ),
                    handoff=bounded_handoff,
                )
                invocation = build_luna_invocation(self.config, run_dir / "luna-1", luna_prompt, lease)
                self._materialize_launch_capability_receipt(
                    run_dir, "approval-capability.json", approval_receipt
                )
            except (Exception,) as error:
                self._clear_active(state)
                return self._pause_policy(
                    state, f"pre-Luna validation failed: {type(error).__name__}: {error}"
                )
            self._write_checkpoint(
                state,
                run_id,
                1,
                {
                    "summary": "Luna handoff started",
                    "artifacts": [],
                    "tests": [],
                    "next_step": "luna implementation",
                },
            )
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
            )
            if safe_retry:
                state.retry_count += 1
                state.daily_runs += 1
                self._save(state)
                invocation = build_luna_invocation(self.config, run_dir / "luna-retry", luna_prompt, lease)
                retry_receipt = self._build_launch_capability_receipt(
                    state,
                    sequence=sequence,
                    handoff_digest=digest,
                    deadline_utc=deadline_utc,
                )
                self._materialize_launch_capability_receipt(
                    run_dir, "approval-capability-retry.json", retry_receipt
                )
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
                self._transition(state, ProjectStatus.RECOVERING, "recover interrupted Luna attempt")
            else:
                self._transition(state, ProjectStatus.VERIFYING, "verify completed Luna attempt")
            try:
                self._run_verification(state, run_dir)
            except Exception as error:
                state.verification_diagnostic = f"{type(error).__name__}: {error}"
                self._save(state)
            self._transition(state, ProjectStatus.SOL_REVIEW, "controller verification complete")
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
            return self._apply_review_decision(
                state,
                review,
                sequence,
                luna_result=luna_result,
            )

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
        state = self._recover_prepared_review_transactions(state)
        if state.status in {ProjectStatus.PAUSED, ProjectStatus.COMPLETE, ProjectStatus.IDLE}:
            return state
        if state.status is ProjectStatus.LUNA_RUNNING and self._active_process_matches(state):
            return state
        if state.status is not ProjectStatus.RECOVERING:
            self._transition(state, ProjectStatus.RECOVERING, "stale or interrupted active role")
        if (
            state.review_required
            and state.active_run_id
            and "verification" in (state.last_rejection_reason or "")
        ):
            run_dir = self.project_dir / "runs" / state.active_run_id
            try:
                self._run_verification(state, run_dir)
            except Exception as error:
                state.verification_diagnostic = f"{type(error).__name__}: {error}"
                self._save(state)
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
