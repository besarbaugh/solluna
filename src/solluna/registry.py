from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import load_project_config
from .contracts import APPROVED_GATES, EvidenceProbe, ProjectConfig, ProjectState, ProjectStatus
from .evidence import validate_probe
from .locks import ProjectLock
from .storage import atomic_write_bytes, atomic_write_json, read_state


MAX_HANDOFF_BYTES = 24_000


def _compatible_v1_replacement(old: ProjectConfig, new: ProjectConfig, state: ProjectState) -> bool:
    if old.schema_version != 1 or new.schema_version not in {1, 2}:
        return True
    if (
        state.status is not ProjectStatus.PAUSED
        or state.active_run_id is not None
        or state.review_required is False
    ):
        return False
    if new.schema_version == 2:
        new_luna_sandbox = (
            "danger-full-access"
            if new.luna_permission_profile == ":danger-full-access"
            else "workspace-write"
        )
    else:
        new_luna_sandbox = new.luna_sandbox
    return (
        old.project_id == new.project_id
        and old.work_root == new.work_root
        and old.read_only_roots == new.read_only_roots
        and old.checkpoint_path == new.checkpoint_path
        and old.luna_sandbox == new_luna_sandbox
        and old.external_writes_allowed == new.external_writes_allowed
        and old.luna_model == new.luna_model
        and old.sol_model == new.sol_model
    )


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _git(root: Path, *arguments: str, text: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *arguments],
        check=False,
        capture_output=True,
        text=text,
    )


def _validate_registration_worktree(config: ProjectConfig) -> None:
    top = _git(config.work_root, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != config.work_root:
        raise ValueError("work_root must be a top-level Git worktree")
    status = _git(config.work_root, "status", "--porcelain")
    if status.returncode != 0 or status.stdout.strip():
        raise ValueError("work_root must be clean for registration")
    checkpoint = config.checkpoint_path.as_posix()
    ignored = _git(config.work_root, "check-ignore", "-q", "--", checkpoint)
    if ignored.returncode != 0:
        raise ValueError("checkpoint path must be ignored by Git")


def _slug(value: str) -> str:
    result = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return result[:60] or "handoff"


def _write_queue_item(
    project_dir: Path,
    sequence: int,
    source_name: str,
    content: bytes,
    *,
    approval_gates: tuple[str, ...] = (),
    approval_reason: str | None = None,
) -> tuple[Path, str]:
    if not content or len(content) > MAX_HANDOFF_BYTES:
        raise ValueError("handoff must contain 1 to 24,000 bytes")
    try:
        content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("handoff must be UTF-8 Markdown") from error
    base = f"{sequence:06d}-{_slug(Path(source_name).stem)}"
    handoff_path = project_dir / "queue" / f"{base}.md"
    digest = _sha256_bytes(content)
    atomic_write_bytes(handoff_path, content, replace=False)
    atomic_write_json(
        project_dir / "queue" / f"{base}.meta.json",
        {
            "schema_version": 1,
            "sequence": sequence,
            "filename": handoff_path.name,
            "sha256": digest,
            "byte_length": len(content),
            "created_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "approval_gates": list(approval_gates),
            "approval_reason": approval_reason,
        },
    )
    return handoff_path, digest


def register_project(
    config_path: Path,
    handoff_path: Path,
    runtime_root: Path,
    *,
    replace_config: bool = False,
) -> Path:
    config_path = config_path.resolve(strict=True)
    handoff_path = handoff_path.resolve(strict=True)
    config = load_project_config(config_path)
    _validate_registration_worktree(config)
    for probe in config.probes:
        validate_probe(probe)
    content = handoff_path.read_bytes()
    project_dir = runtime_root / "projects" / config.project_id
    run_id = f"register-{uuid.uuid4()}"
    with ProjectLock(runtime_root / "controller.lock", "__global__", run_id):
        if project_dir.exists():
            if not replace_config:
                raise ValueError(f"project is already registered: {config.project_id}")
            state = read_state(project_dir / "state.json", config.project_id)
            if not _compatible_v1_replacement(load_registered_config(project_dir), config, state):
                raise ValueError("configuration replacement requires a paused inactive project")
        else:
            project_dir.mkdir(parents=True)
        (project_dir / "queue").mkdir(exist_ok=True)
        (project_dir / "runs").mkdir(exist_ok=True)
        (project_dir / "probes").mkdir(exist_ok=True)
        config_bytes = config_path.read_bytes()
        atomic_write_bytes(project_dir / "project.toml", config_bytes)
        manifests: dict[str, str] = {}
        for probe in config.probes:
            target = project_dir / "probes" / f"{probe.name}.manifest.json"
            manifest_bytes = probe.manifest.read_bytes()
            atomic_write_bytes(target, manifest_bytes)
            manifests[probe.name] = _sha256_bytes(manifest_bytes)
        atomic_write_json(
            project_dir / "registration.json",
            {
                "schema_version": 1,
                "project_id": config.project_id,
                "config_sha256": _sha256_bytes(config_bytes),
                "probe_manifest_sha256": manifests,
                "registered_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            },
        )
        if not (project_dir / "state.json").exists():
            queue_path, digest = _write_queue_item(project_dir, 1, handoff_path.name, content)
            state = ProjectState(
                project_id=config.project_id,
                status=ProjectStatus.PAUSED,
                queue_sequence=1,
                queue_digest=digest,
                queue_path=str(queue_path),
                checkpoint_path=str(config.checkpoint_path),
            )
            atomic_write_json(project_dir / "state.json", state.to_dict())
        elif replace_config:
            state = read_state(project_dir / "state.json", config.project_id)
            if state.queue_sequence == state.queue_cursor:
                queue_path, digest = _write_queue_item(
                    project_dir, state.queue_sequence + 1, handoff_path.name, content
                )
                state.queue_sequence += 1
                state.queue_path = str(queue_path)
                state.queue_digest = digest
                atomic_write_json(project_dir / "state.json", state.to_dict())
    return project_dir


def load_registered_config(project_dir: Path) -> ProjectConfig:
    registration = json.loads((project_dir / "registration.json").read_text(encoding="utf-8"))
    config_path = project_dir / "project.toml"
    if _sha256_file(config_path) != registration.get("config_sha256"):
        raise ValueError("registered configuration drift")
    config = load_project_config(config_path)
    probes: list[EvidenceProbe] = []
    expected_manifests = registration.get("probe_manifest_sha256", {})
    for probe in config.probes:
        manifest = project_dir / "probes" / f"{probe.name}.manifest.json"
        if not manifest.exists() or _sha256_file(manifest) != expected_manifests.get(probe.name):
            raise ValueError(f"registered probe manifest drift: {probe.name}")
        probes.append(dataclasses.replace(probe, manifest=manifest))
    return dataclasses.replace(config, probes=tuple(probes))


def preflight_project(project_dir: Path) -> dict[str, Any]:
    config = load_registered_config(project_dir)
    top = _git(config.work_root, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != config.work_root:
        raise ValueError("registered work_root is not a top-level Git worktree")
    ignored = _git(config.work_root, "check-ignore", "-q", "--", config.checkpoint_path.as_posix())
    if ignored.returncode != 0:
        raise ValueError("checkpoint path is no longer ignored")
    for probe in config.probes:
        validate_probe(probe)
    return {
        "ok": True,
        "project_id": config.project_id,
        "work_root": str(config.work_root),
        "read_only_roots": [str(root) for root in config.read_only_roots],
        "luna_permission_profile": config.luna_permission_profile,
        "luna_sandbox": config.luna_sandbox,
        "external_writes_allowed": config.external_writes_allowed,
        "web_search_enabled": config.web_search_enabled,
        "spending_allowed": config.spending_allowed,
        "probes": [probe.name for probe in config.probes],
    }


def next_queue_item(project_dir: Path, cursor: int) -> tuple[int, Path, str] | None:
    candidates: list[tuple[int, Path]] = []
    for path in (project_dir / "queue").glob("*.meta.json"):
        try:
            sequence = int(path.name.split("-", 1)[0])
        except ValueError:
            continue
        if sequence > cursor:
            candidates.append((sequence, path))
    if not candidates:
        return None
    sequence, meta_path = min(candidates, key=lambda item: item[0])
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("sequence") != sequence:
        raise ValueError("queue metadata sequence mismatch")
    handoff = project_dir / "queue" / meta["filename"]
    content = handoff.read_bytes()
    digest = _sha256_bytes(content)
    if digest != meta.get("sha256") or len(content) != meta.get("byte_length"):
        raise ValueError("immutable queue digest mismatch")
    return sequence, handoff, digest


def enqueue_text(
    project_dir: Path,
    state: ProjectState,
    content: str,
    source_name: str,
    *,
    approval_gates: tuple[str, ...] = (),
    approval_reason: str | None = None,
) -> Path:
    if any(gate not in APPROVED_GATES for gate in approval_gates):
        raise ValueError(f"unsupported approval gate: {next(g for g in approval_gates if g not in APPROVED_GATES)}")
    if (approval_gates and not approval_reason) or (
        approval_reason is not None and not approval_reason.strip()
    ):
        raise ValueError("approval reason is required when approval gates are supplied")
    sequence = state.queue_sequence + 1
    path, digest = _write_queue_item(
        project_dir, sequence, source_name, content.encode("utf-8"),
        approval_gates=approval_gates, approval_reason=approval_reason,
    )
    state.queue_sequence = sequence
    state.queue_path = str(path)
    state.queue_digest = digest
    return path
