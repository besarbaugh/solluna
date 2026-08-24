from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from solluna.evidence import ProbeIntegrityError
from solluna.registry import preflight_project, register_project

from test_controller import _commit_handoff, _config


def test_registration_is_paused_immutable_and_preflights_clean_repo(tmp_path: Path, git_repo: Path) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    handoff = _commit_handoff(git_repo)

    project_dir = register_project(
        _config(tmp_path / "project.toml", git_repo, reference), handoff, tmp_path / "runtime",
        completion_contract=git_repo / "completion-contract.json",
        approval_gates=("credential-bootstrap", "rollback"),
        approval_reason="bounded pilot authorization",
    )
    state = json.loads((project_dir / "state.json").read_text(encoding="utf-8"))
    queued = project_dir / "queue" / "000001-handoff.md"
    meta = json.loads((project_dir / "queue" / "000001-handoff.meta.json").read_text(encoding="utf-8"))

    assert state["status"] == "PAUSED" and state["active_run_id"] is None
    assert queued.read_bytes() == handoff.read_bytes()
    assert meta["sha256"] == hashlib.sha256(handoff.read_bytes()).hexdigest()
    grant = json.loads((project_dir / "approvals" / "root-000001.json").read_text(encoding="utf-8"))
    assert grant == {
        "schema_version": 1,
        "project_id": "pilot",
        "root_sequence": 1,
        "root_handoff_sha256": meta["sha256"],
        "approved_gates": ["credential-bootstrap", "rollback"],
        "reason": "bounded pilot authorization",
    }
    registration = json.loads((project_dir / "registration.json").read_text(encoding="utf-8"))
    assert registration["completion_contract_sha256"] == hashlib.sha256(
        (project_dir / "completion-contract.json").read_bytes()
    ).hexdigest()
    assert preflight_project(project_dir)["ok"] is True


def test_registration_rejects_dirty_worktree_and_unignored_checkpoint(tmp_path: Path, git_repo: Path) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    handoff = _commit_handoff(git_repo)
    (git_repo / "dirty.txt").write_text("dirty", encoding="utf-8")
    with pytest.raises(ValueError, match="clean"):
        register_project(
            _config(tmp_path / "dirty.toml", git_repo, reference), handoff, tmp_path / "runtime",
            completion_contract=git_repo / "completion-contract.json",
        )
    (git_repo / "dirty.txt").unlink()
    (git_repo / ".gitignore").write_text("", encoding="utf-8")
    subprocess.run(["git", "-C", str(git_repo), "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(git_repo), "commit", "-qm", "remove ignore"], check=True)
    with pytest.raises(ValueError, match="checkpoint"):
        register_project(
            _config(tmp_path / "ignore.toml", git_repo, reference), handoff, tmp_path / "runtime2",
            completion_contract=git_repo / "completion-contract.json",
        )


def test_probe_manifest_is_copied_and_drift_fails_preflight(tmp_path: Path, git_repo: Path) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    script = tmp_path / "probe.ps1"
    script.write_text("@{ok=$true}|ConvertTo-Json\n", encoding="utf-8")
    manifest = tmp_path / "probe-manifest.json"
    manifest.write_text(
        json.dumps({"schema_version": 1, "files": [{"path": str(script), "sha256": hashlib.sha256(script.read_bytes()).hexdigest()}]}),
        encoding="utf-8",
    )
    probe_toml = f'''\n[[project.probes]]
name = "status"
script = "{script.as_posix()}"
arguments = ["status"]
manifest = "{manifest.as_posix()}"
'''
    project_dir = register_project(
        _config(tmp_path / "project.toml", git_repo, reference, probes=probe_toml),
        _commit_handoff(git_repo),
        tmp_path / "runtime",
        completion_contract=git_repo / "completion-contract.json",
    )
    assert (project_dir / "probes" / "status.manifest.json").exists()
    script.write_text("@{drift=$true}|ConvertTo-Json\n", encoding="utf-8")
    with pytest.raises(ProbeIntegrityError):
        preflight_project(project_dir)
