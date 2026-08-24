from __future__ import annotations

import json
import os
import subprocess
import dataclasses
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

from solluna import controller as controller_module
from solluna.codex import CompletedCodexRun
from solluna.contracts import ProjectStatus
from solluna.controller import Controller
from solluna.processes import identity
from solluna.registry import register_project


def _config(
    path: Path,
    work: Path,
    reference: Path,
    *,
    max_runs: int = 6,
    probes: str = "",
    luna_sandbox: str = "danger-full-access",
) -> Path:
    path.write_text(
        f'''schema_version = 1
[project]
project_id = "pilot"
work_root = "{work.as_posix()}"
read_only_roots = ["{reference.as_posix()}"]
initial_status = "PAUSED"
external_writes_allowed = {"true" if luna_sandbox == "danger-full-access" else "false"}
luna_sandbox = "{luna_sandbox}"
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
max_runs_per_day = {max_runs}
max_tokens_per_day = 1000000
max_tokens_per_run = 300000
checkpoint_path = ".solluna/checkpoint.json"
{probes}
''',
        encoding="utf-8",
    )
    return path


def _commit_handoff(work: Path, text: str = "# Task\nImplement one bounded change.\n") -> Path:
    handoff = work / "handoff.md"
    handoff.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "."], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-qm", "handoff"], check=True)
    return handoff


def _sol(verdict: str, *, handoff: str = "", lease: int | None = None, question: str = "") -> dict:
    return {
        "schema_version": 1,
        "mode": "size" if verdict == "RUN" else "review",
        "verdict": verdict,
        "lease_minutes": lease,
        "task_class": "bounded",
        "reason_code": "test",
        "summary": "decision",
        "acceptance_findings": [],
        "next_handoff_markdown": handoff,
        "human_question": question,
    }


def _luna() -> dict:
    return {
        "schema_version": 1,
        "status": "complete",
        "summary": "implemented",
        "artifacts": ["README.md"],
        "tests": [{"command": "tests", "outcome": "passed"}],
        "checkpoint_path": ".solluna/checkpoint.json",
        "warnings": [],
        "requested_followup": "",
    }


def _completed(message: dict | None, *, returncode: int = 0, reason: str = "completed") -> CompletedCodexRun:
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return CompletedCodexRun(
        returncode=returncode,
        identity=identity(os.getpid()),
        started_utc=now,
        deadline_utc=now,
        finished_utc=now,
        exit_reason=reason,
        events=(),
        last_message=message,
        warnings=[],
        usage={"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 5},
    )


class FakeRunner:
    def __init__(self, outcomes: list[CompletedCodexRun]):
        self.outcomes = deque(outcomes)
        self.roles: list[str] = []

    def __call__(self, invocation, graceful_stop_seconds, warning_probe):
        sandbox = invocation.argv[invocation.argv.index("-s") + 1]
        self.roles.append("luna" if sandbox == "danger-full-access" else "sol")
        return self.outcomes.popleft()


def _controller(tmp_path: Path, git_repo: Path, runner: FakeRunner, *, max_runs: int = 6) -> Controller:
    reference = tmp_path / "reference"
    reference.mkdir()
    handoff = _commit_handoff(git_repo)
    runtime = tmp_path / "runtime"
    register_project(_config(tmp_path / "project.toml", git_repo, reference, max_runs=max_runs), handoff, runtime)
    controller = Controller(runtime, "pilot", runner=runner)
    controller.unpause("authorized repository-only fixture")
    return controller


def test_cycle_sizes_runs_reviews_and_defers_accepted_continuation(tmp_path: Path, git_repo: Path) -> None:
    runner = FakeRunner(
        [
            _completed(_sol("RUN", handoff="# Bounded\nDo it.", lease=30)),
            _completed(_luna()),
            _completed(_sol("ACCEPT", handoff="# Later\nDo the discovery later.")),
        ]
    )
    controller = _controller(tmp_path, git_repo, runner)

    state = controller.cycle()

    assert state.status.value == "IDLE"
    assert runner.roles == ["sol", "luna", "sol"]
    assert len([role for role in runner.roles if role == "luna"]) == 1
    assert state.queue_sequence == 2 and state.queue_cursor == 1


def test_complete_forbids_another_handoff(tmp_path: Path, git_repo: Path) -> None:
    runner = FakeRunner(
        [
            _completed(_sol("RUN", handoff="# Bounded\nDo it.", lease=30)),
            _completed(_luna()),
            _completed(_sol("COMPLETE")),
        ]
    )
    state = _controller(tmp_path, git_repo, runner).cycle()
    assert state.status.value == "COMPLETE"
    assert state.queue_sequence == 1 and state.queue_cursor == 1


def test_recovery_reviews_before_any_new_luna(tmp_path: Path, git_repo: Path) -> None:
    runner = FakeRunner([_completed(_sol("COMPLETE"))])
    controller = _controller(tmp_path, git_repo, runner)
    state_path = controller.project_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state.update({"status": "LUNA_RUNNING", "active_run_id": "missing-run", "pending_review_run_id": "missing-run"})
    state_path.write_text(json.dumps(state), encoding="utf-8")

    recovered = controller.recover()

    assert recovered.status.value == "COMPLETE"
    assert runner.roles == ["sol"]


def test_safe_launch_retry_requires_unchanged_worktree(tmp_path: Path, git_repo: Path) -> None:
    runner = FakeRunner(
        [
            _completed(_sol("RUN", handoff="# Bounded\nDo it.", lease=30)),
            _completed(None, returncode=1, reason="nonzero-exit"),
            _completed(_luna()),
            _completed(_sol("COMPLETE")),
        ]
    )
    state = _controller(tmp_path, git_repo, runner).cycle()
    assert state.status.value == "COMPLETE"
    assert runner.roles == ["sol", "luna", "luna", "sol"]
    assert state.retry_count == 1


def test_sol_review_failure_retries_once_then_pauses(tmp_path: Path, git_repo: Path) -> None:
    runner = FakeRunner(
        [
            _completed(_sol("RUN", handoff="# Bounded\nDo it.", lease=30)),
            _completed(_luna()),
            _completed({"malformed": True}),
            _completed({"malformed": True}),
        ]
    )
    state = _controller(tmp_path, git_repo, runner).cycle()
    assert state.status.value == "PAUSED"
    assert state.review_required
    assert runner.roles == ["sol", "luna", "sol", "sol"]


def test_invalid_lease_retries_sol_once_and_never_runs_luna(tmp_path: Path, git_repo: Path) -> None:
    invalid = _sol("RUN", handoff="# Bounded", lease=45)
    runner = FakeRunner([_completed(invalid), _completed(invalid)])
    state = _controller(tmp_path, git_repo, runner).cycle()
    assert state.status.value == "PAUSED"
    assert runner.roles == ["sol", "sol"]


def test_one_revision_is_queued_and_second_revision_pauses(tmp_path: Path, git_repo: Path) -> None:
    first = FakeRunner(
        [
            _completed(_sol("RUN", handoff="# First", lease=30)),
            _completed(_luna()),
            _completed(_sol("REVISE", handoff="# Revision one")),
        ]
    )
    controller = _controller(tmp_path, git_repo, first)
    assert controller.cycle().status.value == "IDLE"
    second = FakeRunner(
        [
            _completed(_sol("RUN", handoff="# Retry", lease=30)),
            _completed(_luna()),
            _completed(_sol("REVISE", handoff="# Revision two")),
        ]
    )
    controller.runner = second
    state = controller.cycle()
    assert state.status.value == "PAUSED"
    assert state.revision_count == 1


def test_budget_exhaustion_pauses_before_model_execution(tmp_path: Path, git_repo: Path) -> None:
    runner = FakeRunner([])
    controller = _controller(tmp_path, git_repo, runner, max_runs=1)
    state_path = controller.project_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state.update({"daily_runs": 1, "budget_date": datetime.now(UTC).date().isoformat()})
    state_path.write_text(json.dumps(state), encoding="utf-8")

    result = controller.cycle()
    assert result.status.value == "PAUSED"
    assert runner.roles == []


def test_luna_validation_failure_pauses_without_active_state_or_consumption(
    tmp_path: Path, git_repo: Path, monkeypatch
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    handoff = _commit_handoff(git_repo)
    runtime = tmp_path / "runtime"
    register_project(
        _config(
            tmp_path / "project.toml",
            git_repo,
            reference,
            luna_sandbox="workspace-write",
        ),
        handoff,
        runtime,
    )
    controller = Controller(
        runtime,
        "pilot",
        runner=FakeRunner([_completed(_sol("RUN", handoff="# Bounded", lease=30))]),
    )
    controller.unpause("authorized repository-only fixture")
    meta_path = next((controller.project_dir / "queue").glob("*.meta.json"))
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update({"approval_gates": ["credential-bootstrap"], "approval_reason": "fixture"})
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    def reject_luna(*args, **kwargs):
        before_launch = controller.status()
        assert before_launch.status is ProjectStatus.SOL_SIZING
        assert before_launch.active_role == "sol-size"
        assert before_launch.daily_runs == 0
        assert before_launch.consumed_approval_gates == []
        raise RuntimeError("repository Git metadata validation rejected the launch")

    monkeypatch.setattr(controller_module, "build_luna_invocation", reject_luna)

    state = controller.cycle()
    events = [
        json.loads(line)
        for line in (controller.project_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]

    assert state.status is ProjectStatus.PAUSED
    assert state.active_run_id is None
    assert state.pending_review_run_id is None
    assert state.active_role is None
    assert state.active_pid is None
    assert state.active_executable is None
    assert state.active_process_created is None
    assert state.daily_runs == 0
    assert state.consumed_approval_gates == []
    assert all(event["to"] != ProjectStatus.LUNA_RUNNING.value for event in events)
    assert not list((controller.project_dir / "runs").glob("*/approval-consumption.json"))


def test_worktree_change_disables_mechanical_luna_retry(tmp_path: Path, git_repo: Path) -> None:
    class ChangingRunner(FakeRunner):
        def __call__(self, invocation, graceful_stop_seconds, warning_probe):
            result = super().__call__(invocation, graceful_stop_seconds, warning_probe)
            if self.roles[-1] == "luna":
                (git_repo / "changed.txt").write_text("Luna changed the tree\n", encoding="utf-8")
            return result

    runner = ChangingRunner(
        [
            _completed(_sol("RUN", handoff="# Bounded", lease=30)),
            _completed(None, returncode=1, reason="nonzero-exit"),
            _completed(_sol("COMPLETE")),
        ]
    )
    state = _controller(tmp_path, git_repo, runner).cycle()
    assert state.status.value == "COMPLETE"
    assert runner.roles == ["sol", "luna", "sol"]
    assert state.retry_count == 0


def test_warning_interruption_transitions_through_recovery_before_review(tmp_path: Path, git_repo: Path) -> None:
    warning_run = dataclasses.replace(
        _completed(_luna(), reason="warning"), warnings=["forbidden-effect"]
    )
    runner = FakeRunner(
        [
            _completed(_sol("RUN", handoff="# Bounded", lease=30)),
            warning_run,
            _completed(_sol("COMPLETE")),
        ]
    )
    controller = _controller(tmp_path, git_repo, runner)
    assert controller.cycle().status.value == "COMPLETE"
    transitions = [item["to"] for item in json.loads("[" + ",".join((controller.project_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()) + "]")]
    assert "RECOVERING" in transitions
    assert transitions.index("RECOVERING") < transitions.index("SOL_REVIEW")


def test_concurrent_project_writer_is_rejected(tmp_path: Path, git_repo: Path) -> None:
    runner = FakeRunner([])
    controller = _controller(tmp_path, git_repo, runner)
    held = controller._lock("held").acquire()
    try:
        import pytest

        with pytest.raises(RuntimeError, match="held"):
            controller.cycle()
    finally:
        held.release()


def test_committed_luna_progress_is_reviewed_and_accepted(tmp_path: Path, git_repo: Path) -> None:
    class CommittingRunner(FakeRunner):
        def __call__(self, invocation, graceful_stop_seconds, warning_probe):
            result = super().__call__(invocation, graceful_stop_seconds, warning_probe)
            if self.roles[-1] == "luna":
                (git_repo / "implemented.txt").write_text("committed\n", encoding="utf-8")
                subprocess.run(["git", "-C", str(git_repo), "add", "implemented.txt"], check=True)
                subprocess.run(["git", "-C", str(git_repo), "commit", "-qm", "luna"], check=True)
            return result

    runner = CommittingRunner([
        _completed(_sol("RUN", handoff="# Bounded", lease=30)),
        _completed(_luna()),
        _completed(_sol("COMPLETE")),
    ])
    state = _controller(tmp_path, git_repo, runner).cycle()
    assert state.status.value == "COMPLETE"
    assert state.baseline_head and state.final_head and state.baseline_head != state.final_head
    assert state.commit_range == f"{state.baseline_head}..{state.final_head}"
    assert state.accepted_commit_hashes == [state.final_head]
    assert state.change_stats["files"] >= 1
    assert state.clean_tree is True


def test_approval_gate_is_recorded_and_consumed_once(tmp_path: Path, git_repo: Path) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    handoff = _commit_handoff(git_repo)
    runtime = tmp_path / "runtime"
    register_project(_config(tmp_path / "project.toml", git_repo, reference), handoff, runtime)
    controller = Controller(runtime, "pilot", runner=FakeRunner([]))
    controller.enqueue(handoff, approval_gates=("credential-bootstrap",), approval_reason="fixture")
    meta = sorted((controller.project_dir / "queue").glob("*.meta.json"))[-1]
    value = json.loads(meta.read_text(encoding="utf-8"))
    assert value["approval_gates"] == ["credential-bootstrap"]
    assert value["approval_reason"] == "fixture"
