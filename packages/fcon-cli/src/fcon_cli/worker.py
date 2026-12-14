"""`fcon worker [--package <dir> ...]`: a worker hosting those package folders, or none yet (running-work).

Each folder is laid out as `fcon new` lays out a project; its package's name and version are its
`pyproject.toml`'s. Before it starts, the worker checks each folder's code is the version the
catalog recorded (`fcon_server.worker.code`), and refuses through the error helper when it is not.
It then runs the supervisor (`fcon_server.worker.supervisor`) as `system:worker` in the request's
tenant, until `stop` is set.
"""

import signal
import threading
from pathlib import Path

from fcon_cli import problems
from fcon_cli.problems import ProblemError
from fcon_cli.project.findings import Report
from fcon_cli.project.layout import load
from fcon_cli.services import open_store
from fcon_cli.settings import DatabaseSettings
from fcon_sdk import CONTRACT
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store
from fcon_server.users.tenant import request_tenant
from fcon_server.worker.code import CodeDiffersError, CodeNotReadError, check_code
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import HostedCode
from fcon_server.worker.supervisor import WorkerSettings, run_worker

ACTOR = "system:worker"

# What a container or a person at a terminal sends to stop it (as `fcon server`).
STOP_SIGNALS = [sig for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", None)) if sig is not None]


def stop_on_signals(stop: threading.Event) -> None:
    """Has a stop signal set `stop`, so the worker marks itself stopped and the command ends with 0."""
    for sig in STOP_SIGNALS:
        signal.signal(sig, lambda _signum, _frame: stop.set())


def checked_code(store: Store, context: Context, folder: Path) -> HostedCode:
    """The package version in `folder` and where its code is, once its code is found to be what the catalog recorded.

    Raises `ProblemError` for code that cannot be read or is not the recorded version.
    """
    project = load(folder, Report("worker"))
    hosted = Hosted(project.package, project.version)
    try:
        check_code(store, context, folder / "src", project.module, hosted)
    except CodeDiffersError:
        raise ProblemError(problems.code_differs(hosted.package, hosted.version)) from None
    except CodeNotReadError as err:
        raise ProblemError(problems.code_not_read(hosted.package, hosted.version, err.reason)) from None
    contract = project.project_file.get("contract")  # the host refuses one its flow library does not support
    return HostedCode(hosted, folder / "src", project.module, contract if isinstance(contract, int) else CONTRACT)


def run(settings: DatabaseSettings, folders: list[Path], stop: threading.Event, worker: WorkerSettings) -> None:
    """Runs a worker hosting the package version in each of `folders`, as `worker` says, until `stop` is set.

    Raises `ProblemError` for a folder whose code cannot be read or is not the recorded version, before anything
    is written.
    """
    store = open_store(settings)
    context = Context(tenant_id=request_tenant(), actor=ACTOR, request_id=f"worker-{new_id()}")
    code = tuple(checked_code(store, context, folder) for folder in folders)
    run_worker(store, context, code, stop, worker)
