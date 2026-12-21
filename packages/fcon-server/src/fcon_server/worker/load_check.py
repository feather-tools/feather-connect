"""The load check: a version's code imported in a process of its own, to find what it declares (package-install, decision 4).

`load_check` runs `python -m fcon_server.worker.describe <module> <package> <version>` on the
worker's own Python with the version's folder on its path and a host's environment
(`fcon_server.hosting.process.host_environment`: no `FCON_*` variable), in a place of its own as
a host's (a pool user's on a production worker) and with a host's limits, so the package's code
never runs where the database address or a secret is. Its output is
read up to `MOST_OUTPUT` bytes, its errors' last `_KEPT_ERRORS` bytes kept, and it is killed
past its time limit. It gives what it printed, as bytes the server checks
(`fcon_server.registry.load_answers`), or a `Crashed` for the worker to try again; code that
fails on import is refused at once (R2.13, R2.17).
"""

import os
import re
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from fcon_server.catalog.definitions import LARGEST
from fcon_server.hosting.process import AS_THE_WORKER, HostSetup, Place, host_environment
from fcon_server.registry.install_refusals import InstallRefusedError

LOAD_TIME_LIMIT_S = 60.0  # importing a package's code, as a host starting does (fcon_server.worker.code)
MOST_OUTPUT = LARGEST  # bytes of what the check prints: a definitions file's cap, 1 MB
_KEPT_ERRORS = 8_192  # bytes of the end of its error output kept, for its last line
_LONGEST_LINE = 500  # characters of that line said in the refusal
_READ_BYTES = 65_536
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f]")


@dataclass(frozen=True)
class Crashed:
    """The load check's process ended without an answer of its own: killed (by the system too, when out of memory), or past its time limit."""

    why: str


def _tail(stream: IO[bytes], kept: bytearray) -> None:
    """Reads `stream` to its end, keeping its last `_KEPT_ERRORS` bytes in `kept`: the errors' thread."""
    with stream:
        while chunk := stream.read(_READ_BYTES):
            kept += chunk
            del kept[:-_KEPT_ERRORS]


def _read_capped(stream: IO[bytes]) -> bytes:
    """What the process printed, read until its end or one byte past `MOST_OUTPUT`."""
    output = bytearray()
    while len(output) <= MOST_OUTPUT and (chunk := stream.read(_READ_BYTES)):
        output += chunk
    return bytes(output)


def _last_line(errors: bytes) -> str:
    """The last line the process wrote to its errors, without control characters, cut to `_LONGEST_LINE`."""
    lines = errors.decode(errors="replace").strip().splitlines()
    return _CONTROL.sub("", lines[-1] if lines else "")[:_LONGEST_LINE]


def _start(site: Path, arguments: list[str], place: Place) -> subprocess.Popen[bytes]:
    """Starts the describe module (`-I`) with `site` on its path, a host's environment, in `place`, in a session of its own."""
    return subprocess.Popen(  # noqa: S603 - this Python, our own module, the version's names as arguments
        [sys.executable, "-I", "-m", "fcon_server.worker.describe", *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=place.environment(host_environment(os.environ, [str(site)])),
        cwd=place.folder,
        start_new_session=True,  # so a kill reaches every process the package started
        user=place.uid,
        group=place.gid,
        extra_groups=place.extra_groups,
        umask=place.umask,
    )


def _outcome(exit_status: int, timed_out: bool, errors: bytes, time_limit_s: float) -> bytes | Crashed:
    """A crash from how the process ended, or raises the refusal of code that failed; b"" when it ended well."""
    if timed_out:
        return Crashed(f"past its time limit of {time_limit_s:g} s")
    if exit_status < 0:
        return Crashed("killed by a signal")
    if exit_status > 0:
        line = _last_line(errors) or f"it ended with exit code {exit_status}"
        raise InstallRefusedError(
            "load",
            f"the package's code failed when it was imported: {line}",
            "Fix the code so it imports and its tests pass, then publish a new version.",
        )
    return b""


def load_check(  # noqa: PLR0913  # the version's site, module, package and number; its time limit and setup
    site: Path,
    module: str,
    package: str,
    version: str,
    *,
    time_limit_s: float = LOAD_TIME_LIMIT_S,
    setup: HostSetup = AS_THE_WORKER,
) -> bytes | Crashed:
    """What the version's code declares, as the bytes it printed, or how its process crashed.

    `module` is the package's module in `site`; it runs as `setup` says a host does. Raises
    `InstallRefusedError` ("load") for code that fails on import (an exit status of 1 or more, its
    last error line said) and for output past `MOST_OUTPUT`.
    """
    place = Place(setup)
    try:
        process = _start(site, [module, package, version, *setup.host_limits().arguments()], place)
        timed_out = threading.Event()
        timer = threading.Timer(time_limit_s, lambda: (timed_out.set(), place.kill(process)))
        errors = bytearray()
        assert process.stdout is not None and process.stderr is not None  # noqa: S101  # started with pipes
        reader = threading.Thread(target=_tail, args=(process.stderr, errors), daemon=True)
        reader.start()
        timer.start()
        try:
            with process.stdout:
                output = _read_capped(process.stdout)
            if len(output) > MOST_OUTPUT:
                place.kill(process)
                raise InstallRefusedError(
                    "load", "its output is larger than 1 MB", "Print nothing when the package's code is imported."
                )
            exit_status = process.wait()
        finally:
            timer.cancel()
            reader.join(time_limit_s)
        ended = _outcome(exit_status, timed_out.is_set(), bytes(errors), time_limit_s)
    finally:
        place.free()
    return ended if isinstance(ended, Crashed) else output
