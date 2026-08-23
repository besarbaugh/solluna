import json, shutil, subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from .contracts import ProjectConfig, APPROVED_LEASES
@dataclass(frozen=True)
class CodexInvocation:
    argv:list[str]; prompt:str; run_dir:Path; output_schema:Path; last_message:Path
@dataclass
class CompletedCodexRun:
    returncode:int; events:list[dict]; last_message:dict|None; warnings:list[str]
def _build(c:ProjectConfig, d:Path, prompt:str, model:str, sandbox:str, schema:str, extra:list[str]) -> CodexInvocation:
    exe=shutil.which("codex") or "codex"; d.mkdir(parents=True, exist_ok=True); out=d/"last-message.json"
    schema_path=(Path(__file__).resolve().parent/"schemas"/schema).resolve()
    argv=[exe,"-a","never","-c",'windows.sandbox="elevated"',"exec","--ephemeral","--json","--ignore-user-config","--ignore-rules","-m",model,"-c",f'model_reasoning_effort="{c.reasoning_effort}"',"-s",sandbox,"-C",str(c.work_root),"--output-schema",str(schema_path),"--output-last-message",str(out),*extra,"-"]
    return CodexInvocation(argv,prompt,d,schema_path,out)
def build_luna_invocation(config, run_dir, prompt, lease_minutes):
    if lease_minutes not in APPROVED_LEASES: raise ValueError("unapproved lease")
    return _build(config,run_dir,prompt,config.luna_model,"workspace-write", "luna-result.schema.json", [])
def build_sol_invocation(config, run_dir, prompt, mode):
    if mode not in ("size","review"): raise ValueError("invalid Sol mode")
    return _build(config,run_dir,prompt,config.sol_model,"read-only", "sol-decision.schema.json", [])
def run_invocation(invocation, graceful_stop_seconds, warning_probe:Callable[[],str|None]):
    invocation.run_dir.mkdir(parents=True,exist_ok=True); events=[]
    with (invocation.run_dir/"codex-events.jsonl").open("w",encoding="utf-8") as log, (invocation.run_dir/"codex-stderr.log").open("w",encoding="utf-8") as err:
        p=subprocess.Popen(invocation.argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=err,text=True,creationflags=getattr(subprocess,"CREATE_NEW_PROCESS_GROUP",0))
        p.stdin.write(invocation.prompt); p.stdin.close()
        for line in p.stdout:
            try: item=json.loads(line); events.append(item); log.write(json.dumps(item)+"\n"); log.flush()
            except json.JSONDecodeError: pass
            warning=warning_probe()
            if warning: p.send_signal(signal.CTRL_BREAK_EVENT if hasattr(signal,"CTRL_BREAK_EVENT") else signal.SIGINT); break
        rc=p.wait(timeout=graceful_stop_seconds)
    last=None
    if invocation.last_message.exists():
        try: last=json.loads(invocation.last_message.read_text(encoding="utf-8"))
        except json.JSONDecodeError: pass
    return CompletedCodexRun(rc,events,last,[])
