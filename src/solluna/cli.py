from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .config import default_runtime_root
from .contracts import ProjectStatus
from .controller import Controller
from .registry import preflight_project, register_project


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="solluna")
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register")
    register.add_argument("--config", type=Path, required=True)
    register.add_argument("--handoff", type=Path, required=True)
    register.add_argument("--completion-contract", type=Path, required=True)
    register.add_argument("--approve-gate", action="append", default=[])
    register.add_argument("--approval-reason")
    register.add_argument("--replace-config", action="store_true")
    for name in ("preflight", "cycle", "recover"):
        command = commands.add_parser(name)
        command.add_argument("project", nargs="?")
        command.add_argument("--all", action="store_true")
        if name in {"cycle", "recover"}:
            command.add_argument("--once", action="store_true")
            command.add_argument("--json", action="store_true")
        if name == "preflight":
            command.add_argument("--json", action="store_true")
    checkpoint = commands.add_parser("checkpoint")
    checkpoint_sub = checkpoint.add_subparsers(dest="checkpoint_command", required=True)
    update = checkpoint_sub.add_parser("update")
    update.add_argument("project")
    update.add_argument("--run-id", dest="run_id", required=True)
    update.add_argument("--sequence", type=int, required=True)
    update.add_argument("--input", dest="input_path", type=Path, required=True)
    for name in ("status", "dashboard"):
        command = commands.add_parser(name)
        command.add_argument("project")
        command.add_argument("--json", action="store_true")
    enqueue = commands.add_parser("enqueue")
    enqueue.add_argument("project")
    enqueue.add_argument("markdown", type=Path)
    enqueue.add_argument("--approve-gate", action="append", default=[])
    enqueue.add_argument("--approval-reason")
    for name in ("pause", "unpause", "retry-review"):
        command = commands.add_parser(name)
        command.add_argument("project")
        command.add_argument("--reason", required=True)
    return parser


def _project_ids(runtime_root: Path) -> list[str]:
    projects = runtime_root / "projects"
    return sorted(path.name for path in projects.iterdir() if path.is_dir()) if projects.exists() else []


def _targets(args: argparse.Namespace, runtime_root: Path) -> list[str]:
    if getattr(args, "all", False):
        if getattr(args, "project", None):
            raise ValueError("PROJECT and --all are mutually exclusive")
        return _project_ids(runtime_root)
    project = getattr(args, "project", None)
    if not project:
        raise ValueError("PROJECT or --all is required")
    return [project]


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    runtime_root = default_runtime_root()
    try:
        if args.command == "register":
            register_project(
                args.config,
                args.handoff,
                runtime_root,
                replace_config=args.replace_config,
                completion_contract=args.completion_contract,
                approval_gates=tuple(args.approve_gate),
                approval_reason=args.approval_reason,
            )
            return 0
        if args.command == "preflight":
            results = [preflight_project(runtime_root / "projects" / item) for item in _targets(args, runtime_root)]
            if args.json:
                print(json.dumps(results[0] if len(results) == 1 else results, indent=2, sort_keys=True))
            else:
                for result in results:
                    print(f"{result['project_id']}: ok")
            return 0
        if args.command in {"cycle", "recover"}:
            targets = _targets(args, runtime_root)
            paused = False
            reports = []
            for project_id in targets:
                controller = Controller(runtime_root, project_id)
                state = controller.cycle() if args.command == "cycle" else controller.recover()
                paused = paused or (
                    args.command == "cycle" and state.status is ProjectStatus.PAUSED
                )
                reports.append({
                    "project": project_id,
                    "run_id": state.active_run_id,
                    "status": state.status.value,
                    "commit": state.final_head or state.baseline_head,
                    "focused": (state.last_verification_payload or {}).get("focused_passed"),
                    "full": (state.last_verification_payload or {}).get("full_passed"),
                    "sol_verdict": state.last_verdict,
                    "rejection_reason": state.last_rejection_reason,
                    "human_question": state.last_verdict_payload.get("human_question") if state.last_verdict_payload else None,
                    "next_action": state.last_error,
                })
            if args.json:
                print(json.dumps(reports[0] if len(reports) == 1 else reports, indent=2, sort_keys=True))
            else:
                for report in reports:
                    print(" ".join(f"{key}={value if value is not None else '-'}" for key, value in report.items()))
            return 2 if paused else 0
        if args.command == "checkpoint":
            if args.checkpoint_command != "update":
                raise ValueError("unknown checkpoint action")
            controller = Controller(runtime_root, args.project)
            state = controller.update_checkpoint(
                run_id=args.run_id,
                sequence=args.sequence,
                input_path=args.input_path,
            )
            print(
                f"checkpoint updated run_id={args.run_id} sequence={state.checkpoint_sequence}"
            )
            return 0
        controller = Controller(runtime_root, args.project)
        if args.command == "status":
            state = controller.status().to_dict()
            print(json.dumps(state, indent=2, sort_keys=True) if args.json else f"{args.project}: {state['status']}")
            return 0
        if args.command == "dashboard":
            markdown, value = controller.dashboard()
            print(json.dumps(value, indent=2, sort_keys=True) if args.json else markdown, end="" if not args.json else "\n")
            return 0
        if args.command == "enqueue":
            controller.enqueue(
                args.markdown,
                approval_gates=tuple(args.approve_gate),
                approval_reason=args.approval_reason,
            )
            return 0
        if args.command == "pause":
            controller.pause(args.reason)
            return 0
        if args.command == "unpause":
            controller.unpause(args.reason)
            return 0
        if args.command == "retry-review":
            controller.retry_review(args.reason)
            return 0
        raise ValueError(f"unknown command: {args.command}")
    except Exception as error:
        print(f"solluna: {type(error).__name__}: {error}", file=sys.stderr)
        return 3
