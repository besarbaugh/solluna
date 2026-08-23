import json, os, uuid
from pathlib import Path
from .contracts import ProjectState

def atomic_write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True); tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, sort_keys=True, separators=(",", ":")); f.write("\n"); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)
def append_jsonl(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f: f.write(json.dumps(value, ensure_ascii=False, sort_keys=True)+"\n"); f.flush(); os.fsync(f.fileno())
def read_state(path: Path, expected_project_id: str) -> ProjectState:
    data=json.loads(path.read_text(encoding="utf-8"));
    if data.get("project_id") != expected_project_id: raise ValueError("project mismatch")
    return ProjectState(**{k:v for k,v in data.items() if k in ProjectState.__dataclass_fields__})
