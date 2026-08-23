from __future__ import annotations

import json

import pytest

from solluna.contracts import ProjectState, ProjectStatus
from solluna.controller import ALLOWED_TRANSITIONS
from solluna.storage import atomic_write_json

from test_controller import FakeRunner, _controller


def test_every_legal_and_illegal_transition_is_enforced(tmp_path, git_repo) -> None:
    controller = _controller(tmp_path, git_repo, FakeRunner([]))
    statuses = tuple(ProjectStatus)
    for source in statuses:
        for target in statuses:
            state = ProjectState(project_id="pilot", status=source)
            atomic_write_json(controller.state_path, state.to_dict())
            if target in ALLOWED_TRANSITIONS[source]:
                controller._transition(state, target, "transition contract test")
                assert json.loads(controller.state_path.read_text(encoding="utf-8"))["status"] == target.value
            else:
                with pytest.raises(ValueError, match="illegal state transition"):
                    controller._transition(state, target, "transition contract test")
                assert json.loads(controller.state_path.read_text(encoding="utf-8"))["status"] == source.value
