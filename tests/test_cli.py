from __future__ import annotations

import json
from pathlib import Path

from solluna.cli import main

from test_controller import _commit_handoff, _config


def test_cli_registration_status_and_reasoned_unpause_exit_codes(
    tmp_path: Path, git_repo: Path, monkeypatch, capsys
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    handoff = _commit_handoff(git_repo)
    config = _config(tmp_path / "project.toml", git_repo, reference)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    assert main([
        "register", "--config", str(config), "--handoff", str(handoff),
        "--completion-contract", str(git_repo / "completion-contract.json"),
        "--approve-gate", "credential-bootstrap",
        "--approve-gate", "rollback",
        "--approval-reason", "bounded pilot authorization",
    ]) == 0
    meta_path = next(
        (tmp_path / "local" / "SolLuna" / "projects" / "pilot" / "queue").glob("*.meta.json")
    )
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["approval_capability"]["approved_gates"] == ["credential-bootstrap", "rollback"]
    assert main(["status", "pilot", "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["status"] == "PAUSED"
    assert main(["cycle", "pilot", "--once"]) == 2
    assert main(["unpause", "pilot", "--reason", "authorized fixture"]) == 0


def test_cli_all_recovery_returns_zero_when_every_project_is_paused(
    tmp_path: Path, git_repo: Path, monkeypatch
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert main(
        [
            "register",
            "--config",
            str(_config(tmp_path / "project.toml", git_repo, reference)),
            "--handoff",
            str(_commit_handoff(git_repo)),
            "--completion-contract",
            str(git_repo / "completion-contract.json"),
        ]
    ) == 0
    assert main(["recover", "--all", "--once"]) == 0


def test_cli_errors_return_three_without_traceback(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert main(["status", "missing", "--json"]) == 3
    assert "missing" in capsys.readouterr().err


def test_enqueue_requires_reason_for_approval_gate(tmp_path: Path, git_repo: Path, monkeypatch, capsys) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    handoff = _commit_handoff(git_repo)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert main([
        "register", "--config", str(_config(tmp_path / "project.toml", git_repo, reference)),
        "--handoff", str(handoff),
        "--completion-contract", str(git_repo / "completion-contract.json"),
    ]) == 0
    assert main(["enqueue", "pilot", str(handoff), "--approve-gate", "product-key"]) == 3
    assert "approval reason" in capsys.readouterr().err
