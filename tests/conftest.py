from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest


_EXPECTED_FAILURES = json.loads(
    (Path(__file__).with_name("expected-failures.json")).read_text(encoding="utf-8")
)


def pytest_collection_modifyitems(config, items) -> None:
    collected = {item.nodeid for item in items}
    historical = set(_EXPECTED_FAILURES["historical_input_baseline"])
    residual = set(_EXPECTED_FAILURES["strict_current_residual"])
    manifest_nodes = historical | residual
    collected_files = {nodeid.split("::", 1)[0] for nodeid in collected}
    manifest_files = {nodeid.split("::", 1)[0] for nodeid in manifest_nodes}
    if manifest_files <= collected_files:
        missing = sorted(manifest_nodes - collected)
        if missing:
            raise pytest.UsageError(f"expected-failure manifest references removed tests: {missing}")
    for item in items:
        if item.nodeid in residual:
            item.add_marker(pytest.mark.xfail(strict=True, reason="reviewed residual failure"))


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "tests@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "SolLuna Tests"], check=True)
    (root / ".gitignore").write_text(".solluna/checkpoint.json\n", encoding="utf-8")
    (root / "README.md").write_text("fixture\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "fixture"], check=True)
    return root
