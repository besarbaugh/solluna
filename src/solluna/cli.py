import argparse, json, hashlib, shutil, subprocess
from pathlib import Path
from .config import load_project_config, default_runtime_root
from .contracts import ProjectState
from .storage import atomic_write_json
def main(argv=None):
    p=argparse.ArgumentParser(prog="solluna"); sub=p.add_subparsers(dest="command",required=True)
    r=sub.add_parser("register"); r.add_argument("--config",type=Path,required=True); r.add_argument("--handoff",type=Path,required=True)
    for n in ("preflight","status","dashboard","recover","cycle"):
        q=sub.add_parser(n); q.add_argument("project", nargs="?"); q.add_argument("--all", action="store_true"); q.add_argument("--once", action="store_true"); q.add_argument("--json", action="store_true")
    e=sub.add_parser("enqueue"); e.add_argument("project"); e.add_argument("markdown",type=Path)
    for n in ("pause","unpause","retry-review"):
        q=sub.add_parser(n); q.add_argument("project"); q.add_argument("--reason",required=True)
    args=p.parse_args(argv)
    if args.command=="register":
        c=load_project_config(args.config)
        if args.handoff.stat().st_size > 24000: raise ValueError("handoff exceeds 24,000 bytes")
        checkpoint=c.work_root/'.solluna'/'checkpoint.json'
        ignored=subprocess.run(["git","-C",str(c.work_root),"check-ignore","-q",str(checkpoint.relative_to(c.work_root))]).returncode==0
        if not ignored: raise ValueError("checkpoint path must be ignored")
        root=default_runtime_root()/"projects"/c.project_id; root.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(args.config,root/"project.toml"); q=root/"queue"; q.mkdir(exist_ok=True); target=q/"000001-initial.md"; shutil.copyfile(args.handoff,target)
        s=ProjectState(project_id=c.project_id); atomic_write_json(root/"state.json",s.to_dict()); return 0
    if not args.project: return 0
    root=default_runtime_root()/"projects"/args.project; state=json.loads((root/"state.json").read_text())
    if args.command in ("status","preflight","dashboard"): print(json.dumps(state,indent=2)); return 0
    if args.command == "pause":
        state["stop_requested"]=True; state["review_required"]=True; state["last_error"]=args.reason; atomic_write_json(root/"state.json",state); return 0
    if args.command == "retry-review":
        state["review_required"]=False; state["stop_requested"]=False; state["status"]="RECOVERING"; state["last_error"]=args.reason; atomic_write_json(root/"state.json",state); return 0
    if args.command == "unpause":
        if state.get("review_required"): raise ValueError("review_required latch must be cleared by review or retry-review")
        state["status"]="IDLE"; state["last_error"]=args.reason; atomic_write_json(root/"state.json",state); return 0
    if args.command=="enqueue": shutil.copyfile(args.markdown,root/"queue"/"next.md"); return 0
    return 0
