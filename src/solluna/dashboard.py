from __future__ import annotations

from typing import Any

from .contracts import ProjectState


def render_dashboard(
    state: ProjectState, metrics: list[dict[str, Any]], history: dict[str, Any]
) -> str:
    recent = metrics[-5:]
    lines = [
        f"# SolLuna: {state.project_id}",
        "",
        f"- State: {state.status.value}",
        f"- Active deadline: {state.deadline_utc or 'none'}",
        f"- Checkpoint: {state.checkpoint_path or 'none'} (sequence {state.checkpoint_sequence})",
        f"- Daily budget use: {state.daily_runs} runs / {state.daily_tokens} tokens",
        f"- Last verdict: {state.last_verdict or 'none'}",
        f"- Warnings: {', '.join(state.warnings) if state.warnings else 'none'}",
        "",
        "## Recent runs",
        "",
    ]
    if recent:
        for metric in recent:
            lines.append(
                f"- {metric.get('run_id', 'unknown')}: {metric.get('exit_reason', 'unknown')}, "
                f"{metric.get('actual_minutes', 0)} minutes"
            )
    else:
        lines.append("- none")
    lines.extend(["", "## History", "", f"```json\n{__import__('json').dumps(history, sort_keys=True)}\n```", ""])
    return "\n".join(lines)
