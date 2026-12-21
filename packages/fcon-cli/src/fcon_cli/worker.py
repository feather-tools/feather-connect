"""`fcon worker [--package <dir> ...]`: a worker hosting those package folders, or none yet (running-work).

`fcon worker --check-isolation` runs, on this machine, the steps a production worker needs to
keep its package hosts apart, and says which passed (host-isolation, decision 1).

Each folder is laid out as `fcon new` lays out a project; its package's name and version are its
`pyproject.toml`'s. Before it starts, the worker checks each folder's code is the version the
catalog recorded (`fcon_server.worker.code`), and refuses through the error helper when it is not.
It then runs the supervisor (`fcon_server.worker.supervisor`) as `system:worker` in the request's
tenant, until `stop` is set.
"""

import signal
import threading
from dataclasses import replace
from pathlib import Path
from typing import TextIO

from fcon_cli import problems
from fcon_cli.problems import ProblemError
from fcon_cli.project.findings import Report
from fcon_cli.project.layout import load
from fcon_cli.services import open_store
from fcon_cli.settings import DatabaseSettings
from fcon_sdk import CONTRACT
from fcon_server.hosting import isolation
from fcon_server.hosting.isolation import IsolationRefusedError, Step, check_isolation
from fcon_server.hosting.process import AS_THE_WORKER, HostSetup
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


def checked_code(store: Store, context: Context, folder: Path, setup: HostSetup = AS_THE_WORKER) -> HostedCode:
    """The package version in `folder` and where its code is, once its code is found to be what the catalog recorded.

    Its code is read as `setup` says the worker's hosts run: as a pool user on a production worker.

    Raises `ProblemError` for code that cannot be read or is not the recorded version.
    """
    project = load(folder, Report("worker"))
    hosted = Hosted(project.package, project.version)
    try:
        check_code(store, context, folder / "src", project.module, hosted, setup)
    except CodeDiffersError:
        raise ProblemError(problems.code_differs(hosted.package, hosted.version)) from None
    except CodeNotReadError as err:
        raise ProblemError(problems.code_not_read(hosted.package, hosted.version, err.reason)) from None
    contract = project.project_file.get("contract")  # the host refuses one its flow library does not support
    return HostedCode(hosted, folder / "src", project.module, contract if isinstance(contract, int) else CONTRACT)


def _refusal(step: Step) -> ProblemError:
    """The error helper's words for a worker that can't keep its hosts apart: the step, what to do, and the way to run unisolated."""
    return ProblemError(problems.not_isolated(step.name, step.found, step.fix))


def prepared(worker: WorkerSettings) -> WorkerSettings:
    """`worker` with how its hosts start, decided as it starts (host-isolation); raises `ProblemError` when it refuses to."""
    try:
        hosts = isolation.prepare_hosts(
            worker.host_users,
            unisolated=worker.hosts_unisolated,
            tasks_at_once=worker.tasks_at_once,
            limits=worker.host_limits,
            cache=worker.cache,
        )
    except IsolationRefusedError as refused:
        raise _refusal(refused.step) from None
    return replace(worker, hosts=hosts)


def run(settings: DatabaseSettings, folders: list[Path], stop: threading.Event, worker: WorkerSettings) -> None:
    """Runs a worker hosting the package version in each of `folders`, as `worker` says, until `stop` is set.

    Raises `ProblemError` for a worker that can't keep its hosts apart, and for a folder whose code
    cannot be read or is not the recorded version, before anything is written.
    """
    worker = prepared(worker)
    store = open_store(settings)
    context = Context(tenant_id=request_tenant(), actor=ACTOR, request_id=f"worker-{new_id()}")
    code = tuple(checked_code(store, context, folder, worker.hosts) for folder in folders)
    run_worker(store, context, code, stop, worker)


def show_isolation(settings: WorkerSettings, out: TextIO) -> None:
    """Prints on `out` each step of the isolation check, `ok` or `no`, then whether package hosts can run isolated here.

    Raises `ProblemError` naming the step that failed, what to do, and how to run hosts unisolated on purpose.
    """
    checked = check_isolation(settings.host_users, settings.tasks_at_once, settings.host_limits, cache=settings.cache)
    for step in checked.steps:
        print(f"{'ok' if step.passed else 'no'}  {step.name}: {step.found}", file=out)
    if checked.failed is not None:
        raise _refusal(checked.failed)
    print("Package hosts can run isolated on this machine.", file=out)
