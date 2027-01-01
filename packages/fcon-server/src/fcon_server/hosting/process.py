"""A package host process: started with nothing of the server's, its output read through the secret stripper, its end classed.

`host_environment` keeps only an allowlist of the parent's variables, never an `FCON_*` one, so
package code finds no database address and no server secret (R2.17, convention 16). The host's
standard error (anything the package prints, and its own warnings) is read on a thread of its
own and logged line by line, each line masked of every secret the host has been handed.
`crash_of` classes a host that ended without saying why (host-boundary decision 7).

`HostSetup` says how a worker starts its hosts (host-isolation, decisions 3 and 6): as the
worker's own user (a developer's machine, or unisolated on purpose) or each as a user of the
pool, with the limits each host sets on itself. A `Place` is where one process of package code
runs, a host, a load check or a connection's test alike: its folder, as whom, how it is killed
and freed. Each starts as `python -I`, so nothing in the package's folders is imported before the
process has locked itself down (`fcon_sdk.boundary.lockdown`); it puts them on its path after.
"""

import contextlib
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Literal

from fcon_sdk.boundary.host import OUT_OF_MEMORY_EXIT
from fcon_sdk.boundary.lockdown import HostLimits
from fcon_sdk.boundary.secrets import Redactor
from fcon_server.hosting.users import PRIVATE_FILES, HostUsers, PoolUser, pool_environment

type StopReason = Literal["lease_lost", "worker_stopping", "time_limit", "protocol"]
type CrashKind = Literal["out_of_memory", "time_limit", "signal", "exited", "stopped"]
# How a worker runs its hosts: each as a pool user; as itself though it has a pool (FCON_HOSTS_UNISOLATED); as itself with none.
type Mode = Literal["isolated", "unisolated", "development"]
NO_LIMITS = HostLimits(memory_mb=None, processes=None, open_files=None)

_log = logging.getLogger("fcon.hosting")
# What a Python process needs to start and find its files; nothing that holds a secret or an address.
_KEPT = frozenset({"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "HOME"})
_LONGEST_LINE = 4_096  # characters of one line of the host's output that are logged
_NEWLINE = b"\n"
LOGGED_LINES = 10_000  # lines of a host's output that are logged; the rest are dropped, saying so once (#76)
OUTPUT_WAIT_S = 5.0  # how long closing a host waits for its output to end; a child of the package may hold it open
KILL_WAIT_S = 10.0  # how long a kill waits for its process to end; one that runs on is waited for on a thread
_KILLED = -9  # the exit status of a process killed (-SIGKILL), given to one the kill left running


WORKER_PID = "FCON_WORKER_PID"  # the worker a host watches, named in its environment


def host_environment(parent: Mapping[str, str], package_paths: Sequence[str]) -> dict[str, str]:
    """The host's environment: the allowlisted variables of `parent`, `PYTHONPATH` naming the package's folders, and the worker.

    A `COVERAGE_…` variable is kept too, so a test run measures the host; it holds no secret.
    `WORKER_PID` names this process, which the host watches and ends with (`parent_watch`, #255).
    """
    kept = {name: value for name, value in parent.items() if name.upper() in _KEPT or name.startswith("COVERAGE_")}
    return kept | {"PYTHONPATH": os.pathsep.join(package_paths), WORKER_PID: str(os.getpid())}


@dataclass(frozen=True)
class Crash:
    """How a host ended without saying how its task ended, and whether its task caused it (#42 point 8)."""

    kind: CrashKind
    caused_by_task: bool
    exit_status: int | None = None


def crash_of(exit_status: int, stopped_for: StopReason | None) -> Crash:
    """Classes a host's end: stopped by the supervisor (not the task's doing), or a crash the task caused.

    The time limit is the task's doing; a lost lease or a stopping worker is not. Otherwise a
    negative status is a signal (POSIX), the host's own out-of-memory status says so, and any
    other is an exit.
    """
    if stopped_for in ("lease_lost", "worker_stopping"):
        return Crash("stopped", caused_by_task=False, exit_status=exit_status)
    if stopped_for == "time_limit":
        return Crash("time_limit", caused_by_task=True, exit_status=exit_status)
    if exit_status == OUT_OF_MEMORY_EXIT:
        return Crash("out_of_memory", caused_by_task=True, exit_status=exit_status)
    return Crash("signal" if exit_status < 0 else "exited", caused_by_task=True, exit_status=exit_status)


@dataclass(frozen=True)
class HostSetup:
    """How a worker starts its hosts: its `mode`, its pool's `users` (None: as the worker's own user), each host's `limits`."""

    mode: Mode = "development"
    users: HostUsers | None = field(default=None, compare=False)
    limits: HostLimits = NO_LIMITS

    def host_limits(self) -> HostLimits:
        """The limits a host sets on itself: a process limit counts every process of its user, so only a pool user's has one."""
        if self.users is None:
            return HostLimits(self.limits.memory_mb, None, self.limits.open_files)
        return self.limits


AS_THE_WORKER = HostSetup()  # hosts as the worker's own user, with no limit: a developer's machine, or a test


class Place:
    """Where one process of package code runs: a temporary folder of its own as the worker, or a free pool user's folder as that user.

    Made when the process is about to start; `free` once it has ended, which removes the folder or
    gives the user back, cleaned.
    """

    def __init__(self, setup: HostSetup) -> None:
        self._users = setup.users
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self.user: PoolUser | None = None
        if setup.users is None:
            self._temporary = tempfile.TemporaryDirectory(prefix="fcon-host-", ignore_cleanup_errors=True)
            self.folder = Path(self._temporary.name)
        else:
            self.user = setup.users.take()
            self.folder = self.user.folder
        self._is_free = False

    @property
    def uid(self) -> int | None:
        """The user the process runs as; None: the worker's own."""
        return None if self.user is None else self.user.uid

    @property
    def gid(self) -> int | None:
        """The group the process runs as; None: the worker's own."""
        return None if self.user is None else self.user.gid

    @property
    def extra_groups(self) -> list[int] | None:
        """The other groups the process keeps: none as a pool user; None: the worker's own."""
        return None if self.user is None else []

    @property
    def umask(self) -> int:
        """The process's umask: a pool user's files are its own alone; -1 leaves the worker's."""
        return -1 if self.user is None else PRIVATE_FILES

    def environment(self, environment: dict[str, str]) -> dict[str, str]:
        """`environment`, with a pool user's home and temporary folder in its own folder."""
        if self.user is None:
            return environment
        return environment | pool_environment(environment, self.user)

    def kill(self, process: subprocess.Popen[bytes]) -> int | None:
        """Kills the process and every process it started, then waits for it up to `KILL_WAIT_S`: its exit status, or None.

        As the worker, by its session (POSIX) and itself; as a pool user, every process of that
        user, by the worker's own kill (design decision 5). A process still running after the wait
        is logged and waited for on a thread of its own, never by the caller: its user's next
        cleaning finds it, and the user goes out of service.
        """
        if self._users is not None and self.user is not None:
            self._users.stop(self.user)
        else:
            if sys.platform != "win32":  # pragma: no branch  # one side runs on each platform
                with contextlib.suppress(ProcessLookupError):  # one that has ended has no group left
                    os.killpg(process.pid, signal.SIGKILL)  # its own session
            process.kill()
        try:
            return process.wait(KILL_WAIT_S)
        except subprocess.TimeoutExpired:
            _log.error("package process %d did not end within %g s of its kill", process.pid, KILL_WAIT_S)
            threading.Thread(target=process.wait, name=f"fcon-wait-{process.pid}", daemon=True).start()
            return None

    def free(self) -> None:
        """Removes the temporary folder, or gives the pool user back; once, however often asked."""
        if self._is_free:
            return
        self._is_free = True
        if self._temporary is not None:
            self._temporary.cleanup()
        if self._users is not None and self.user is not None:
            self._users.give_back(self.user)


class HostProcess:
    """A running host: its frames' streams, its output logged masked, and how it was stopped, when it was."""

    def __init__(self, process: subprocess.Popen[bytes], place: Place) -> None:
        self._process = process
        self._place = place
        self.stopped_for: StopReason | None = None
        # Every secret the host was ever handed: its output is read on a thread of its own, so a line
        # printed during one task may be logged after it ended (found by the masking test).
        self.redactor = Redactor()
        self.lines_logged = 0  # of its output, since its current task began: its caller resets it per task
        assert process.stdin is not None and process.stdout is not None and process.stderr is not None  # noqa: S101  # started with pipes
        self.outgoing: IO[bytes] = process.stdin
        self.incoming: IO[bytes] = process.stdout
        self._output = threading.Thread(target=self._log_output, args=(process.stderr,), daemon=True)
        self._output.start()

    def _log_output(self, stream: IO[bytes]) -> None:
        """Logs each line the host writes to its standard error, masked, then cut at `_LONGEST_LINE` characters.

        A line is read at most twice that long, so a secret that starts in the logged part is
        masked whole (a secret is shorter than a line); the rest of a longer line is skipped, so a
        host can't fill the supervisor's memory with one endless line.
        """
        with stream:  # closed here, once the output ends, so `close` need not wait for a child holding it
            self._log_lines(stream)

    def _log_lines(self, stream: IO[bytes]) -> None:
        """Logs the lines of the host's standard error until it ends (`_log_output`); past `LOGGED_LINES` in a task, reads and drops them."""
        while line := stream.readline(2 * _LONGEST_LINE):
            if not line.endswith(_NEWLINE):
                while (rest := stream.readline(_LONGEST_LINE)) and not rest.endswith(_NEWLINE):
                    pass
            self.lines_logged += 1
            if self.lines_logged > LOGGED_LINES:
                if self.lines_logged == LOGGED_LINES + 1:
                    _log.warning(
                        "package host %d wrote more than %d lines; the rest are dropped",
                        self._process.pid,
                        LOGGED_LINES,
                    )
                continue
            text = self.redactor.text(line.decode(errors="replace")).rstrip()[:_LONGEST_LINE]
            _log.warning("package host %d said: %s", self._process.pid, text)

    def stop(self, why: StopReason) -> None:
        """Kills the host and remembers why, so its end is classed as the supervisor's doing or the task's.

        The first reason stands: a second stop (a lost lease racing the time limit) changes nothing.
        """
        if self.stopped_for is None:
            self.stopped_for = why
        self._kill()

    @property
    def pid(self) -> int:
        """The host's process id."""
        return self._process.pid

    def _kill(self) -> int:
        """Kills the host and every process it started, as its place says; waits for the host, with a time limit.

        Its exit status; a host still running after the wait counts as killed.
        """
        ended = self._place.kill(self._process)
        return _KILLED if ended is None else ended

    def is_running(self) -> bool:
        """Whether the host's process is still running."""
        return self._process.poll() is None

    def ended(self, timeout_s: float = 10.0) -> Crash:
        """Waits for the host to end, then classes its end.

        A host still running after `timeout_s` is killed: it has stopped talking, so its end is
        the task's doing.
        """
        try:
            exit_status = self._process.wait(timeout_s)
        except subprocess.TimeoutExpired:  # it said it crashed, or closed its output, yet runs on
            exit_status = self._kill()
        self._output.join(timeout_s)
        return crash_of(exit_status, self.stopped_for)

    def close(self) -> None:
        """Closes the host's input, so a host between tasks ends, waits for it, and closes its other streams."""
        try:
            self.outgoing.close()
        except OSError:  # a frame the host never read is left over: it has gone
            pass
        try:
            self._process.wait(OUTPUT_WAIT_S)
        except subprocess.TimeoutExpired:  # a package that ignores its input ending would hold the pool
            self._kill()
        self._output.join(OUTPUT_WAIT_S)
        self.incoming.close()
        self._place.free()


def start_host(
    package_paths: Sequence[str], parent: Mapping[str, str] | None = None, setup: HostSetup = AS_THE_WORKER
) -> HostProcess:
    """Starts a package host (`python -I -m fcon_sdk.boundary <limits>`) on the worker's own Python, in a place of its own.

    The place is a pool user's on a production worker (host-isolation), else an empty folder of
    its own as the worker's user, where only the environment keeps the server's settings from it.
    """
    place = Place(setup)
    try:
        process = subprocess.Popen(  # noqa: S603 - this Python, a fixed module: no input from a package or a person
            [sys.executable, "-I", "-m", "fcon_sdk.boundary", *setup.host_limits().arguments()],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=place.environment(
                host_environment(os.environ if parent is None else parent, [os.path.abspath(p) for p in package_paths])
            ),
            cwd=place.folder,  # not the worker's folder, whose .env holds the server's secrets in development
            # A process group (Windows) or session (elsewhere) of its own: a stop signal sent to the
            # worker's group reaches the worker alone, which lets the current read end (engine-workers).
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
            start_new_session=sys.platform != "win32",
            user=place.uid,
            group=place.gid,
            extra_groups=place.extra_groups,
            umask=place.umask,
        )
    except BaseException:
        place.free()
        raise
    return HostProcess(process, place)
