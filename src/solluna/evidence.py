from __future__ import annotations

import hashlib
import json
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from .contracts import EvidenceProbe


PROBE_TIMEOUT_SECONDS = 30
PROBE_OUTPUT_CAP_BYTES = 65_536
_SENSITIVE_KEY = re.compile(r"token|authorization|cookie|password|api_key", re.IGNORECASE)


class ProbeIntegrityError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProbeResult:
    name: str
    data: Any
    output_sha256: str


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_probe(probe: EvidenceProbe) -> None:
    try:
        manifest = json.loads(probe.manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ProbeIntegrityError(f"invalid probe manifest: {probe.manifest}") from error
    if set(manifest) != {"schema_version", "files"} or manifest["schema_version"] != 1:
        raise ProbeIntegrityError("invalid probe manifest schema")
    files = manifest["files"]
    if not isinstance(files, list) or not files:
        raise ProbeIntegrityError("probe manifest has no dependencies")
    recorded: set[Path] = set()
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
            raise ProbeIntegrityError("invalid dependency manifest entry")
        candidate = Path(item["path"])
        if not candidate.is_absolute():
            candidate = probe.manifest.parent / candidate
        try:
            candidate = candidate.resolve(strict=True)
        except OSError as error:
            raise ProbeIntegrityError(f"missing probe dependency: {candidate}") from error
        expected = item["sha256"]
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ProbeIntegrityError("invalid dependency hash")
        if candidate in recorded:
            raise ProbeIntegrityError("duplicate probe dependency")
        recorded.add(candidate)
        if _sha256(candidate) != expected:
            raise ProbeIntegrityError(f"probe dependency hash mismatch: {candidate}")
    if probe.script.resolve(strict=True) not in recorded:
        raise ProbeIntegrityError("probe script is not integrity-pinned")


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: "[REDACTED]" if _SENSITIVE_KEY.search(str(key)) else _redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _bounded_reader(stream: BinaryIO, destination: bytearray, exceeded: threading.Event) -> None:
    while True:
        chunk = stream.read(4096)
        if not chunk:
            return
        remaining = PROBE_OUTPUT_CAP_BYTES + 1 - len(destination)
        if remaining > 0:
            destination.extend(chunk[:remaining])
        if len(destination) > PROBE_OUTPUT_CAP_BYTES:
            exceeded.set()
            return


def run_probe(probe: EvidenceProbe, *, arguments: tuple[str, ...] | None = None) -> ProbeResult:
    requested = probe.arguments if arguments is None else tuple(arguments)
    if requested != probe.arguments:
        raise ProbeIntegrityError("unapproved probe arguments")
    validate_probe(probe)
    argv = ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(probe.script), *requested]
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert process.stdout is not None and process.stderr is not None
    stdout = bytearray()
    stderr = bytearray()
    exceeded = threading.Event()
    readers = [
        threading.Thread(target=_bounded_reader, args=(process.stdout, stdout, exceeded), daemon=True),
        threading.Thread(target=_bounded_reader, args=(process.stderr, stderr, exceeded), daemon=True),
    ]
    for reader in readers:
        reader.start()
    deadline = time.monotonic() + PROBE_TIMEOUT_SECONDS
    while process.poll() is None and time.monotonic() < deadline and not exceeded.is_set():
        time.sleep(0.02)
    if process.poll() is None:
        process.kill()
    for reader in readers:
        reader.join(timeout=1)
    if exceeded.is_set():
        raise ProbeIntegrityError("probe output exceeds 64 KiB")
    if time.monotonic() >= deadline and process.returncode is None:
        raise ProbeIntegrityError("probe timed out after 30 seconds")
    returncode = process.wait(timeout=1)
    if returncode != 0:
        raise ProbeIntegrityError(f"probe failed with exit code {returncode}")
    try:
        data = json.loads(stdout.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProbeIntegrityError("probe returned malformed JSON") from error
    if not isinstance(data, (dict, list)):
        raise ProbeIntegrityError("probe JSON must be an object or array")
    sanitized = _redact(data)
    canonical = json.dumps(sanitized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return ProbeResult(probe.name, sanitized, hashlib.sha256(canonical).hexdigest())
