from __future__ import annotations

import os
import subprocess
import sys
import time

from solluna.processes import ProcessIdentity, identity, process_matches, terminate_tree


def test_process_identity_rejects_reused_pid_metadata() -> None:
    current = identity(os.getpid())
    assert process_matches(current)
    assert not process_matches(ProcessIdentity(current.pid, current.executable, current.created + 10))
    assert not process_matches(ProcessIdentity(current.pid, current.executable + ".different", current.created))


def test_terminate_tree_stops_only_matching_process() -> None:
    creation_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], creationflags=creation_flags)
    actual = identity(process.pid)
    try:
        assert not terminate_tree(ProcessIdentity(actual.pid, actual.executable, actual.created + 10), 0.01)
        assert process.poll() is None
        assert terminate_tree(actual, 0.05)
        process.wait(timeout=2)
    finally:
        if process.poll() is None:
            process.kill()
