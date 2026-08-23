from __future__ import annotations

import json
import sys
from pathlib import Path

from solluna.codex import CodexInvocation, build_luna_invocation, build_sol_invocation, run_invocation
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

    assert luna.argv[:4] == ("C:/Tools/codex.exe", "-a", "never", "-c")
    assert 'windows.sandbox="elevated"' in luna.argv
    assert "--search" in luna.argv
    assert luna.argv.count("exec") == 1
    assert "--ephemeral" in luna.argv and "--json" in luna.argv and "--ignore-user-config" in luna.argv
    assert luna.argv[luna.argv.index("-s") + 1] == "danger-full-access"
    assert sol.argv[sol.argv.index("-s") + 1] == "read-only"
    assert "--search" in sol.argv
    forbidden = {"--add-dir", "--dangerously-bypass-approvals-and-sandbox", "resume", "--ignore-rules"}
    assert forbidden.isdisjoint(luna.argv)
    assert forbidden.isdisjoint(sol.argv)
    assert "prompt" not in luna.argv and luna.argv[-1] == "-"


def test_nonblocking_runner_records_identity_events_usage_and_result(tmp_path: Path) -> None:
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

    result = run_invocation(invocation, graceful_stop_seconds=0.05, warning_probe=lambda: None)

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
