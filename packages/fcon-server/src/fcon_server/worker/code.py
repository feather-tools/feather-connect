"""Whether a package folder's code is the version the catalog recorded (running-work, "Only matching code is hosted").

The worker checks each package it is asked to host before it starts. The code's definitions are
read by the load check (`fcon_server.worker.load_check`): in a process of its own, with a host's
environment, run as the worker's hosts run (a pool user's, with a host's limits, on a production
worker): package code never runs in the worker's process, which holds the database address, nor
as the worker's user. Their checksum is the one
`fcon catalog record` computes (`fcon_server.catalog.definitions`).
"""

from pathlib import Path

from fcon_server.catalog.definitions import parse_definitions
from fcon_server.catalog.recording import recorded_checksum
from fcon_server.hosting.process import AS_THE_WORKER, HostSetup
from fcon_server.registry.install_refusals import InstallRefusedError
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.load_check import Crashed, load_check

READ_DEFINITIONS_WITHIN_S = 60.0  # importing a package's code, as a host starting does


class CodeNotReadError(Exception):
    """The package's code could not be imported, or declares something wrong: `reason` is its last error line."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class CodeDiffersError(Exception):
    """The package's code is not the code of the version the catalog recorded: record it first."""


def code_checksum(source: Path, module: str, *, package: str, version: str, setup: HostSetup = AS_THE_WORKER) -> str:
    """The checksum of the definitions the package's code in `source` declares, as `package` at `version`.

    The code runs as `setup` says the worker's hosts run. Raises `CodeNotReadError` when the code
    cannot be imported, its check crashes, or its declarations are wrong.
    """
    try:  # absolute: the check runs in a folder of its own, not where the worker started
        output = load_check(
            source.resolve(), module, package, version, time_limit_s=READ_DEFINITIONS_WITHIN_S, setup=setup
        )
    except InstallRefusedError as refused:
        raise CodeNotReadError(refused.problem) from None
    if isinstance(output, Crashed):
        raise CodeNotReadError(f"its check crashed: {output.why}")
    return parse_definitions(output).checksum


def check_code(  # noqa: PLR0913  # the store, the caller, the code and its version, and how hosts run
    store: Store, context: Context, source: Path, module: str, hosted: Hosted, setup: HostSetup = AS_THE_WORKER
) -> None:
    """Refuses package code in `source` that is not what the catalog recorded as that package version.

    The code is read as `setup` says the worker's hosts run.

    Raises `CodeDiffersError` when its definitions' checksum differs from the recorded one, and
    `CodeNotReadError` when the code cannot be read.
    """
    checksum = code_checksum(source, module, package=hosted.package, version=hosted.version, setup=setup)
    with store.transaction(context) as tx:
        recorded = recorded_checksum(tx, hosted.package, hosted.version)
    if recorded != checksum:
        raise CodeDiffersError
