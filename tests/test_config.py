from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from solluna.config import default_runtime_root, load_project_config
from solluna.contracts import APPROVED_LEASES, ProjectStatus


def _write_config(path: Path, work_root: Path, read_root: Path, extra: str = "") -> Path:
    path.write_text(
        f'''schema_version = 2

[project]
project_id = "fixture"
work_root = "{work_root.as_posix()}"
read_only_roots = ["{read_root.as_posix()}"]
initial_status = "PAUSED"
external_writes_allowed = true
luna_permission_profile = ":danger-full-access"
web_search_enabled = true
spending_allowed = false
luna_model = "gpt-5.6-luna"
sol_model = "gpt-5.6-sol"
reasoning_effort = "high"
lease_options = [30, 60, 90, 180, 240]
hard_lease_minutes = 240
monitor_interval_seconds = 2
progress_sample_seconds = 600
stalled_progress_seconds = 1800
graceful_stop_seconds = 120
max_changed_files = 200
max_changed_bytes = 52428800
max_luna_starts_per_day = 6
mandatory_review_reserve_tokens = 300000
max_tokens_per_day = 1000000
max_tokens_per_model_phase = 300000
checkpoint_path = ".solluna/checkpoint.json"

[project.verification]
adapter = "pester"
powershell_command = "pwsh"
powershell_major = 7
pester_version = "5.6.1"
probe_timeout_seconds = 60

[[project.verification.suites]]
id = "focused"
paths = ["tests"]
full_name_filters = ["focused"]
timeout_seconds = 60

[[project.verification.suites]]
id = "full"
paths = ["tests"]
full_name_filters = []
timeout_seconds = 120
{extra}
''',
        encoding="utf-8",
    )
    return path


def test_load_project_config_resolves_strict_safety_contract(tmp_path: Path, git_repo: Path) -> None:
    read_root = tmp_path / "reference"
    read_root.mkdir()
    config = load_project_config(_write_config(tmp_path / "project.toml", git_repo, read_root))

    assert config.project_id == "fixture"
    assert config.work_root == git_repo.resolve()
    assert config.read_only_roots == (read_root.resolve(),)
    assert config.initial_status is ProjectStatus.PAUSED
    assert config.external_writes_allowed is True
    assert config.luna_sandbox == "danger-full-access"
    assert config.web_search_enabled is True
    assert config.spending_allowed is False
    assert config.lease_options == APPROVED_LEASES
    assert config.monitor_interval_seconds == 2
    assert config.progress_sample_seconds == 600


@pytest.mark.parametrize(
    "replacement, message",
    [
        ("external_writes_allowed = true", "external_writes_allowed = false"),
        ("luna_permission_profile = \":danger-full-access\"", "luna_permission_profile = \":read-only\""),
        ("spending_allowed = false", "spending_allowed = true"),
        ("lease_options = [30, 60, 90, 180, 240]", "lease_options = [45]"),
        ("max_luna_starts_per_day = 6", "max_luna_starts_per_day = 0"),
        ("initial_status = \"PAUSED\"", "initial_status = \"IDLE\""),
    ],
)
def test_load_project_config_rejects_unsafe_values(
    tmp_path: Path, git_repo: Path, replacement: str, message: str
) -> None:
    read_root = tmp_path / "reference"
    read_root.mkdir()
    path = _write_config(tmp_path / "project.toml", git_repo, read_root)
    path.write_text(path.read_text(encoding="utf-8").replace(replacement, message), encoding="utf-8")

    with pytest.raises(ValueError):
        load_project_config(path)


def test_repository_only_luna_policy_remains_available(tmp_path: Path, git_repo: Path) -> None:
    read_root = tmp_path / "reference"
    read_root.mkdir()
    path = _write_config(tmp_path / "project.toml", git_repo, read_root)
    content = path.read_text(encoding="utf-8")
    content = content.replace("external_writes_allowed = true", "external_writes_allowed = false")
    content = content.replace(
        'luna_permission_profile = ":danger-full-access"',
        'luna_permission_profile = ":workspace"',
    )
    path.write_text(content, encoding="utf-8")

    config = load_project_config(path)

    assert config.external_writes_allowed is False
    assert config.luna_sandbox == "workspace-write"


def test_load_project_config_rejects_unknown_and_overlapping_roots(tmp_path: Path, git_repo: Path) -> None:
    read_root = tmp_path / "reference"
    read_root.mkdir()
    with pytest.raises(ValueError, match="unknown"):
        load_project_config(_write_config(tmp_path / "unknown.toml", git_repo, read_root, "mystery = 1"))

    nested = git_repo / "reference"
    nested.mkdir()
    with pytest.raises(ValueError, match="overlap"):
        load_project_config(_write_config(tmp_path / "overlap.toml", git_repo, nested))


def test_load_project_config_parses_integrity_pinned_probe(tmp_path: Path, git_repo: Path) -> None:
    read_root = tmp_path / "reference"
    read_root.mkdir()
    script = tmp_path / "probe.ps1"
    script.write_text("param([string]$Mode) @{ mode = $Mode } | ConvertTo-Json\n", encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "files": [{"path": str(script), "sha256": hashlib.sha256(script.read_bytes()).hexdigest()}],
            }
        ),
        encoding="utf-8",
    )
    extra = f'''\n[[project.probes]]
name = "status"
script = "{script.as_posix()}"
arguments = ["status"]
manifest = "{manifest.as_posix()}"
'''

    config = load_project_config(_write_config(tmp_path / "project.toml", git_repo, read_root, extra))

    assert config.probes[0].arguments == ("status",)
    assert config.probes[0].manifest == manifest.resolve()


def test_default_runtime_root_requires_localappdata(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    with pytest.raises(RuntimeError, match="LOCALAPPDATA"):
        default_runtime_root()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert default_runtime_root() == tmp_path.resolve() / "SolLuna"
