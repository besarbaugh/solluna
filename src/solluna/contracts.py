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
    PREFLIGHT = "PREFLIGHT"
    VERIFY_READY = "VERIFY_READY"
    SOL_SIZING = "SOL_SIZING"
    VERIFYING = "VERIFYING"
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
class VerificationSuite:
    id: str
    paths: tuple[Path, ...]
    full_name_filters: tuple[str, ...]
    timeout_seconds: int


@dataclass(frozen=True)
class ProjectVerification:
    adapter: str = "pester"
    powershell_command: str = "pwsh"
    powershell_major: int = 7
    pester_version: str = "5.6.1"
    probe_timeout_seconds: int = 60
    suites: tuple[VerificationSuite, ...] = ()


def _coerce_optional_path_tuple(value: Any) -> tuple[Path, ...]:
    return tuple(Path(item) for item in value)


@dataclass(frozen=True)
class ProjectConfig:
    project_id: str
    work_root: Path
    read_only_roots: tuple[Path, ...]
    initial_status: ProjectStatus = ProjectStatus.PAUSED
    external_writes_allowed: bool = False
    luna_permission_profile: str = ":workspace"
    luna_sandbox: str | None = None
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
    max_luna_starts_per_day: int = 6
    max_tokens_per_day: int = 1_000_000
    max_tokens_per_model_phase: int = 300_000
    mandatory_review_reserve_tokens: int = 300_000
    max_runs_per_day: int = field(default=6)
    max_tokens_per_run: int = field(default=300_000)
    checkpoint_path: Path = Path(".solluna/checkpoint.json")
    probes: tuple[EvidenceProbe, ...] = ()
    verification: ProjectVerification | None = None
    schema_version: int = 2

    @property
    def effective_luna_permission_profile(self) -> str:
        if self.luna_permission_profile in {":workspace", ":danger-full-access"}:
            return self.luna_permission_profile
        if self.luna_sandbox == "danger-full-access":
            return ":danger-full-access"
        return ":workspace"

    @property
    def luna_sandbox_name(self) -> str:
        return (
            "danger-full-access"
            if self.effective_luna_permission_profile == ":danger-full-access"
            else "workspace-write"
        )

    def __post_init__(self) -> None:
        if self.max_runs_per_day != self.max_luna_starts_per_day:
            object.__setattr__(self, "max_runs_per_day", self.max_luna_starts_per_day)
        if self.max_tokens_per_run != self.max_tokens_per_model_phase:
            object.__setattr__(self, "max_tokens_per_run", self.max_tokens_per_model_phase)


@dataclass
class ProjectState:
    schema_version: int = 2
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
    preflight_diagnostic: str | None = None
    last_preflight_payload: dict[str, Any] | None = None
    verification_diagnostic: str | None = None
    last_verification_payload: dict[str, Any] | None = None
    consumed_approval_gates: list[str] = field(default_factory=list)
    retry_count: int = 0
    revision_count: int = 0
    reconsideration_count: int = 0
    review_attempts: int = 0
    verification_only_attempts: int = 0
    verification_only_mode: str | None = None
    verification_phase_complete: bool = False
    stop_requested: bool = False
    review_required: bool = False
    checkpoint_sequence: int = 0
    checkpoint_path: str | None = None
    last_verdict: str | None = None
    last_verdict_payload: dict[str, Any] | None = None
    last_error: str | None = None
    last_transition_utc: str | None = None
    last_rejection_reason: str | None = None
    pending_review_run_id: str | None = None
    daily_runs: int = 0
    daily_tokens: int = 0
    budget_date: str | None = None
    warnings: list[str] = field(default_factory=list)
    last_phase_usage_input_tokens: int = 0
    last_phase_usage_cached_input_tokens: int = 0
    last_phase_usage_output_tokens: int = 0
    last_phase_usage_processed_tokens: int = 0
    last_phase_label: str | None = None

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["status"] = self.status.value
        return value
