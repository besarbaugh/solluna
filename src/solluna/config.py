from __future__ import annotations

import dataclasses
import os
import re
import tomllib
from pathlib import Path
from typing import Any

from .contracts import (
    APPROVED_LEASES,
    EvidenceProbe,
    ProjectConfig,
    ProjectStatus,
    ProjectVerification,
    VerificationSuite,
)


def default_runtime_root() -> Path:
    value = os.environ.get("LOCALAPPDATA")
    if not value:
        raise RuntimeError("LOCALAPPDATA is required on Windows")
    return Path(value).resolve() / "SolLuna"


TOP_LEVEL_KEYS = {"schema_version", "project"}
REQUIRED_V1 = {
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
}
OPTIONAL_V1 = {"probes"}
KEYS_V1 = REQUIRED_V1 | OPTIONAL_V1
REQUIRED_V2 = {
    "project_id",
    "work_root",
    "read_only_roots",
    "initial_status",
    "external_writes_allowed",
    "luna_permission_profile",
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
    "max_luna_starts_per_day",
    "mandatory_review_reserve_tokens",
    "max_tokens_per_day",
    "max_tokens_per_model_phase",
    "checkpoint_path",
    "verification",
}
OPTIONAL_V2 = {"probes"}
KEYS_V2 = REQUIRED_V2 | OPTIONAL_V2

PROBE_KEYS = {"name", "script", "arguments", "manifest"}
VERIFICATION_KEYS = {
    "adapter",
    "powershell_command",
    "powershell_major",
    "pester_version",
    "probe_timeout_seconds",
    "suites",
}
VERIFICATION_SUITE_KEYS = {"id", "paths", "full_name_filters", "timeout_seconds"}


def _strict_keys(value: dict[str, Any], allowed: set[str], context: str) -> None:
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"unknown {context} keys: {sorted(unknown)}")


def _required_fields(project: dict[str, Any], fields: set[str], *, optional: set[str]) -> None:
    for key in sorted(fields - optional):
        if key not in project:
            raise ValueError(f"missing configuration key: {key}")


def _load_text(path: Path) -> dict[str, Any]:
    with path.resolve(strict=True).open("rb") as stream:
        return tomllib.load(stream)


def _paths_overlap(values: tuple[Path, ...]) -> bool:
    for index, first in enumerate(values):
        for second in values[index + 1 :]:
            if first == second or first in second.parents or second in first.parents:
                return True
    return False


def _as_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return int(value)


def _as_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _load_probes(raw_probes: list[dict[str, Any]], config_dir: Path) -> tuple[EvidenceProbe, ...]:
    probes: list[EvidenceProbe] = []
    seen: set[str] = set()
    for item in raw_probes:
        if not isinstance(item, dict):
            raise ValueError("probe must be a table")
        _strict_keys(item, set(PROBE_KEYS), "probe")
        for key in PROBE_KEYS:
            if key not in item:
                raise ValueError("probe requires name, script, arguments, and manifest")
        name = _as_str(item["name"], "probe.name")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name):
            raise ValueError("probe names must be lowercase slugs")
        if name in seen:
            raise ValueError("probe names must be unique")
        seen.add(name)

        script = Path(item["script"])
        manifest = Path(item["manifest"])
        if not script.is_absolute():
            script = (config_dir / script).resolve()
        else:
            script = script.resolve()
        if not manifest.is_absolute():
            manifest = (config_dir / manifest).resolve()
        else:
            manifest = manifest.resolve()
        arguments = item["arguments"]
        if not isinstance(arguments, list) or not arguments or not all(
            isinstance(argument, str) and argument.strip() for argument in arguments
        ):
            raise ValueError("probe arguments must be non-empty strings")
        probes.append(
            EvidenceProbe(
                name=name,
                script=script,
                arguments=tuple(arguments),
                manifest=manifest,
            )
        )
    return tuple(probes)


def _validate_verification(work_root: Path, project: dict[str, Any]) -> ProjectVerification:
    if not isinstance(project, dict):
        raise ValueError("project.verification must be a table")
    _strict_keys(project, set(VERIFICATION_KEYS), "verification")
    if project["adapter"] != "pester":
        raise ValueError("verification.adapter must be pester")
    powershell_major = _as_int(project["powershell_major"], "verification.powershell_major")
    if powershell_major != 7:
        raise ValueError("verification.powershell_major must be 7")
    powershell_command = _as_str(project["powershell_command"], "verification.powershell_command")
    pester_version = _as_str(project["pester_version"], "verification.pester_version")
    if pester_version != "5.6.1":
        raise ValueError("verification.pester_version must be 5.6.1")
    probe_timeout = _as_int(project["probe_timeout_seconds"], "verification.probe_timeout_seconds")

    suites_raw = project["suites"]
    if not isinstance(suites_raw, list) or len(suites_raw) != 2:
        raise ValueError("project.verification.suites must contain exactly 2 suites")
    suites: list[VerificationSuite] = []
    seen_ids: set[str] = set()
    for raw_suite in suites_raw:
        if not isinstance(raw_suite, dict):
            raise ValueError("verification suite must be a table")
        _strict_keys(raw_suite, set(VERIFICATION_SUITE_KEYS), "verification.suite")
        for key in VERIFICATION_SUITE_KEYS:
            if key not in raw_suite:
                raise ValueError("verification suite requires id, paths, full_name_filters, timeout_seconds")
        suite_id = _as_str(raw_suite["id"], "verification.suite.id")
        if suite_id not in {"focused", "full"}:
            raise ValueError("verification suite id must be focused or full")
        if suite_id in seen_ids:
            raise ValueError("verification suite ids must be unique")
        seen_ids.add(suite_id)

        raw_paths = raw_suite["paths"]
        if not isinstance(raw_paths, list) or not raw_paths:
            raise ValueError("verification suite.paths must be a non-empty list")
        paths: list[Path] = []
        for raw_path in raw_paths:
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError("verification suite path must be a non-empty string")
            candidate = (work_root / raw_path).resolve() if not Path(raw_path).is_absolute() else Path(raw_path).resolve()
            try:
                candidate.relative_to(work_root)
            except ValueError as error:
                raise ValueError("verification suite paths must be inside work_root") from error
            paths.append(candidate)

        raw_filters = raw_suite["full_name_filters"]
        if not isinstance(raw_filters, list):
            raise ValueError("verification suite full_name_filters must be a list")
        filters: list[str] = []
        for raw_filter in raw_filters:
            pattern = _as_str(raw_filter, "verification.suite.full_name_filters")
            if pattern in {"**", "*", ""}:
                raise ValueError("invalid verification full_name_filter")
            filters.append(pattern)

        timeout_seconds = _as_int(raw_suite["timeout_seconds"], "verification.suite.timeout_seconds")
        if timeout_seconds <= 0:
            raise ValueError("verification suite.timeout_seconds must be positive")
        suites.append(
            VerificationSuite(
                id=suite_id,
                paths=tuple(paths),
                full_name_filters=tuple(filters),
                timeout_seconds=timeout_seconds,
            )
        )
    if {item.id for item in suites} != {"focused", "full"}:
        raise ValueError("must declare exactly one focused and one full verification suite")
    return ProjectVerification(
        adapter="pester",
        powershell_command=powershell_command,
        powershell_major=powershell_major,
        pester_version=pester_version,
        probe_timeout_seconds=probe_timeout,
        suites=tuple(suites),
    )


def _load_common(
    project: dict[str, Any],
    *,
    schema_version: int,
    config_path: Path,
) -> ProjectConfig:
    project_id = _as_str(project["project_id"], "project_id")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", project_id):
        raise ValueError("project_id must be a lowercase slug")
    initial_status = _as_str(project["initial_status"], "initial_status")
    if initial_status != "PAUSED":
        raise ValueError("projects must register PAUSED")
    work_root = Path(project["work_root"]).resolve(strict=True)
    if not isinstance(project["read_only_roots"], list) or not project["read_only_roots"]:
        raise ValueError("read_only_roots must be a non-empty list")
    try:
        read_only_roots = tuple(Path(item).resolve(strict=True) for item in project["read_only_roots"])
    except TypeError as error:
        raise ValueError("read_only_roots must be a list of paths") from error
    if not read_only_roots:
        raise ValueError("read_only_roots must contain at least one entry")
    if _paths_overlap((work_root, *read_only_roots)):
        raise ValueError("writable and read-only roots overlap")

    external_writes_allowed = project["external_writes_allowed"]
    if not isinstance(external_writes_allowed, bool):
        raise ValueError("external_writes_allowed must be boolean")
    web_search_enabled = project["web_search_enabled"]
    if not isinstance(web_search_enabled, bool):
        raise ValueError("web_search_enabled must be boolean")
    if project["spending_allowed"] is not False:
        raise ValueError("spending_allowed must be false")

    if project["luna_model"] != "gpt-5.6-luna":
        raise ValueError("luna_model must be gpt-5.6-luna")
    if project["sol_model"] != "gpt-5.6-sol":
        raise ValueError("sol_model must be gpt-5.6-sol")

    hard_lease_minutes = _as_int(project["hard_lease_minutes"], "hard_lease_minutes")
    if hard_lease_minutes != 240:
        raise ValueError("hard_lease_minutes must be 240")

    if tuple(project["lease_options"]) != APPROVED_LEASES:
        raise ValueError("lease_options must be the approved set")

    monitor_interval_seconds = _as_int(project["monitor_interval_seconds"], "monitor_interval_seconds")
    if monitor_interval_seconds != 2:
        raise ValueError("monitor_interval_seconds must be 2")
    progress_sample_seconds = _as_int(project["progress_sample_seconds"], "progress_sample_seconds")
    if progress_sample_seconds != 600:
        raise ValueError("progress_sample_seconds must be 600")
    stalled_progress_seconds = _as_int(project["stalled_progress_seconds"], "stalled_progress_seconds")
    if stalled_progress_seconds != 1800:
        raise ValueError("stalled_progress_seconds must be 1800")
    graceful_stop_seconds = _as_int(project["graceful_stop_seconds"], "graceful_stop_seconds")
    if graceful_stop_seconds != 120:
        raise ValueError("graceful_stop_seconds must be 120")

    max_changed_files = _as_int(project["max_changed_files"], "max_changed_files")
    max_changed_bytes = _as_int(project["max_changed_bytes"], "max_changed_bytes")

    max_tokens_per_day = _as_int(project["max_tokens_per_day"], "max_tokens_per_day")
    if schema_version == 1:
        max_luna_starts_per_day = _as_int(project["max_runs_per_day"], "max_runs_per_day")
        max_tokens_per_model_phase = _as_int(project["max_tokens_per_run"], "max_tokens_per_run")
        mandatory_review_reserve_tokens = 300_000
    else:
        max_luna_starts_per_day = _as_int(
            project["max_luna_starts_per_day"], "max_luna_starts_per_day"
        )
        max_tokens_per_model_phase = _as_int(
            project["max_tokens_per_model_phase"], "max_tokens_per_model_phase"
        )
        mandatory_review_reserve_tokens = _as_int(
            project["mandatory_review_reserve_tokens"], "mandatory_review_reserve_tokens"
        )

    if max_tokens_per_day <= mandatory_review_reserve_tokens:
        raise ValueError("mandatory_review_reserve_tokens must be less than max_tokens_per_day")
    if max_luna_starts_per_day <= 0:
        raise ValueError("max_luna_starts_per_day must be positive")
    if max_tokens_per_model_phase <= 0:
        raise ValueError("max_tokens_per_model_phase must be positive")
    if mandatory_review_reserve_tokens < 0:
        raise ValueError("mandatory_review_reserve_tokens must be nonnegative")

    checkpoint = Path(project["checkpoint_path"])
    if checkpoint.is_absolute() or ".." in checkpoint.parts:
        raise ValueError("checkpoint_path must be relative to work_root")
    checkpoint_path = checkpoint

    raw_probes = project.get("probes", [])
    if not isinstance(raw_probes, list):
        raise ValueError("probes must be a list")
    probes = _load_probes(raw_probes, config_path)

    return ProjectConfig(
        project_id=project_id,
        work_root=work_root,
        read_only_roots=read_only_roots,
        initial_status=ProjectStatus.PAUSED,
        external_writes_allowed=external_writes_allowed,
        web_search_enabled=web_search_enabled,
        spending_allowed=False,
        luna_model=project["luna_model"],
        sol_model=project["sol_model"],
        reasoning_effort=_as_str(project["reasoning_effort"], "reasoning_effort"),
        lease_options=tuple(project["lease_options"]),
        hard_lease_minutes=hard_lease_minutes,
        monitor_interval_seconds=monitor_interval_seconds,
        progress_sample_seconds=progress_sample_seconds,
        stalled_progress_seconds=stalled_progress_seconds,
        graceful_stop_seconds=graceful_stop_seconds,
        max_changed_files=max_changed_files,
        max_changed_bytes=max_changed_bytes,
        max_luna_starts_per_day=max_luna_starts_per_day,
        max_tokens_per_day=max_tokens_per_day,
        max_tokens_per_model_phase=max_tokens_per_model_phase,
        mandatory_review_reserve_tokens=mandatory_review_reserve_tokens,
        max_runs_per_day=max_luna_starts_per_day,
        max_tokens_per_run=max_tokens_per_model_phase,
        checkpoint_path=checkpoint_path,
        probes=probes,
        schema_version=schema_version,
    )


def _load_v1(project: dict[str, Any], path: Path) -> ProjectConfig:
    _strict_keys(project, KEYS_V1, "project")
    _required_fields(project, REQUIRED_V1, optional=OPTIONAL_V1)
    sandbox = _as_str(project["luna_sandbox"], "luna_sandbox")
    if sandbox not in {"workspace-write", "danger-full-access"}:
        raise ValueError("luna_sandbox must be workspace-write or danger-full-access")
    if project["external_writes_allowed"] != (sandbox == "danger-full-access"):
        raise ValueError("external_writes_allowed and luna_sandbox are inconsistent")
    common = _load_common(project, schema_version=1, config_path=path.parent)
    return dataclasses.replace(
        common,
        luna_permission_profile=":danger-full-access" if sandbox == "danger-full-access" else ":workspace",
        luna_sandbox=sandbox,
    )


def _load_v2(project: dict[str, Any], path: Path) -> ProjectConfig:
    _strict_keys(project, KEYS_V2, "project")
    _required_fields(project, REQUIRED_V2, optional=OPTIONAL_V2)
    profile = _as_str(project["luna_permission_profile"], "luna_permission_profile")
    if profile not in {":workspace", ":danger-full-access"}:
        raise ValueError("luna_permission_profile must be :workspace or :danger-full-access")
    if project["external_writes_allowed"] != (profile == ":danger-full-access"):
        raise ValueError("external_writes_allowed and luna_permission_profile are inconsistent")
    common = _load_common(project, schema_version=2, config_path=path.parent)
    return dataclasses.replace(
        common,
        luna_permission_profile=profile,
        luna_sandbox="danger-full-access" if profile == ":danger-full-access" else "workspace-write",
        verification=_validate_verification(common.work_root, project["verification"]),
    )


def load_project_config(path: Path) -> ProjectConfig:
    raw = _load_text(path)
    _strict_keys(raw, TOP_LEVEL_KEYS, "top-level")
    schema_version = raw.get("schema_version")
    if schema_version not in {1, 2}:
        raise ValueError("schema_version must be 1 or 2")
    project = raw.get("project")
    if not isinstance(project, dict):
        raise ValueError("project must be a table")
    if schema_version == 1:
        return _load_v1(project, path)
    if schema_version == 2:
        return _load_v2(project, path)
    raise ValueError("unsupported schema version")
