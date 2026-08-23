from dataclasses import dataclass, asdict
from enum import StrEnum
from pathlib import Path
from typing import Any

APPROVED_LEASES = (30, 60, 90, 180, 240)
class ProjectStatus(StrEnum):
    PAUSED="PAUSED"; IDLE="IDLE"; SOL_SIZING="SOL_SIZING"; READY="READY"; LUNA_RUNNING="LUNA_RUNNING"; RECOVERING="RECOVERING"; SOL_REVIEW="SOL_REVIEW"; COMPLETE="COMPLETE"
class SolVerdict(StrEnum):
    RUN="RUN"; ACCEPT="ACCEPT"; REVISE="REVISE"; BLOCKED="BLOCKED"; COMPLETE="COMPLETE"

@dataclass(frozen=True)
class ProjectConfig:
    project_id: str; work_root: Path; read_only_roots: tuple[Path, ...]
    initial_status: ProjectStatus = ProjectStatus.PAUSED
    external_writes_allowed: bool = False
    luna_model: str = "gpt-5.6-luna"; sol_model: str = "gpt-5.6-sol"; reasoning_effort: str = "high"
    lease_options: tuple[int, ...] = APPROVED_LEASES; hard_lease_minutes: int = 240
    monitor_interval_seconds: int = 2; stalled_progress_seconds: int = 1800; graceful_stop_seconds: int = 120
    max_changed_files: int = 200; max_changed_bytes: int = 52428800; max_runs_per_day: int = 6
    max_tokens_per_day: int = 1000000; max_tokens_per_run: int = 300000

@dataclass
class ProjectState:
    schema_version: int = 1; project_id: str = ""; generation: int = 0; status: str = "PAUSED"
    active_run_id: str|None = None; active_pid: int|None = None; active_process_created: float|None = None
    queue_digest: str|None = None; deadline_utc: str|None = None; token_budget: int = 0; tokens_used: int = 0
    retry_count: int = 0; revision_count: int = 0; stop_requested: bool = False; review_required: bool = False
    checkpoint_sequence: int = 0; last_verdict: str|None = None; last_error: str|None = None
    def to_dict(self) -> dict[str, Any]: return asdict(self)
