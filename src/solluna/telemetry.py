import hashlib, json, re, statistics, subprocess
from dataclasses import dataclass
from pathlib import Path
@dataclass
class RunSnapshot:
    project_id:str; run_id:str; changed_files:int=0; changed_bytes:int=0; input_tokens:int=0; output_tokens:int=0; warnings:list[str]|None=None
def redact(value):
    if isinstance(value,dict): return {k:("[REDACTED]" if re.search(r"token|authorization|cookie|password|api_key",k,re.I) else redact(v)) for k,v in value.items()}
    if isinstance(value,list): return [redact(v) for v in value]
    return value
def detect_warnings(snapshot, *, elapsed=0, errors=0, outside=False, effects=False, deadline=False):
    w=[]
    if elapsed>=1800: w.append("stalled")
    if errors>=3: w.append("repeated-error")
    if snapshot.changed_files>200 or snapshot.changed_bytes>52428800: w.append("excessive-change")
    if outside: w.append("path-outside-root")
    if effects: w.append("forbidden-effect")
    if deadline: w.append("deadline")
    return w
def summarize_history(metrics):
    if not metrics:return {"sample_size":0,"median_minutes":0,"p80_minutes":0,"median_tokens":0,"timeout_rate":0,"first_pass_rate":0}
    mins=sorted(x.get("actual_minutes",0) for x in metrics); tokens=[x.get("input_tokens",0)+x.get("output_tokens",0) for x in metrics]
    p80=mins[max(0,int((len(mins)*.8+0.999999))-1)]
    return {"sample_size":len(metrics),"median_minutes":statistics.median(mins),"p80_minutes":p80,"median_tokens":statistics.median(tokens),"timeout_rate":sum(x.get("exit_reason")=="timeout" for x in metrics)/len(metrics),"first_pass_rate":sum(bool(x.get("first_pass_acceptance")) for x in metrics)/len(metrics)}
