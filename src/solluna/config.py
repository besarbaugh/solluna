import os, tomllib, subprocess
from pathlib import Path
from .contracts import *

def default_runtime_root() -> Path:
    value = os.environ.get("LOCALAPPDATA")
    if not value: raise RuntimeError("LOCALAPPDATA is required on Windows")
    return Path(value).resolve() / "SolLuna"

def load_project_config(path: Path) -> ProjectConfig:
    with path.open("rb") as f: raw = tomllib.load(f)
    p = raw.get("project", raw)
    required = {"project_id", "work_root", "read_only_roots"}
    missing = required - p.keys()
    if missing: raise ValueError(f"missing configuration keys: {sorted(missing)}")
    work = Path(p["work_root"]).resolve(strict=True)
    top = subprocess.run(["git", "-C", str(work), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if top.returncode or Path(top.stdout.strip()).resolve() != work: raise ValueError("work_root must be a Git top-level")
    clean = subprocess.run(["git", "-C", str(work), "status", "--porcelain"], capture_output=True, text=True)
    if clean.stdout.strip(): raise ValueError("work_root must be clean")
    roots = tuple(Path(x).resolve(strict=True) for x in p["read_only_roots"])
    all_roots=(work, *roots)
    if any(a != b and (a in b.parents or b in a.parents) for i,a in enumerate(all_roots) for b in all_roots[i+1:]): raise ValueError("overlapping roots")
    if p.get("external_writes_allowed", False): raise ValueError("external writes are disabled")
    leases = tuple(p.get("lease_options", APPROVED_LEASES))
    if leases != APPROVED_LEASES or p.get("hard_lease_minutes", 240) != 240: raise ValueError("invalid lease policy")
    values = {k:p[k] for k in ("project_id", "luna_model", "sol_model", "reasoning_effort") if k in p}
    return ProjectConfig(work_root=work, read_only_roots=roots, lease_options=leases, **values)
