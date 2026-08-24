from __future__ import annotations

import json

from solluna.contracts import ProjectState, ProjectStatus
from solluna.controller import Controller


def _bare_controller(tmp_path) -> Controller:
    runtime = tmp_path / "runtime"
    project_dir = runtime / "projects" / "pilot"
    project_dir.mkdir(parents=True)

    controller = object.__new__(Controller)
    controller.runtime_root = runtime
    controller.project_id = "pilot"
    controller.project_dir = project_dir
    return controller


def test_approved_sizing_can_enter_ready(tmp_path) -> None:
    controller = _bare_controller(tmp_path)
    state = ProjectState(project_id="pilot", status=ProjectStatus.SOL_SIZING)

    controller._transition(state, ProjectStatus.READY, "approved 30-minute lease")

    saved = json.loads(controller.state_path.read_text(encoding="utf-8"))
    assert saved["status"] == ProjectStatus.READY.value


def test_blocked_sizing_retires_the_active_queue_item(tmp_path) -> None:
    controller = _bare_controller(tmp_path)
    decision = {
        "verdict": "BLOCKED",
        "human_question": "Provide the PowerShell 7 executable path.",
    }
    state = ProjectState(
        project_id="pilot",
        status=ProjectStatus.SOL_SIZING,
        active_run_id="run-2",
        active_role="sol-size",
        pending_review_run_id="run-2",
        queue_sequence=2,
        queue_cursor=1,
    )

    result = controller._apply_sizing_blocked(state, decision, 2)

    assert result.status is ProjectStatus.PAUSED
    assert result.queue_cursor == 2
    assert result.active_run_id is None
    assert result.pending_review_run_id is None
    assert result.active_role is None
    assert result.last_verdict == "BLOCKED"
    assert result.last_verdict_payload == decision
    assert result.last_error == decision["human_question"]


def test_complete_acceptance_uses_the_completed_luna_result(tmp_path) -> None:
    controller = _bare_controller(tmp_path)
    state = ProjectState(
        project_id="pilot",
        status=ProjectStatus.SOL_REVIEW,
        active_run_id="run-3",
        baseline_head="abc123",
        final_head="abc123",
        clean_tree=True,
        checkpoint_sequence=2,
        last_verification_payload={"focused_passed": True, "full_passed": True},
    )
    decision = {"verdict": "COMPLETE"}
    luna_result = {"status": "complete"}

    result = controller._apply_review_decision(
        state,
        decision,
        3,
        luna_result=luna_result,
    )

    assert result.status is ProjectStatus.COMPLETE
    assert result.last_rejection_reason is None
