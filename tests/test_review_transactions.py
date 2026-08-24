from __future__ import annotations

import json
import subprocess

import pytest

from solluna.controller import Controller

from test_controller import FakeRunner, _completed, _controller, _luna, _sol


@pytest.mark.parametrize(
    "crash_stage",
    [
        "before_continuation_persistence",
        "before_state_replacement",
        "after_state_replacement",
    ],
)
def test_restart_finishes_exact_prepared_accept_without_duplicate_effects(
    tmp_path, git_repo, monkeypatch, crash_stage
) -> None:
    class CommittingRunner(FakeRunner):
        def __call__(self, invocation, graceful_stop_seconds, warning_probe):
            result = super().__call__(invocation, graceful_stop_seconds, warning_probe)
            if self.roles[-1] == "luna":
                (git_repo / "transaction-progress.txt").write_text("one commit\n", encoding="utf-8")
                subprocess.run(["git", "-C", str(git_repo), "add", "transaction-progress.txt"], check=True)
                subprocess.run(["git", "-C", str(git_repo), "commit", "-qm", "transaction progress"], check=True)
            return result

    runner = CommittingRunner(
        [
            _completed(_sol("RUN", handoff="# Bounded\nDo it.", lease=30)),
            _completed(_luna("partial")),
            _completed(_sol("ACCEPT", handoff="# Continuation\nFinish the bounded task.")),
        ]
    )
    controller = _controller(
        tmp_path,
        git_repo,
        runner,
        approval_gates=("credential-bootstrap", "rollback"),
        approval_reason="bounded pilot authorization",
    )
    raised = False

    def crash_once(stage: str) -> None:
        nonlocal raised
        if stage == crash_stage and not raised:
            raised = True
            raise RuntimeError(f"simulated crash: {stage}")

    monkeypatch.setattr(controller, "_transaction_fault", crash_once)
    with pytest.raises(RuntimeError, match="simulated crash"):
        controller.cycle()

    recovered = Controller(controller.runtime_root, "pilot", runner=FakeRunner([])).recover()
    recovered_again = Controller(controller.runtime_root, "pilot", runner=FakeRunner([])).recover()

    assert recovered.status.value == "IDLE"
    assert recovered_again.to_dict() == recovered.to_dict()
    assert recovered.queue_cursor == 1
    assert recovered.queue_sequence == 2
    assert recovered.accepted_commit_hashes == [recovered.final_head]
    assert len(list((controller.project_dir / "queue").glob("*.md"))) == 2
    assert len(list((controller.project_dir / "queue").glob("*.meta.json"))) == 2
    assert len(list((controller.project_dir / "review-transactions").glob("*.prepared.json"))) == 1
    assert len(list((controller.project_dir / "review-transactions").glob("*.applied.json"))) == 1
    assert len(list((controller.project_dir / "runs").glob("*/acceptance.json"))) == 1
    events = [
        json.loads(line)
        for line in (controller.project_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    transaction_events = [event for event in events if event.get("review_transaction_id")]
    assert len(transaction_events) == 1


def test_conflicting_state_during_prepared_review_pauses_without_consuming_queue(
    tmp_path, git_repo, monkeypatch
) -> None:
    controller = _controller(
        tmp_path,
        git_repo,
        FakeRunner(
            [
                _completed(_sol("RUN", handoff="# Bounded", lease=30)),
                _completed(_luna("partial")),
                _completed(_sol("ACCEPT", handoff="# Continue")),
            ]
        ),
    )

    def crash(stage: str) -> None:
        if stage == "before_state_replacement":
            raise RuntimeError("simulated crash")

    monkeypatch.setattr(controller, "_transaction_fault", crash)
    with pytest.raises(RuntimeError):
        controller.cycle()

    state_path = controller.state_path
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["generation"] += 1
    state_path.write_text(json.dumps(state), encoding="utf-8")

    recovered = Controller(controller.runtime_root, "pilot", runner=FakeRunner([])).recover()
    recovered_again = Controller(controller.runtime_root, "pilot", runner=FakeRunner([])).recover()

    assert recovered.status.value == "PAUSED"
    assert recovered_again.to_dict() == recovered.to_dict()
    assert recovered.queue_cursor == 0
    assert recovered.review_required is True
    assert "transaction state conflict" in recovered.last_error
    assert len(list((controller.project_dir / "review-transactions").glob("*.conflicted.json"))) == 1
