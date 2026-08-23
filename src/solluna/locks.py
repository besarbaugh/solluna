from __future__ import annotations

import json
import os
import shutil
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psutil

from .processes import ProcessIdentity, process_matches
from .storage import atomic_write_json


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class ProjectLock:
    def __init__(self, path: Path, project_id: str, run_id: str):
        self.path = path
        self.project_id = project_id
        self.run_id = run_id
        self.owned = False

    def _owner_is_live(self) -> bool:
        try:
            owner = json.loads((self.path / "owner.json").read_text(encoding="utf-8"))
            identity = ProcessIdentity(
                pid=int(owner["pid"]),
                executable=str(owner["executable"]),
                created=float(owner["process_created"]),
            )
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            return True
        return process_matches(identity)

    def acquire(self) -> "ProjectLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        reclaimed = False
        while True:
            try:
                self.path.mkdir()
                break
            except FileExistsError:
                if reclaimed or self._owner_is_live():
                    raise RuntimeError(f"lock is held: {self.path}")
                stale = self.path.with_name(
                    f"{self.path.name}.stale-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex}"
                )
                try:
                    self.path.rename(stale)
                except OSError as error:
                    raise RuntimeError(f"lock is held: {self.path}") from error
                reclaimed = True
        try:
            process = psutil.Process(os.getpid())
            owner = {
                "schema_version": 1,
                "project_id": self.project_id,
                "run_id": self.run_id,
                "pid": process.pid,
                "process_created": process.create_time(),
                "executable": process.exe() or sys.executable,
                "acquired_utc": _utc_now(),
            }
            atomic_write_json(self.path / "owner.json", owner)
            self.owned = True
            return self
        except Exception:
            shutil.rmtree(self.path, ignore_errors=True)
            raise

    def release(self) -> None:
        if not self.owned or not self.path.exists():
            return
        try:
            owner = json.loads((self.path / "owner.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if owner.get("run_id") != self.run_id:
            return
        (self.path / "owner.json").unlink()
        try:
            self.path.rmdir()
        except OSError:
            return
        self.owned = False

    def __enter__(self) -> "ProjectLock":
        return self.acquire()

    def __exit__(self, *_: object) -> None:
        self.release()
