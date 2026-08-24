from __future__ import annotations

import tomllib
from pathlib import Path

import solluna


def test_first_functional_release_is_021_and_checkpoint_schema_is_packaged() -> None:
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["version"] == "0.2.1"
    assert solluna.__version__ == "0.2.1"
    package = Path(solluna.__file__).resolve().parent
    assert (package / "schemas" / "checkpoint.schema.json").exists()
