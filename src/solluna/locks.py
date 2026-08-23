import json, os, time, uuid
from pathlib import Path
class ProjectLock:
    def __init__(self, path: Path, project_id: str, run_id: str): self.path=path; self.project_id=project_id; self.run_id=run_id; self.owned=False
    def acquire(self):
        try: self.path.mkdir(parents=True); self.path.joinpath("owner.json").write_text(json.dumps({"schema":1,"project_id":self.project_id,"run_id":self.run_id,"pid":os.getpid(),"created":time.time()}), encoding="utf-8"); self.owned=True; return self
        except FileExistsError: raise RuntimeError("lock is held")
    def release(self):
        if self.owned and self.path.exists():
            owner=json.loads(self.path.joinpath("owner.json").read_text(encoding="utf-8"))
            if owner.get("run_id") == self.run_id: self.path.joinpath("owner.json").unlink(missing_ok=True); self.path.rmdir(); self.owned=False
