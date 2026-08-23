import os, signal, subprocess, time
from dataclasses import dataclass
from pathlib import Path
import psutil
@dataclass(frozen=True)
class ProcessIdentity: pid:int; executable:str; created:float
def identity(pid:int) -> ProcessIdentity:
    p=psutil.Process(pid); return ProcessIdentity(pid, str(p.exe()), p.create_time())
def process_matches(value: ProcessIdentity) -> bool:
    try:
        p=psutil.Process(value.pid); return p.is_running() and p.create_time()==value.created and os.path.normcase(p.exe())==os.path.normcase(value.executable)
    except (psutil.Error, OSError): return False
def terminate_tree(value: ProcessIdentity, graceful_seconds:int=120):
    if not process_matches(value): return False
    p=psutil.Process(value.pid); children=p.children(recursive=True)
    for c in children: c.terminate()
    p.terminate(); _, alive=psutil.wait_procs([*children,p], timeout=graceful_seconds)
    for c in reversed(alive): c.kill()
    return True
