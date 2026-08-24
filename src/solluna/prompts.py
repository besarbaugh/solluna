from __future__ import annotations

import json
from pathlib import Path
from string import Template
from typing import Any

from jsonschema import validate

from .contracts import APPROVED_LEASES


ROOT = Path(__file__).resolve().parent
MAX_HANDOFF_TOKENS = 6_000
MAX_CROSS_RUN_TOKENS = 1_500
MAX_ROLE_RESULT_TOKENS = 800


def estimate_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def _render(name: str, **values: Any) -> str:
    template = Template((ROOT / "templates" / name).read_text(encoding="utf-8"))
    rendered = template.substitute({key: str(value) for key, value in values.items()})
    return rendered.replace("\r\n", "\n").replace("\r", "\n").strip() + "\n"


def render_luna_prompt(**values: Any) -> str:
    handoff = str(values.get("handoff", ""))
    if estimate_tokens(handoff) > MAX_HANDOFF_TOKENS:
        raise ValueError("handoff exceeds 6,000 estimated tokens")
    return _render("luna.md", **values)


def render_sol_size_prompt(**values: Any) -> str:
    return _render("sol-size.md", **values)


def render_sol_review_prompt(**values: Any) -> str:
    return _render("sol-review.md", **values)


def _validate(value: dict[str, Any], schema_name: str) -> dict[str, Any]:
    schema = json.loads((ROOT / "schemas" / schema_name).read_text(encoding="utf-8"))
    validate(value, schema)
    return value


def validate_checkpoint(value: dict[str, Any]) -> dict[str, Any]:
    return _validate(value, "checkpoint.schema.json")


def validate_luna_result(value: dict[str, Any]) -> dict[str, Any]:
    validated = _validate(value, "luna-result.schema.json")
    if estimate_tokens(json.dumps(validated, ensure_ascii=False)) > MAX_ROLE_RESULT_TOKENS:
        raise ValueError("Luna result exceeds 800 estimated tokens")
    return validated

def validate_sol_decision(value: dict[str, Any]) -> dict[str, Any]:
    schema_version = value.get("schema_version")
    if schema_version == 2:
        validated = _validate(value, "sol-size-decision.schema.json" if value.get("mode") == "size" else "sol-review-decision.schema.json")
    else:
        validated = _validate(value, "sol-decision.schema.json")
    verdict = validated["verdict"]
    handoff = validated["next_handoff_markdown"].strip()
    question = validated["human_question"].strip()
    lease = validated.get("lease_minutes")
    if schema_version == 2:
        if validated["mode"] == "size":
            if verdict not in {"RUN", "BLOCKED"}:
                raise ValueError("size verdict must be RUN or BLOCKED")
            if verdict == "RUN":
                if validated["mode"] != "size":
                    raise ValueError("RUN is only valid for size mode")
                if lease not in APPROVED_LEASES:
                    raise ValueError("RUN requires an approved lease")
                if not handoff:
                    raise ValueError("RUN requires a bounded next handoff")
            else:
                if lease is not None:
                    raise ValueError("BLOCKED forbids lease fields")
                if not question:
                    raise ValueError("BLOCKED requires a human question")
                if handoff:
                    raise ValueError("BLOCKED forbids a next handoff")
        else:
            if verdict not in {"ACCEPT", "REVISE", "BLOCKED", "COMPLETE"}:
                raise ValueError("review verdict must be ACCEPT, REVISE, BLOCKED, or COMPLETE")
            if verdict == "ACCEPT" and not handoff:
                raise ValueError("ACCEPT requires a continuation handoff")
            if verdict == "COMPLETE" and handoff:
                raise ValueError("COMPLETE forbids a continuation handoff")
            if verdict == "COMPLETE" and lease is not None:
                raise ValueError("COMPLETE forbids lease fields")
            if verdict == "BLOCKED":
                if not question or handoff:
                    raise ValueError("BLOCKED requires a human question and no handoff")
                if lease is not None:
                    raise ValueError("BLOCKED forbids lease fields")
            if verdict == "REVISE":
                if not handoff:
                    raise ValueError("REVISE requires a continuation handoff")
                if validated.get("revision_mode") not in {"implementation", "verification_only"}:
                    raise ValueError("REVISE requires revision_mode")
                revision_lease = validated.get("revision_lease_minutes")
                if revision_lease is not None and revision_lease not in APPROVED_LEASES:
                    raise ValueError("unapproved revision lease")
                if lease not in {None, revision_lease}:
                    raise ValueError("REVISE lease must be null")
    else:
        if verdict in {"RUN", "ACCEPT", "REVISE"}:
            if not handoff:
                raise ValueError(f"{verdict} requires a bounded next handoff")
            if estimate_tokens(handoff) > MAX_HANDOFF_TOKENS:
                raise ValueError("next handoff exceeds 6,000 estimated tokens")
        elif handoff:
            raise ValueError(f"next handoff is forbidden for {verdict}")
        if verdict == "RUN":
            if validated["mode"] != "size" or lease not in APPROVED_LEASES:
                raise ValueError("RUN requires an approved lease")
        elif lease is not None and lease not in APPROVED_LEASES:
            raise ValueError("unapproved lease")
        if verdict == "BLOCKED" and not question:
            raise ValueError("BLOCKED requires a human question")
        if verdict != "BLOCKED" and question:
            raise ValueError("human question is only valid for BLOCKED")
        if verdict == "COMPLETE" and lease is not None:
            raise ValueError("COMPLETE forbids another lease")
    if verdict in {"RUN", "ACCEPT", "REVISE"}:
        if estimate_tokens(handoff) > MAX_HANDOFF_TOKENS:
            raise ValueError("next handoff exceeds 6,000 estimated tokens")
    return validated
