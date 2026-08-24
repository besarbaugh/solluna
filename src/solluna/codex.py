from __future__ import annotations

import json
import os
import shutil
import signal
import stat
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from .contracts import APPROVED_LEASES, ProjectConfig
from .processes import ProcessIdentity, identity, process_matches, terminate_tree
from .storage import atomic_write_json


@dataclass(frozen=True)
class CodexInvocation:
    argv: tuple[str, ...]
    prompt: str
    run_dir: Path
    output_schema: Path
    last_message: Path
    lease_minutes: float
    poll_seconds: float = 2.0


@dataclass(frozen=True)
class CompletedCodexRun:
    returncode: int
    identity: ProcessIdentity
    started_utc: str
    deadline_utc: str
    finished_utc: str
    exit_reason: str
    events: tuple[dict[str, Any], ...]
    last_message: dict[str, Any] | None
    warnings: list[str] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _is_windows_apps_entry(entry: str) -> bool:
    normalized = entry.strip().strip('"').replace("\\", "/")
    return any(part.casefold() == "windowsapps" for part in normalized.split("/") if part)


def _child_environment() -> dict[str, str]:
    environment = os.environ.copy()
    path_key = next((key for key in environment if key.casefold() == "path"), "PATH")
    path_value = environment.get(path_key)
    if path_value is None:
        return environment

    entries = [entry for entry in path_value.split(os.pathsep) if not _is_windows_apps_entry(entry)]
    if os.name == "nt":
        system_root = next(
            (value for key, value in environment.items() if key.casefold() == "systemroot"),
            None,
        )
        if system_root:
            entries.insert(
                0,
                os.path.join(system_root, "System32", "WindowsPowerShell", "v1.0"),
            )
    environment[path_key] = os.pathsep.join(entries)
    return environment


def _is_reparse_point(file_stat: os.stat_result) -> bool:
    attributes = getattr(file_stat, "st_file_attributes", 0)
    return bool(attributes & 0x400)


def _contained_git_directory(work_root: Path) -> Path:
    resolved_root = work_root.resolve(strict=True)
    git_path = resolved_root / ".git"
    try:
        git_stat = git_path.lstat()
    except FileNotFoundError as error:
        raise RuntimeError(
            f"repository-only Luna requires a .git directory at {git_path}"
        ) from error
    except OSError as error:
        raise RuntimeError(f"cannot inspect repository Git metadata at {git_path}") from error

    if stat.S_ISLNK(git_stat.st_mode) or _is_reparse_point(git_stat):
        raise RuntimeError(f"repository Git metadata at {git_path} is a symlink or reparse point")
    if not stat.S_ISDIR(git_stat.st_mode):
        raise RuntimeError(
            f"repository-only Luna requires a real .git directory at {git_path}; "
            "linked worktree gitfiles are not supported"
        )

    try:
        resolved_git = git_path.resolve(strict=True)
    except OSError as error:
        raise RuntimeError(f"cannot resolve repository Git metadata at {git_path}") from error
    try:
        resolved_git.relative_to(resolved_root)
    except ValueError as error:
        raise RuntimeError(
            f"resolved Git metadata {resolved_git} is outside work_root {resolved_root}"
        ) from error
    return resolved_git


def _build(
    config: ProjectConfig,
    run_dir: Path,
    prompt: str,
    model: str,
    sandbox: str,
    schema_name: str,
    lease_minutes: int,
    add_dir: Path | None = None,
) -> CodexInvocation:
    executable = shutil.which("codex")
    if executable is None:
        raise RuntimeError("codex executable was not found on PATH")
    run_dir.mkdir(parents=True, exist_ok=True)
    last_message = run_dir / "last-message.json"
    schema = (Path(__file__).resolve().parent / "schemas" / schema_name).resolve(strict=True)
    argv_parts = [
        executable,
        "-a",
        "never",
        "-c",
        'windows.sandbox="elevated"',
    ]
    if config.web_search_enabled:
        argv_parts.append("--search")
    else:
        argv_parts.extend(("-c", 'web_search="disabled"'))
    argv_parts.extend((
        "exec",
        "--ephemeral",
        "--json",
        "--ignore-rules",
        "--output-schema",
        str(schema),
        "--output-last-message",
        str(last_message),
        "-m",
        model,
        "-c",
        f'model_reasoning_effort="{config.reasoning_effort}"',
        "-s",
        sandbox,
    ))
    if add_dir is not None:
        argv_parts.extend(("--add-dir", str(add_dir)))
    argv_parts.extend(("-C", str(config.work_root), "-"))
    argv = tuple(argv_parts)
    return CodexInvocation(argv, prompt, run_dir, schema, last_message, lease_minutes, 2.0)


def build_luna_invocation(
    config: ProjectConfig, run_dir: Path, prompt: str, lease_minutes: int
) -> CodexInvocation:
    if lease_minutes not in APPROVED_LEASES:
        raise ValueError("unapproved lease")
    sandbox = config.luna_sandbox
    if sandbox not in {"workspace-write", "danger-full-access"}:
        sandbox = config.effective_luna_permission_profile
    return _build(
        config,
        run_dir,
        prompt,
        config.luna_model,
        sandbox,
        "luna-result.schema.json",
        lease_minutes,
        _contained_git_directory(config.work_root)
        if config.luna_sandbox == "workspace-write"
        else None,
    )


def build_sol_invocation(config: ProjectConfig, run_dir: Path, prompt: str, mode: str) -> CodexInvocation:
    if mode not in {"size", "review"}:
        raise ValueError("invalid Sol mode")
    return _build(
        config,
        run_dir,
        prompt,
        config.sol_model,
        "read-only",
        "sol-decision.schema.json",
        config.hard_lease_minutes,
    )


def _copy_stderr(source: Any, destination: Path) -> None:
    with destination.open("wb") as stream:
        while True:
            chunk = source.read(8192)
            if not chunk:
                break
            stream.write(chunk)
            stream.flush()


def _copy_events(source: Any, destination: Path, events: list[dict[str, Any]], warnings: list[str]) -> None:
    with destination.open("wb") as stream:
        while True:
            line = source.readline()
            if not line:
                break
            try:
                value = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                warnings.append("malformed-event")
                continue
            if not isinstance(value, dict):
                warnings.append("malformed-event")
                continue
            events.append(value)
            stream.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
            stream.flush()
            os.fsync(stream.fileno())


def _usage(events: list[dict[str, Any]]) -> dict[str, int]:
    result = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    for event in events:
        usage = event.get("usage")
        if not isinstance(usage, dict):
            continue
        for key in result:
            value = usage.get(key)
            if isinstance(value, int) and value >= 0:
                result[key] = value
    return result

def _request_graceful_stop(process: subprocess.Popen[bytes], process_identity: ProcessIdentity) -> None:
    if not process_matches(process_identity):
        return
    try:
        if os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.send_signal(signal.SIGINT)
    except (OSError, ProcessLookupError):
        pass


def run_invocation(
    invocation: CodexInvocation,
    graceful_stop_seconds: float,
    warning_probe: Callable[[], str | None],
) -> CompletedCodexRun:
    invocation.run_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(UTC)
    deadline = started + timedelta(minutes=invocation.lease_minutes)
    events: list[dict[str, Any]] = []
    warnings: list[str] = []
    creation_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    process = subprocess.Popen(
        invocation.argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        creationflags=creation_flags,
        env=_child_environment(),
    )
    process_identity = identity(process.pid)
    atomic_write_json(
        invocation.run_dir / "launch.json",
        {
            "schema_version": 1,
            "argv": list(invocation.argv),
            "pid": process_identity.pid,
            "executable": process_identity.executable,
            "process_created": process_identity.created,
            "started_utc": _utc(started),
            "deadline_utc": _utc(deadline),
        },
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    process.stdin.write(invocation.prompt.encode("utf-8"))
    process.stdin.close()
    readers = [
        threading.Thread(
            target=_copy_events,
            args=(process.stdout, invocation.run_dir / "codex-events.jsonl", events, warnings),
            daemon=True,
        ),
        threading.Thread(
            target=_copy_stderr,
            args=(process.stderr, invocation.run_dir / "codex-stderr.log"),
            daemon=True,
        ),
    ]
    for reader in readers:
        reader.start()

    exit_reason = "completed"
    while process.poll() is None:
        warning = warning_probe()
        if warning:
            warnings.append(warning)
            exit_reason = "warning"
            break
        if datetime.now(UTC) >= deadline:
            warnings.append("deadline")
            exit_reason = "timeout"
            break
        time.sleep(invocation.poll_seconds)

    if exit_reason != "completed" and process.poll() is None:
        _request_graceful_stop(process, process_identity)
        try:
            process.wait(timeout=max(0.0, graceful_stop_seconds))
        except subprocess.TimeoutExpired:
            if process_matches(process_identity):
                terminate_tree(process_identity, 0)
    returncode = process.wait(timeout=5)
    for reader in readers:
        reader.join(timeout=2)
    if exit_reason == "completed" and returncode != 0:
        exit_reason = "nonzero-exit"

    last_message: dict[str, Any] | None = None
    if invocation.last_message.exists():
        try:
            candidate = json.loads(invocation.last_message.read_text(encoding="utf-8"))
            if isinstance(candidate, dict):
                last_message = candidate
            else:
                warnings.append("malformed-result")
        except (OSError, json.JSONDecodeError):
            warnings.append("malformed-result")
    finished = datetime.now(UTC)
    result = CompletedCodexRun(
        returncode=returncode,
        identity=process_identity,
        started_utc=_utc(started),
        deadline_utc=_utc(deadline),
        finished_utc=_utc(finished),
        exit_reason=exit_reason,
        events=tuple(events),
        last_message=last_message,
        warnings=warnings,
        usage=_usage(events),
    )
    atomic_write_json(
        invocation.run_dir / "result.json",
        {
            "schema_version": 1,
            "pid": result.identity.pid,
            "executable": result.identity.executable,
            "process_created": result.identity.created,
            "started_utc": result.started_utc,
            "deadline_utc": result.deadline_utc,
            "finished_utc": result.finished_utc,
            "returncode": result.returncode,
            "exit_reason": result.exit_reason,
            "warnings": result.warnings,
            "usage": result.usage,
            "structured_result": result.last_message,
        },
    )
    return result
