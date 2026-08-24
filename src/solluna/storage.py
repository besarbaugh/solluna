from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

from .contracts import ProjectState, ProjectStatus


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_write_bytes(path: Path, value: bytes, *, replace: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        if not replace and path.exists():
            raise FileExistsError(path)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def append_jsonl(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if "\n" in line or "\r" in line:
        raise ValueError("JSONL records must occupy one physical line")
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(line + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    result: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            try:
                value = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"invalid JSONL record {number} in {path}") from error
            if not isinstance(value, dict):
                raise ValueError(f"JSONL record {number} is not an object")
            result.append(value)
    return result


def read_state(path: Path, expected_project_id: str) -> ProjectState:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("project_id") != expected_project_id:
        raise ValueError("project mismatch")
    unknown = set(data) - set(ProjectState.__dataclass_fields__)
    if unknown:
        raise ValueError(f"unknown state fields: {sorted(unknown)}")
    state = ProjectState()
    for key, value in data.items():
        if key == "status":
            value = ProjectStatus(value)
        setattr(state, key, value)
    if state.daily_tokens <= 0 and not data.get("daily_tokens"):
        metrics_path = path.parent / "metrics.jsonl"
        if metrics_path.exists():
            total = 0
            complete = True
            for entry in read_jsonl(metrics_path):
                raw_input = entry.get("input_tokens")
                raw_output = entry.get("output_tokens")
                if isinstance(raw_input, int) and isinstance(raw_output, int):
                    total += raw_input + raw_output
                else:
                    complete = False
            if complete:
                state.daily_tokens = total
    return state
