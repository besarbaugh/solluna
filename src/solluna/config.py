from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any

from .contracts import APPROVED_LEASES, EvidenceProbe, ProjectConfig, ProjectStatus


_TOP_LEVEL_KEYS = {"schema_version", "project"}
_PROJECT_KEYS = {
    "project_id",
    "work_root",
    "read_only_roots",
    "initial_status",
    "external_writes_allowed",
    "luna_sandbox",
    "web_search_enabled",
    "spending_allowed",
    "luna_model",
    "sol_model",
    "reasoning_effort",
    "lease_options",
    "hard_lease_minutes",
    "monitor_interval_seconds",
    "progress_sample_seconds",
    "stalled_progress_seconds",
    "graceful_stop_seconds",
    "max_changed_files",
    "max_changed_bytes",
    "max_runs_per_day",
    "max_tokens_per_day",
    "max_tokens_per_run",
    "checkpoint_path",
    "probes",
}
_REQUIRED_PROJECT_KEYS = _PROJECT_KEYS - {"probes"}
_POSITIVE_LIMITS = {
    "monitor_interval_seconds",
    "progress_sample_seconds",
    "stalled_progress_seconds",
    "graceful_stop_seconds",
    "max_changed_files",
    "max_changed_bytes",
    "max_runs_per_day",
    "max_tokens_per_day",
    "max_tokens_per_run",
}
_PROBE_KEYS = {"name", "script", "arguments", "manifest"}


def default_runtime_root() -> Path:
    value = os.environ.get("LOCALAPPDATA")
    if not value:
        raise RuntimeError("LOCALAPPDATA is required on Windows")
    return Path(value).resolve() / "SolLuna"


def _strict_keys(value: dict[str, Any], allowed: set[str], context: str) -> None:
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"unknown {context} keys: {sorted(unknown)}")


def _paths_overlap(paths: tuple[Path, ...]) -> bool:
    for index, first in enumerate(paths):
        for second in paths[index + 1 :]:
            if first == second or first in second.parents or second in first.parents:
                return True
    return False


def load_project_config(path: Path) -> ProjectConfig:
    with path.resolve(strict=True).open("rb") as stream:
        raw = tomllib.load(stream)
    _strict_keys(raw, _TOP_LEVEL_KEYS, "top-level")
    if raw.get("schema_version") != 1 or not isinstance(raw.get("project"), dict):
        raise ValueError("configuration schema_version must be 1")
    project = raw["project"]
    _strict_keys(project, _PROJECT_KEYS, "project")
    missing = _REQUIRED_PROJECT_KEYS - set(project)
    if missing:
        raise ValueError(f"missing configuration keys: {sorted(missing)}")

    project_id = project["project_id"]
    if not isinstance(project_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", project_id):
        raise ValueError("project_id must be a lowercase slug")
    work_root = Path(project["work_root"]).resolve(strict=True)
    read_only_roots = tuple(Path(item).resolve(strict=True) for item in project["read_only_roots"])
    if not read_only_roots:
        raise ValueError("at least one read-only root is required")
    if _paths_overlap((work_root, *read_only_roots)):
        raise ValueError("writable and read-only roots overlap")
    if project["initial_status"] != "PAUSED":
        raise ValueError("projects must register PAUSED")
    if not isinstance(project["external_writes_allowed"], bool):
        raise ValueError("external_writes_allowed must be boolean")
    luna_sandbox = project["luna_sandbox"]
    if luna_sandbox not in {"workspace-write", "danger-full-access"}:
        raise ValueError("luna_sandbox must be workspace-write or danger-full-access")
    if project["external_writes_allowed"] != (luna_sandbox == "danger-full-access"):
        raise ValueError("external writes require danger-full-access and vice versa")
    if not isinstance(project["web_search_enabled"], bool):
        raise ValueError("web_search_enabled must be boolean")
    if project["spending_allowed"] is not False:
        raise ValueError("external spending is forbidden")
    leases = tuple(project["lease_options"])
    if leases != APPROVED_LEASES or project["hard_lease_minutes"] != 240:
        raise ValueError("invalid lease policy")
    for name in _POSITIVE_LIMITS:
        value = project[name]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    if project["monitor_interval_seconds"] != 2:
        raise ValueError("process polling must be 2 seconds")
    if project["progress_sample_seconds"] != 600:
        raise ValueError("progress sampling must be 600 seconds")
    if project["stalled_progress_seconds"] != 1800:
        raise ValueError("stall threshold must be 1800 seconds")
    if project["graceful_stop_seconds"] != 120:
        raise ValueError("graceful shutdown must be 120 seconds")
    if project["luna_model"] != "gpt-5.6-luna" or project["sol_model"] != "gpt-5.6-sol":
        raise ValueError("role models are fixed")

    checkpoint = Path(project["checkpoint_path"])
    if checkpoint.is_absolute() or ".." in checkpoint.parts:
        raise ValueError("checkpoint_path must be relative to work_root")

    probes: list[EvidenceProbe] = []
    seen: set[str] = set()
    for item in project.get("probes", []):
        if not isinstance(item, dict):
            raise ValueError("probe must be a table")
        _strict_keys(item, _PROBE_KEYS, "probe")
        if set(item) != _PROBE_KEYS:
            raise ValueError("probe requires name, script, arguments, and manifest")
        name = item["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name) or name in seen:
            raise ValueError("probe names must be unique lowercase slugs")
        seen.add(name)
        arguments = tuple(item["arguments"])
        if not all(isinstance(argument, str) and argument for argument in arguments):
            raise ValueError("probe arguments must be nonempty strings")
        probes.append(
            EvidenceProbe(
                name=name,
                script=Path(item["script"]).resolve(strict=True),
                arguments=arguments,
                manifest=Path(item["manifest"]).resolve(strict=True),
            )
        )

    values = {key: project[key] for key in _POSITIVE_LIMITS}
    return ProjectConfig(
        project_id=project_id,
        work_root=work_root,
        read_only_roots=read_only_roots,
        initial_status=ProjectStatus.PAUSED,
        external_writes_allowed=project["external_writes_allowed"],
        luna_sandbox=luna_sandbox,
        web_search_enabled=project["web_search_enabled"],
        spending_allowed=False,
        luna_model=project["luna_model"],
        sol_model=project["sol_model"],
        reasoning_effort=project["reasoning_effort"],
        lease_options=leases,
        hard_lease_minutes=240,
        checkpoint_path=checkpoint,
        probes=tuple(probes),
        **values,
    )
