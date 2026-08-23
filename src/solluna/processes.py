from __future__ import annotations

import os
from dataclasses import dataclass

import psutil


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    executable: str
    created: float


def identity(pid: int) -> ProcessIdentity:
    process = psutil.Process(pid)
    return ProcessIdentity(process.pid, process.exe(), process.create_time())


def _normalized_executable(value: str) -> str:
    return os.path.normcase(os.path.realpath(value))


def process_matches(value: ProcessIdentity) -> bool:
    try:
        process = psutil.Process(value.pid)
        return (
            process.is_running()
            and process.status() != psutil.STATUS_ZOMBIE
            and abs(process.create_time() - value.created) < 0.001
            and _normalized_executable(process.exe()) == _normalized_executable(value.executable)
        )
    except (psutil.Error, OSError, ValueError):
        return False

def terminate_tree(value: ProcessIdentity, graceful_seconds: float = 120) -> bool:
    if not process_matches(value):
        return False
    try:
        parent = psutil.Process(value.pid)
        descendants = parent.children(recursive=True)
        depths: dict[int, int] = {}
        for child in descendants:
            depth = 0
            cursor = child
            while cursor.pid != parent.pid:
                depth += 1
                try:
                    cursor = cursor.parent()
                except psutil.Error:
                    break
                if cursor is None:
                    break
            depths[child.pid] = depth
        ordered = sorted(descendants, key=lambda item: depths.get(item.pid, 0), reverse=True)
        for process in [*ordered, parent]:
            try:
                process.terminate()
            except psutil.Error:
                pass
        _, survivors = psutil.wait_procs([*ordered, parent], timeout=max(0.0, graceful_seconds))
        for process in sorted(survivors, key=lambda item: depths.get(item.pid, -1), reverse=True):
            try:
                process.kill()
            except psutil.Error:
                pass
        psutil.wait_procs(survivors, timeout=2)
        return True
    except psutil.Error:
        return False
