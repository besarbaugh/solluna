from __future__ import annotations

import json
from pathlib import Path

from solluna.contracts import ProjectConfig, ProjectState, ProjectStatus
from solluna.dashboard import render_dashboard
from solluna.telemetry import (
    RunSnapshot,
    detect_warnings,
    parse_codex_events,
    record_run_metric,
    summarize_history,
    RunMonitor,
)


def test_event_parser_redacts_secrets_extracts_usage_and_keeps_newest_twenty(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    records = [
        {"type": "event", "sequence": index, "password": "hidden"} for index in range(24)
    ] + [{"type": "usage", "usage": {"input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 5, "api_key": "x"}}]
    path.write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")

    summary = parse_codex_events(path)

    assert len(summary.tail_events) == 20
    assert summary.tail_events[0]["sequence"] == 5
    assert summary.tail_events[-1]["usage"]["api_key"] == "[REDACTED]"
    assert summary.usage == {"input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 5}


def test_warning_detection_enforces_all_six_mechanical_rules(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    config = ProjectConfig(project_id="p", work_root=root, read_only_roots=(tmp_path / "ref",))
    snapshot = RunSnapshot(
        project_id="p",
        run_id="r",
        changed_files=201,
        changed_bytes=52_428_801,
        seconds_since_progress=1800,
        normalized_error_counts={"same error": 3},
        changed_paths=(root / "ok", tmp_path / "outside"),
        observed_tokens=300_001,
        external_effect_warning=True,
    )

    assert detect_warnings(snapshot, config) == [
        "stalled",
        "repeated-error",
        "path-outside-root",
        "excessive-change",
        "token-limit",
        "forbidden-effect",
    ]


def test_external_write_policy_does_not_stop_authorized_paths_outside_worktree(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    config = ProjectConfig(
        project_id="p",
        work_root=root,
        read_only_roots=(tmp_path / "ref",),
        external_writes_allowed=True,
        luna_sandbox="danger-full-access",
    )
    snapshot = RunSnapshot(
        project_id="p",
        run_id="r",
        changed_paths=(tmp_path / "authorized-external-path",),
    )

    assert detect_warnings(snapshot, config) == []


def test_history_uses_nearest_rank_p80_and_metric_is_append_only(tmp_path: Path) -> None:
    path = tmp_path / "metrics.jsonl"
    metrics = []
    for index, minutes in enumerate([1, 2, 3, 100, 101]):
        metric = {
            "run_id": str(index),
            "actual_minutes": minutes,
            "input_tokens": 10,
            "cached_input_tokens": 0,
            "output_tokens": 5,
            "exit_reason": "timeout" if index == 4 else "completed",
            "first_pass_acceptance": index < 3,
        }
        record_run_metric(path, metric)
        metrics.append(metric)

    summary = summarize_history(metrics)
    assert summary == {
        "sample_size": 5,
        "median_minutes": 3,
        "p80_minutes": 100,
        "median_tokens": 15,
        "timeout_rate": 0.2,
        "first_pass_rate": 0.6,
    }
    assert len(path.read_text(encoding="utf-8").splitlines()) == 5


def test_dashboard_reports_state_deadline_checkpoint_budgets_and_recent_runs(tmp_path: Path) -> None:
    state = ProjectState(
        project_id="alpha",
        status=ProjectStatus.SOL_REVIEW,
        deadline_utc="2026-08-23T14:00:00Z",
        checkpoint_path=".solluna/checkpoint.json",
        daily_runs=2,
        daily_tokens=1234,
        last_verdict="ACCEPT",
    )
    metrics = [{"run_id": f"r{index}", "exit_reason": "completed", "actual_minutes": index} for index in range(7)]

    markdown = render_dashboard(state, metrics, {"sample_size": 7})

    assert "SOL_REVIEW" in markdown
    assert "2026-08-23T14:00:00Z" in markdown
    assert ".solluna/checkpoint.json" in markdown
    assert "2 runs / 1234 tokens" in markdown
    assert "r2" in markdown and "r6" in markdown and "r1" not in markdown


def test_run_monitor_samples_checkpoint_progress_and_stops_after_true_stall(git_repo: Path, tmp_path: Path) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    config = ProjectConfig(
        project_id="p",
        work_root=git_repo,
        read_only_roots=(reference,),
        progress_sample_seconds=600,
        stalled_progress_seconds=1800,
    )
    clock = [0.0]
    checkpoint = git_repo / ".solluna" / "checkpoint.json"
    monitor = RunMonitor(
        config,
        "run-1",
        tmp_path / "events.jsonl",
        checkpoint,
        clock=lambda: clock[0],
    )
    assert monitor.sample(force=True) is None
    clock[0] = 600
    assert monitor.sample() is None
    checkpoint.parent.mkdir()
    checkpoint.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "run-1",
                "sequence": 1,
                "timestamp_utc": "2026-08-23T12:00:00Z",
                "summary": "progress",
                "artifacts": ["README.md"],
                "tests": [{"command": "tests", "outcome": "passed"}],
                "next_step": "continue",
            }
        ),
        encoding="utf-8",
    )
    clock[0] = 1200
    assert monitor.sample() is None
    assert monitor.checkpoint_sequence == 1
    clock[0] = 3000
    assert monitor.sample() == "stalled"


def test_run_monitor_rejects_malformed_checkpoint_and_forbidden_effect_event(
    git_repo: Path, tmp_path: Path
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    config = ProjectConfig(project_id="p", work_root=git_repo, read_only_roots=(reference,))
    checkpoint = git_repo / ".solluna" / "checkpoint.json"
    checkpoint.parent.mkdir()
    checkpoint.write_text("{}", encoding="utf-8")
    events = tmp_path / "events.jsonl"
    monitor = RunMonitor(config, "run-1", events, checkpoint)
    assert monitor.sample(force=True) == "invalid-checkpoint:schema-pointer"
    checkpoint.unlink()
    events.write_text(json.dumps({"type": "warning", "external_effect_warning": True}) + "\n", encoding="utf-8")
    monitor = RunMonitor(config, "run-1", events, checkpoint)
    assert monitor.sample(force=True) == "forbidden-effect"


def test_run_monitor_requires_a_valid_final_checkpoint(git_repo: Path, tmp_path: Path) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    config = ProjectConfig(project_id="p", work_root=git_repo, read_only_roots=(reference,))
    monitor = RunMonitor(
        config,
        "run-1",
        tmp_path / "events.jsonl",
        git_repo / ".solluna" / "checkpoint.json",
    )
    assert monitor.finalize() == "missing-checkpoint"
