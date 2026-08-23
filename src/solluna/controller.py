import hashlib, shutil, uuid
from pathlib import Path
from .contracts import ProjectStatus, ProjectState
from .storage import atomic_write_json, append_jsonl
class Controller:
    def __init__(self, project_dir:Path): self.project_dir=project_dir
    def _state(self): return self.project_dir/"state.json"
    def enqueue(self, handoff:Path):
        q=self.project_dir/"queue"; q.mkdir(parents=True,exist_ok=True); seq=len(list(q.glob("*.md")))+1; target=q/f"{seq:06d}-{handoff.stem}.md"; shutil.copyfile(handoff,target); return target
    def pause(self, reason):
        s=ProjectState(**__import__('json').loads(self._state().read_text())); s.stop_requested=True; s.review_required=True; s.last_error=reason; atomic_write_json(self._state(),s.to_dict())
    def status(self): return __import__('json').loads(self._state().read_text())
