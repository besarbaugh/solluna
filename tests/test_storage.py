from __future__ import annotations

import json
from pathlib import Path

import pytest

from solluna.contracts import ProjectState, ProjectStatus
from solluna.storage import append_jsonl, atomic_write_json, read_jsonl, read_state


def test_atomic_write_replaces_json_without_temp_residue(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    atomic_write_json(path, {"value": 1})
    atomic_write_json(path, {"value": 2})

    assert json.loads(path.read_text(encoding="utf-8")) == {"value": 2}
    assert list(tmp_path.glob("*.tmp")) == []


def test_append_jsonl_preserves_parseable_append_only_records(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    append_jsonl(path, {"sequence": 1})
    append_jsonl(path, {"sequence": 2})

    assert read_jsonl(path) == [{"sequence": 1}, {"sequence": 2}]


def test_state_round_trip_restores_enums_and_rejects_project_mismatch(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    state = ProjectState(project_id="alpha", status=ProjectStatus.SOL_REVIEW, generation=4)
    atomic_write_json(path, state.to_dict())

    restored = read_state(path, "alpha")
    assert restored.status is ProjectStatus.SOL_REVIEW
    assert restored.generation == 4
    with pytest.raises(ValueError, match="project mismatch"):
        read_state(path, "beta")
