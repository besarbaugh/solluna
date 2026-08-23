from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from solluna.contracts import EvidenceProbe
from solluna.evidence import ProbeIntegrityError, run_probe, validate_probe


def _probe(tmp_path: Path, body: str) -> EvidenceProbe:
    tmp_path.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "probe.ps1"
    script.write_text(body, encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "files": [{"path": str(script), "sha256": hashlib.sha256(script.read_bytes()).hexdigest()}],
            }
        ),
        encoding="utf-8",
    )
    return EvidenceProbe("status", script, ("status",), manifest)


def test_probe_validates_manifest_and_rejects_dependency_drift(tmp_path: Path) -> None:
    probe = _probe(tmp_path, "param([string]$Mode) @{mode=$Mode} | ConvertTo-Json -Compress\n")
    validate_probe(probe)
    probe.script.write_text("@{drift=$true} | ConvertTo-Json\n", encoding="utf-8")
    with pytest.raises(ProbeIntegrityError, match="hash mismatch"):
        validate_probe(probe)


def test_probe_rejects_unapproved_arguments_before_execution(tmp_path: Path) -> None:
    probe = _probe(tmp_path, "@{ok=$true} | ConvertTo-Json\n")
    with pytest.raises(ProbeIntegrityError, match="arguments"):
        run_probe(probe, arguments=("doctor",))


def test_probe_returns_sanitized_json_and_rejects_malformed_output(tmp_path: Path) -> None:
    probe = _probe(
        tmp_path,
        "param([string]$Mode) @{mode=$Mode; api_key='secret'; nested=@{password='hidden'}} | ConvertTo-Json -Depth 4 -Compress\n",
    )
    result = run_probe(probe)
    assert result.data == {"mode": "status", "api_key": "[REDACTED]", "nested": {"password": "[REDACTED]"}}
    bad = _probe(tmp_path / "bad", "Write-Output 'not-json'\n")
    with pytest.raises(ProbeIntegrityError, match="JSON"):
        run_probe(bad)
