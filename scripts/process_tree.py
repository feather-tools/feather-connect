"""Killing a process and everything under it, as the end of its container does (fault-tests).

A worker starts each package's process in a session of its own, so killing the worker's process group misses them:
each is found by its parent first. The acceptance suite and `scripts/durability_run.py` share it.
"""

import contextlib
import os
import signal
import subprocess
import sys


def descendants(pid: int, listed: str) -> list[int]:
    """Every process started by `pid`, by those it started, and so on; `listed` has each process and its parent, a line each."""
    children: dict[int, list[int]] = {}
    for line in listed.splitlines():
        child, parent = map(int, line.split())
        children.setdefault(parent, []).append(child)
    found: list[int] = []
    look = [pid]
    while look:
        started = children.get(look.pop(), [])
        found += started
        look += started
    return found


def kill_tree(pid: int) -> None:
    """Kills the process and everything under it at once, with no warning."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], check=False, capture_output=True)  # noqa: S603, S607 - our own process
        return
    listed = subprocess.run(["ps", "-e", "-o", "pid=,ppid="], capture_output=True, text=True, check=True).stdout  # noqa: S607 - the system's own
    for each in [pid, *descendants(pid, listed)]:
        with contextlib.suppress(ProcessLookupError):  # it ended by itself meanwhile
            os.kill(each, signal.SIGKILL)
