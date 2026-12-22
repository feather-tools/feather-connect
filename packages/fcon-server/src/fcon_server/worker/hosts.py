"""A worker's package host: #53's host process (`fcon_server.hosting.process`, ADR 0031), with what the pool needs to know.

`start_host` starts `python -m fcon_sdk.boundary` with the package's `src` folder on its path and
nothing of the worker's environment. The worker's `Host` adds whether the host is spent: once it
crashed, was stopped or broke the protocol it is never given another task, so a crash is always
one task's (engine-workers, design decision 3). `stopped_past` stops a host past a time limit.
"""

import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from fcon_sdk import CONTRACT
from fcon_server.hosting import process
from fcon_server.hosting.process import AS_THE_WORKER, Crash, HostProcess, HostSetup, StopReason
from fcon_server.worker.heartbeats import Hosted


@dataclass(frozen=True)
class HostedCode:
    """A package version the worker hosts, and where its code is: its `src` folder, its module and its contract."""

    hosted: Hosted
    source: Path
    module: str
    contract: int = CONTRACT


class Host:
    """A running package host (`process`, which a session talks to), and whether it is spent."""

    def __init__(self, running: HostProcess) -> None:
        self.process = running
        self.is_spent = False

    def stop(self, why: StopReason) -> None:
        """Kills the host, remembering why; a stopped host is spent."""
        self.is_spent = True
        self.process.stop(why)

    def ended(self, timeout_s: float = 10.0) -> Crash:
        """Waits for the host to end, and classes its end; an ended host is spent."""
        self.is_spent = True
        return self.process.ended(timeout_s)

    def close(self) -> None:
        """Ends a host between tasks (its input closed), or one already ended, and frees what it held."""
        self.is_spent = True
        self.process.close()


def start_host(code: HostedCode, setup: HostSetup = AS_THE_WORKER) -> Host:
    """Starts a host of the package version's code, as the worker's `setup` says (host-isolation)."""
    return Host(process.start_host([str(code.source)], setup=setup))


@contextmanager
def stopped_past(host: Host, limit_s: float | None) -> Generator[None]:
    """Stops the host for its time limit once `limit_s` seconds pass before the block ends; None never stops it.

    On leaving, a stop already under way ends first, so the host is never handed on mid-stop.
    """
    if limit_s is None:
        yield
        return
    timer = threading.Timer(limit_s, lambda: host.stop("time_limit"))
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()
