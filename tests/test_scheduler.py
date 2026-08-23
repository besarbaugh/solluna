from __future__ import annotations

import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_scheduler_installer_preview_is_nonmutating_and_complete() -> None:
    completed = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(ROOT / "scripts" / "install-scheduled-task.ps1")],
        check=True,
        capture_output=True,
        text=True,
    )
    output = completed.stdout
    assert "PREVIEW ONLY" in output
    assert "SolLuna Recovery" in output
    assert ".venv\\Scripts\\python.exe" in output
    assert "-m solluna recover --all --once" in output
    assert "At logon and hourly" in output
    assert "IgnoreNew" in output and "StartWhenAvailable" in output
    assert "3 retries at 5-minute intervals" in output
    assert "5 hours 30 minutes" in output
    assert "No scheduled task was changed" in output


def test_scheduler_uninstaller_preview_names_only_exact_task() -> None:
    completed = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(ROOT / "scripts" / "uninstall-scheduled-task.ps1")],
        check=True,
        capture_output=True,
        text=True,
    )
    assert completed.stdout.splitlines() == [
        "PREVIEW ONLY: remove scheduled task 'SolLuna Recovery'.",
        "No scheduled task was changed. Re-run with -Apply to remove that exact task.",
    ]
