from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from solluna import codex as codex_module
from solluna.codex import (
    CodexInvocation,
    _child_environment,
    build_luna_invocation,
    build_sol_invocation,
    run_invocation,
)
from solluna.contracts import ProjectConfig


def _config(root: Path, reference: Path) -> ProjectConfig:
    return ProjectConfig(
        project_id="fixture",
        work_root=root,
        read_only_roots=(reference,),
        external_writes_allowed=True,
        luna_sandbox="danger-full-access",
        web_search_enabled=True,
    )


def test_role_commands_are_ephemeral_isolated_and_do_not_expand_access(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "repo"
    reference = tmp_path / "reference"
    root.mkdir()
    reference.mkdir()
    monkeypatch.setattr("solluna.codex.shutil.which", lambda _: "C:/Tools/codex.exe")

    luna = build_luna_invocation(_config(root, reference), tmp_path / "luna", "prompt", 30)
    sol = build_sol_invocation(_config(root, reference), tmp_path / "sol", "prompt", "review")

    assert luna.argv == (
        "C:/Tools/codex.exe",
        "-a",
        "never",
        "-c",
        'windows.sandbox="elevated"',
        "--search",
        "exec",
        "--ephemeral",
        "--json",
        "--ignore-rules",
        "--output-schema",
        str(luna.output_schema),
        "--output-last-message",
        str(luna.last_message),
        "-m",
        "gpt-5.6-luna",
        "-c",
        'model_reasoning_effort="high"',
        "-s",
        "danger-full-access",
        "-C",
        str(root),
        "-",
    )
    assert sol.argv == (
        "C:/Tools/codex.exe",
        "-a",
        "never",
        "-c",
        'windows.sandbox="elevated"',
        "--search",
        "exec",
        "--ephemeral",
        "--json",
        "--ignore-rules",
        "--output-schema",
        str(sol.output_schema),
        "--output-last-message",
        str(sol.last_message),
        "-m",
        "gpt-5.6-sol",
        "-c",
        'model_reasoning_effort="high"',
        "-s",
        "read-only",
        "-C",
        str(root),
        "-",
    )


def test_child_environment_preserves_inherited_values_and_prefers_builtin_powershell(
    monkeypatch,
) -> None:
    inherited = os.environ.copy()
    system_root_key = next(key for key in inherited if key.casefold() == "systemroot")
    system_root = inherited.pop(system_root_key)
    inherited["SYSTEMROOT"] = system_root
    safe_path = [r"C:\Tools", r"C:\Users\me\WindowsApps", r"D:/WindowsApps", r"C:\Other\bin"]
    for key in list(inherited):
        if key.casefold() == "path":
            inherited.pop(key)
    inherited["PATH"] = os.pathsep.join(safe_path)
    monkeypatch.setattr(codex_module.os, "environ", inherited)

    child = _child_environment()

    expected_powershell = os.path.join(system_root, "System32", "WindowsPowerShell", "v1.0")
    assert child["PATH"] == os.pathsep.join(
        [expected_powershell, r"C:\Tools", r"C:\Other\bin"]
    )
    assert set(child) == set(inherited)
    for key, value in inherited.items():
        if key.casefold() != "path":
            assert child[key] == value


def test_nonblocking_runner_records_identity_events_usage_and_result(tmp_path: Path, monkeypatch) -> None:
    run_dir = tmp_path / "run"
    code = (
        "import json,sys,time; sys.stdin.read(); "
        "print(json.dumps({'type':'usage','usage':{'input_tokens':7,'cached_input_tokens':2,'output_tokens':3}}),flush=True); "
        "print('diagnostic',file=sys.stderr,flush=True); "
        f"open({str(run_dir / 'last-message.json')!r},'w',encoding='utf-8').write(json.dumps({{'status':'complete'}})); "
        "time.sleep(.05)"
    )
    invocation = CodexInvocation(
        argv=(sys.executable, "-c", code),
        prompt="bounded prompt",
        run_dir=run_dir,
        output_schema=tmp_path / "schema.json",
        last_message=run_dir / "last-message.json",
        lease_minutes=1,
        poll_seconds=0.01,
    )
    captured: dict[str, object] = {}
    real_popen = codex_module.subprocess.Popen

    def capture_popen(*args, **kwargs):
        captured["argv"] = args[0]
        captured["env"] = kwargs["env"]
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(codex_module.subprocess, "Popen", capture_popen)

    result = run_invocation(invocation, graceful_stop_seconds=0.05, warning_probe=lambda: None)

    assert captured["argv"] == invocation.argv
    assert captured["env"] == _child_environment()
    launch = json.loads((run_dir / "launch.json").read_text(encoding="utf-8"))
    assert launch["pid"] == result.identity.pid
    assert launch["executable"] == result.identity.executable
    assert launch["process_created"] == result.identity.created
    assert launch["deadline_utc"] == result.deadline_utc
    assert result.returncode == 0 and result.exit_reason == "completed"
    assert result.usage == {"input_tokens": 7, "cached_input_tokens": 2, "output_tokens": 3}
    assert result.last_message == {"status": "complete"}
    event_lines = (run_dir / "codex-events.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["type"] for line in event_lines] == ["usage"]
    assert "diagnostic" in (run_dir / "codex-stderr.log").read_text(encoding="utf-8")


def test_runner_times_out_without_waiting_for_blocking_stdout(tmp_path: Path) -> None:
    run_dir = tmp_path / "timeout"
    invocation = CodexInvocation(
        argv=(sys.executable, "-c", "import sys,time; sys.stdin.read(); time.sleep(60)"),
        prompt="bounded prompt",
        run_dir=run_dir,
        output_schema=tmp_path / "schema.json",
        last_message=run_dir / "last-message.json",
        lease_minutes=0.001,
        poll_seconds=0.01,
    )

    result = run_invocation(invocation, graceful_stop_seconds=0.02, warning_probe=lambda: None)

    assert result.exit_reason == "timeout"
    assert result.returncode != 0
    assert result.warnings == ["deadline"]


def test_runner_honors_controller_warning(tmp_path: Path) -> None:
    run_dir = tmp_path / "warning"
    invocation = CodexInvocation(
        argv=(sys.executable, "-c", "import sys,time; sys.stdin.read(); time.sleep(60)"),
        prompt="bounded prompt",
        run_dir=run_dir,
        output_schema=tmp_path / "schema.json",
        last_message=run_dir / "last-message.json",
        lease_minutes=1,
        poll_seconds=0.01,
    )

    result = run_invocation(invocation, graceful_stop_seconds=0.02, warning_probe=lambda: "forbidden-effect")

    assert result.exit_reason == "warning"
    assert result.warnings == ["forbidden-effect"]
