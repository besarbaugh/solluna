from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


APPROVED_LEASES = (30, 60, 90, 180, 240)
APPROVED_GATES = (
    "credential-bootstrap",
    "product-key",
    "production-cutover",
    "rollback",
)


class ProjectStatus(StrEnum):
    PAUSED = "PAUSED"
    IDLE = "IDLE"
    SOL_SIZING = "SOL_SIZING"
    READY = "READY"
    LUNA_RUNNING = "LUNA_RUNNING"
    RECOVERING = "RECOVERING"
    SOL_REVIEW = "SOL_REVIEW"
    COMPLETE = "COMPLETE"


class SolVerdict(StrEnum):
    RUN = "RUN"
    ACCEPT = "ACCEPT"
    REVISE = "REVISE"
    BLOCKED = "BLOCKED"
    COMPLETE = "COMPLETE"


@dataclass(frozen=True)
class EvidenceProbe:
    name: str
    script: Path
    arguments: tuple[str, ...]
    manifest: Path


@dataclass(frozen=True)
class ProjectConfig:
    project_id: str
    work_root: Path
    read_only_roots: tuple[Path, ...]
    initial_status: ProjectStatus = ProjectStatus.PAUSED
    external_writes_allowed: bool = False
    luna_sandbox: str = "workspace-write"
    web_search_enabled: bool = False
    spending_allowed: bool = False
    luna_model: str = "gpt-5.6-luna"
    sol_model: str = "gpt-5.6-sol"
    reasoning_effort: str = "high"
    lease_options: tuple[int, ...] = APPROVED_LEASES
    hard_lease_minutes: int = 240
    monitor_interval_seconds: int = 2
    progress_sample_seconds: int = 600
    stalled_progress_seconds: int = 1800
    graceful_stop_seconds: int = 120
    max_changed_files: int = 200
    max_changed_bytes: int = 52_428_800
    max_runs_per_day: int = 6
    max_tokens_per_day: int = 1_000_000
    max_tokens_per_run: int = 300_000
    checkpoint_path: Path = Path(".solluna/checkpoint.json")
    probes: tuple[EvidenceProbe, ...] = ()


@dataclass
class ProjectState:
    schema_version: int = 1
    project_id: str = ""
    generation: int = 0
    event_sequence: int = 0
    queue_sequence: int = 0
    queue_cursor: int = 0
    status: ProjectStatus = ProjectStatus.PAUSED
    active_run_id: str | None = None
    active_role: str | None = None
    active_pid: int | None = None
    active_executable: str | None = None
    active_process_created: float | None = None
    deadline_utc: str | None = None
    queue_digest: str | None = None
    queue_path: str | None = None
    baseline_head: str | None = None
    baseline_worktree_digest: str | None = None
    final_head: str | None = None
    pending_commit_hashes: list[str] = field(default_factory=list)
    accepted_commit_hashes: list[str] = field(default_factory=list)
    commit_range: str | None = None
    clean_tree: bool | None = None
    change_stats: dict[str, int] = field(default_factory=dict)
    active_handoff_digest: str | None = None
    active_approval_gates: list[str] = field(default_factory=list)
    active_approval_reason: str | None = None
    consumed_approval_gates: list[str] = field(default_factory=list)
    retry_count: int = 0
    revision_count: int = 0
    review_attempts: int = 0
    stop_requested: bool = False
    review_required: bool = False
    checkpoint_sequence: int = 0
    checkpoint_path: str | None = None
    last_verdict: str | None = None
    last_error: str | None = None
    last_transition_utc: str | None = None
    pending_review_run_id: str | None = None
    daily_runs: int = 0
    daily_tokens: int = 0
    budget_date: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["status"] = self.status.value
        return value
