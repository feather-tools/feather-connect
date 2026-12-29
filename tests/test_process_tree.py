"""`scripts/process_tree.py`: a process killed with everything it started, in whatever session."""

import os
import subprocess
import sys
import time

import process_tree
import pytest

# Starts a child in a session of its own, as a worker starts a package's process, and says its number.
PARENT = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
print(child.pid, flush=True)
time.sleep(60)
"""


def _is_running(pid: int) -> bool:
    """Whether the process still runs; one that ended and was not collected yet does not."""
    done = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)  # noqa: S607 - the system's own
    return done.stdout.strip() not in ("", "Z")


def test_the_descendants_are_children_and_theirs_and_no_others():
    listed = " 10 1\n 11 10\n 12 11\n 13 1\n 14 10\n"

    assert sorted(process_tree.descendants(10, listed)) == [11, 12, 14]


@pytest.mark.skipif(sys.platform == "win32", reason="ps")
def test_a_child_in_a_session_of_its_own_dies_with_its_parent():
    with subprocess.Popen([sys.executable, "-c", PARENT], stdout=subprocess.PIPE, text=True) as parent:
        assert parent.stdout is not None
        child = int(parent.stdout.readline())

        process_tree.kill_tree(parent.pid)

        assert parent.wait(timeout=10) != 0
        deadline = time.monotonic() + 10
        while _is_running(child):
            assert time.monotonic() < deadline, "the child still runs"
            time.sleep(0.05)


def test_a_process_that_ended_by_itself_is_no_problem(monkeypatch: pytest.MonkeyPatch):
    def gone(pid: int, sent: int) -> None:
        raise ProcessLookupError(pid, sent)

    monkeypatch.setattr(os, "kill", gone)

    process_tree.kill_tree(2**22 + 1)


def test_on_windows_the_tree_is_taken_at_once(monkeypatch: pytest.MonkeyPatch):
    commands: list[list[str]] = []

    def note(command: list[str], **_how: object) -> None:
        commands.append(command)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", note)

    process_tree.kill_tree(123)

    assert commands == [["taskkill", "/F", "/T", "/PID", "123"]]
