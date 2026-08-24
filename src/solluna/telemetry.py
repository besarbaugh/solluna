from __future__ import annotations

import hashlib
import json
import math
import os
import re
import statistics
from datetime import UTC, datetime, timedelta
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import ValidationError

from .contracts import ProjectConfig
from .storage import append_jsonl
from .prompts import validate_checkpoint


_SENSITIVE_KEY = re.compile(r"token|authorization|cookie|password|api_key", re.IGNORECASE)


@dataclass(frozen=True)
class ParsedEvents:
    tail_events: tuple[dict[str, Any], ...]
    usage: dict[str, int]
    normalized_error_counts: dict[str, int]


@dataclass(frozen=True)
class RunSnapshot:
    project_id: str
    run_id: str
    changed_files: int = 0
    changed_bytes: int = 0
    seconds_since_progress: float = 0
    normalized_error_counts: dict[str, int] = field(default_factory=dict)
    changed_paths: tuple[Path, ...] = ()
    observed_tokens: int = 0
    external_effect_warning: bool = False


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if _SENSITIVE_KEY.search(str(key)) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def _normalize_error(message: str) -> str:
    value = message.casefold()
    value = re.sub(r"[a-z]:[/\\][^\s]+", "<path>", value)
    value = re.sub(r"\b\d+\b", "<n>", value)
    return re.sub(r"\s+", " ", value).strip()[:500]


def parse_codex_events(path: Path) -> ParsedEvents:
    events: list[dict[str, Any]] = []
    usage = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    errors: dict[str, int] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                events.append(redact(event))
                event_usage = event.get("usage")
                if isinstance(event_usage, dict):
                    for key in usage:
                        value = event_usage.get(key)
                        if isinstance(value, int) and value >= 0:
                            usage[key] = value
                if event.get("type") in {"error", "item.error"}:
                    message = str(event.get("message") or event.get("error") or "")
                    normalized = _normalize_error(message)
                    if normalized:
                        errors[normalized] = errors.get(normalized, 0) + 1
    return ParsedEvents(tuple(events[-20:]), usage, errors)


def _inside(path: Path, root: Path) -> bool:
    candidate = os.path.normcase(str(path.resolve(strict=False)))
    allowed = os.path.normcase(str(root.resolve(strict=False)))
    try:
        return os.path.commonpath([candidate, allowed]) == allowed
    except ValueError:
        return False


def detect_warnings(snapshot: RunSnapshot, config: ProjectConfig) -> list[str]:
    warnings: list[str] = []
    if snapshot.seconds_since_progress >= config.stalled_progress_seconds:
        warnings.append("stalled")
    if any(count >= 3 for count in snapshot.normalized_error_counts.values()):
        warnings.append("repeated-error")
    if not config.external_writes_allowed and any(
        not _inside(path, config.work_root) for path in snapshot.changed_paths
    ):
        warnings.append("path-outside-root")
    if snapshot.changed_files > config.max_changed_files or snapshot.changed_bytes > config.max_changed_bytes:
        warnings.append("excessive-change")
    if snapshot.observed_tokens > config.max_tokens_per_model_phase:
        warnings.append("token-limit")
    if snapshot.external_effect_warning:
        warnings.append("forbidden-effect")
    return warnings


def record_run_metric(path: Path, metric: dict[str, Any]) -> None:
    append_jsonl(path, metric)


def summarize_history(metrics: list[dict[str, Any]]) -> dict[str, int | float]:
    if not metrics:
        return {
            "sample_size": 0,
            "median_minutes": 0,
            "p80_minutes": 0,
            "median_tokens": 0,
            "timeout_rate": 0,
            "first_pass_rate": 0,
        }
    minutes = sorted(float(item.get("actual_minutes", 0)) for item in metrics)
    tokens = sorted(
        int(item.get("input_tokens", 0))
        + int(item.get("output_tokens", 0))
        for item in metrics
    )
    p80 = minutes[math.ceil(0.8 * len(minutes)) - 1]
    return {
        "sample_size": len(metrics),
        "median_minutes": statistics.median(minutes),
        "p80_minutes": p80,
        "median_tokens": statistics.median(tokens),
        "timeout_rate": sum(item.get("exit_reason") == "timeout" for item in metrics) / len(metrics),
        "first_pass_rate": sum(bool(item.get("first_pass_acceptance")) for item in metrics) / len(metrics),
    }


def git_worktree_digest(root: Path) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain=v2", "-z"],
        check=True,
        capture_output=True,
    )
    return hashlib.sha256(completed.stdout).hexdigest()


def git_head(root: Path) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def git_diff_snapshot(root: Path, baseline: str | None = None) -> tuple[int, int, tuple[Path, ...]]:
    if baseline:
        committed = subprocess.run(
            ["git", "-C", str(root), "diff", "--name-only", baseline, "HEAD"],
            check=True, capture_output=True, text=True,
        ).stdout.splitlines()
    else:
        committed = []
    status = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain=v1", "-z"],
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8", errors="replace")
    names: list[str] = list(committed)
    entries = [entry for entry in status.split("\0") if entry]
    index = 0
    while index < len(entries):
        entry = entries[index]
        names.append(entry[3:])
        if entry[:2] in {"R ", "C ", "RM", "CM"} and index + 1 < len(entries):
            index += 1
        index += 1
    paths = tuple(dict.fromkeys((root / name).resolve(strict=False) for name in names))
    total_bytes = sum(path.stat().st_size for path in paths if path.exists() and path.is_file())
    return len(paths), total_bytes, paths


class RunMonitor:
    def __init__(
        self,
        config: ProjectConfig,
        run_id: str,
        events_path: Path,
        checkpoint_path: Path,
        *,
        clock: Any = time.monotonic,
    ):
        self.config = config
        self.run_id = run_id
        self.events_path = events_path
        self.checkpoint_path = checkpoint_path
        self.clock = clock
        now = float(clock())
        self.last_sample = float("-inf")
        self.last_progress = now
        self.checkpoint_sequence = 0
        self._checkpoint_digest: str | None = None
        self._worktree_digest = git_worktree_digest(config.work_root)

    def _checkpoint(self) -> str | None:
        if not self.checkpoint_path.exists():
            return None
        try:
            content = self.checkpoint_path.read_bytes()
            if content.startswith(b"\xef\xbb\xbf"):
                return "invalid-checkpoint:bom"
            digest = hashlib.sha256(content).hexdigest()
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError:
                return "invalid-checkpoint:invalid-utf8"
            try:
                value = validate_checkpoint(json.loads(text))
            except json.JSONDecodeError:
                return "invalid-checkpoint:malformed-json"
            except Exception:
                return "invalid-checkpoint:schema-pointer"
            if value["run_id"] != self.run_id:
                return "invalid-checkpoint:run-id-mismatch"
            sequence = int(value["sequence"])
            try:
                timestamp = value["timestamp_utc"].rstrip("Z") + "+00:00"
                parsed = datetime.fromisoformat(timestamp)
            except (TypeError, ValueError, AttributeError):
                return "invalid-checkpoint:timestamp-error"
            if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
                return "invalid-checkpoint:timestamp-error"
            if self._checkpoint_digest is not None and digest != self._checkpoint_digest and sequence <= self.checkpoint_sequence:
                return "invalid-checkpoint:nonmonotonic-sequence"
            if sequence < self.checkpoint_sequence:
                return "invalid-checkpoint:nonmonotonic-sequence"
            if sequence > self.checkpoint_sequence:
                self.checkpoint_sequence = sequence
                self.last_progress = float(self.clock())
            self._checkpoint_digest = digest
            return None
        except (OSError, ValidationError, ValueError, TypeError):
            return "invalid-checkpoint:missing-data"

    def sample(self, *, force: bool = False) -> str | None:
        now = float(self.clock())
        if not force and now - self.last_sample < self.config.progress_sample_seconds:
            return None
        self.last_sample = now
        checkpoint_warning = self._checkpoint()
        if checkpoint_warning:
            return checkpoint_warning
        worktree_digest = git_worktree_digest(self.config.work_root)
        if worktree_digest != self._worktree_digest:
            self._worktree_digest = worktree_digest
            self.last_progress = now
        parsed = parse_codex_events(self.events_path)
        external_effect = any(
            event.get("external_effect_warning") is True
            or event.get("warning") == "forbidden-effect"
            for event in parsed.tail_events
        )
        event_paths: list[Path] = []
        for event in parsed.tail_events:
            if event.get("type") in {"file_change", "file.changed"} and isinstance(event.get("path"), str):
                event_paths.append(Path(event["path"]))
        changed_files, changed_bytes, changed_paths = git_diff_snapshot(self.config.work_root)
        snapshot = RunSnapshot(
            project_id=self.config.project_id,
            run_id=self.run_id,
            changed_files=changed_files,
            changed_bytes=changed_bytes,
            seconds_since_progress=now - self.last_progress,
            normalized_error_counts=parsed.normalized_error_counts,
            changed_paths=tuple([*changed_paths, *event_paths]),
            observed_tokens=parsed.usage["input_tokens"] + parsed.usage["output_tokens"],
            external_effect_warning=external_effect,
        )
        warnings = detect_warnings(snapshot, self.config)
        return warnings[0] if warnings else None

    def finalize(self) -> str | None:
        warning = self.sample(force=True)
        if warning:
            return warning
        if not self.checkpoint_path.exists() or self.checkpoint_sequence < 1:
            return "missing-checkpoint"
        return None
