from __future__ import annotations

import json
from pathlib import Path

import pytest

from solluna.locks import ProjectLock


def test_live_lock_rejects_competing_writer_and_owner_can_release(tmp_path: Path) -> None:
    path = tmp_path / "project.lock"
    first = ProjectLock(path, "alpha", "run-one").acquire()
    try:
        with pytest.raises(RuntimeError, match="held"):
            ProjectLock(path, "alpha", "run-two").acquire()
        ProjectLock(path, "alpha", "not-owner").release()
        assert path.exists()
    finally:
        first.release()
    assert not path.exists()


def test_dead_owner_is_renamed_and_reclaimed_without_deletion(tmp_path: Path) -> None:
    path = tmp_path / "project.lock"
    path.mkdir()
    (path / "owner.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "project_id": "alpha",
                "run_id": "dead-run",
                "pid": 2_000_000_000,
                "process_created": 1.0,
                "executable": "C:/missing.exe",
                "acquired_utc": "2026-08-23T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    lock = ProjectLock(path, "alpha", "new-run").acquire()
    try:
        assert json.loads((path / "owner.json").read_text(encoding="utf-8"))["run_id"] == "new-run"
        assert len(list(tmp_path.glob("project.lock.stale-*"))) == 1
    finally:
        lock.release()
