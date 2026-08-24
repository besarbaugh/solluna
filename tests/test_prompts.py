from __future__ import annotations

import pytest
from jsonschema import ValidationError

from solluna.prompts import (
    estimate_tokens,
    render_luna_prompt,
    render_sol_review_prompt,
    render_sol_size_prompt,
    validate_checkpoint,
    validate_sol_decision,
)


def _decision(verdict: str, *, handoff: str = "", question: str = "", lease: int | None = 30) -> dict:
    return {
        "schema_version": 1,
        "mode": "review" if verdict != "RUN" else "size",
        "verdict": verdict,
        "lease_minutes": lease,
        "task_class": "small",
        "reason_code": "ok",
        "summary": "bounded",
        "acceptance_findings": [],
        "next_handoff_markdown": handoff,
        "human_question": question,
    }


@pytest.mark.parametrize("verdict", ["RUN", "ACCEPT", "REVISE"])
def test_continuing_sol_decisions_require_bounded_handoff(verdict: str) -> None:
    with pytest.raises(ValueError, match="handoff"):
        validate_sol_decision(_decision(verdict))
    assert validate_sol_decision(_decision(verdict, handoff="# Next\nDo one bounded thing."))["verdict"] == verdict


def test_run_requires_approved_lease_and_complete_forbids_handoff() -> None:
    with pytest.raises(ValueError, match="lease"):
        validate_sol_decision(_decision("RUN", handoff="# Next", lease=45))
    with pytest.raises(ValueError, match="forbidden"):
        validate_sol_decision(_decision("COMPLETE", handoff="# More", lease=None))


def test_blocked_requires_human_question() -> None:
    with pytest.raises(ValueError, match="human question"):
        validate_sol_decision(_decision("BLOCKED", lease=None))
    assert validate_sol_decision(_decision("BLOCKED", question="Approve the external gate?", lease=None))["verdict"] == "BLOCKED"


def test_checkpoint_schema_requires_monotonic_sequence_and_test_evidence() -> None:
    checkpoint = {
        "schema_version": 1,
        "run_id": "run-1",
        "sequence": 1,
        "timestamp_utc": "2026-08-23T12:00:00Z",
        "summary": "Implemented unit",
        "artifacts": ["src/unit.ps1"],
        "tests": [{"command": "Invoke-Pester", "outcome": "passed"}],
        "next_step": "Review",
    }
    assert validate_checkpoint(checkpoint)["sequence"] == 1
    checkpoint["sequence"] = 0
    with pytest.raises(ValidationError):
        validate_checkpoint(checkpoint)


def test_prompt_is_stable_lf_only_and_token_bounded() -> None:
    prompt = render_luna_prompt(
        work_root="C:/fixture",
        read_only_roots="C:/reference",
        deadline="2026-08-23T13:00:00Z",
        handoff="# Task\nFix it.",
        checkpoint_path=".solluna/checkpoint.json",
        run_id="run-exact-123",
        checkpoint_schema='{"sequence":"positive integer"}',
        probe_results="[]",
        execution_policy="Unrestricted host, guest, browser, and network operations are allowed only when the handoff authorizes them.",
        approval_capabilities='{"approved_gates":["credential-bootstrap","rollback"]}',
    )
    assert prompt.startswith("SOL-LUNA ROLE: LUNA\n")
    assert "\r" not in prompt
    assert "run-exact-123" in prompt
    assert '"sequence":"positive integer"' in prompt
    assert "Unrestricted host, guest, browser, and network operations" in prompt
    assert "Never spend money" in prompt
    assert "proceed within that exact authorization" in prompt
    assert "credential-bootstrap" in prompt and "rollback" in prompt
    assert estimate_tokens(prompt) == (len(prompt) + 3) // 4


def test_sizing_prompt_supplies_checkpoint_contract_for_bounded_handoff() -> None:
    prompt = render_sol_size_prompt(
        run_id="run-exact-123",
        checkpoint_path=".solluna/checkpoint.json",
        checkpoint_schema='{"schema_version":1}',
        evidence="{}",
        handoff="# Task",
    )
    assert "run-exact-123" in prompt
    assert ".solluna/checkpoint.json" in prompt
    assert '"schema_version":1' in prompt
    assert "product owner and architect" in prompt
    assert "Do not prewrite implementation code" in prompt
    assert "acceptance criteria" in prompt
    assert "Do not invent optional improvements" in prompt


def test_review_prompt_completes_satisfied_work_without_inventing_backlog() -> None:
    prompt = render_sol_review_prompt(evidence='{"acceptance":"passed"}')

    assert "Use COMPLETE when the current handoff's acceptance criteria are satisfied" in prompt
    assert "Do not invent optional improvements" in prompt
