"""Run a shell command with a time limit that really ends it.

`subprocess.run(shell=True, timeout=...)` only kills the shell. The program the shell started keeps
running, and (on Windows especially) keeps the output pipes open, so the call doesn't return until
that program ends by itself. Here the whole process tree is stopped.
"""

from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

DRAIN_SECONDS = 5  # how long to wait for the pipes to close after the processes were stopped


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        # By full path: a bare name could run a `taskkill.exe` planted in the current folder.
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run([str(taskkill), "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # the command leads its own process group
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def run_shell(command: str, cwd: Path, timeout: float, env: dict[str, str]) -> subprocess.CompletedProcess:
    """Like subprocess.run(command, shell=True, ...) with captured text output. Raises TimeoutExpired."""
    proc = subprocess.Popen(command, shell=True, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", env=env, start_new_session=os.name != "nt")
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except BaseException:  # a timeout, or Ctrl+C, which a separate process group doesn't receive
        _kill_tree(proc)
        try:
            proc.communicate(timeout=DRAIN_SECONDS)
        except (subprocess.TimeoutExpired, ValueError, OSError):
            pass  # a detached process still holds the pipes: don't wait for it
        raise
    return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)
