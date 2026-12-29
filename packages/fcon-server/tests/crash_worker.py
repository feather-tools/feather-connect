"""One worker of a crash test as a process of its own, for `crash_kit.RealWorker` to kill or freeze.

    python crash_worker.py <database address> <tenant> <package> <its folder> <its module> <a lease's seconds>

It runs the product's own supervisor on the test's tenant, hosting the test's package at version 1.0.
"""

import sys
import threading
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from fcon_server.engine.settings import default_settings
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import HostedCode
from fcon_server.worker.supervisor import WorkerSettings, run_worker


def main(database_url: str, tenant: str, package: str, folder: str, module: str, lease_s: str) -> None:
    """Runs the worker until its process is ended."""
    lease = timedelta(seconds=float(lease_s))
    engine = replace(default_settings(), lease=lease, renew_every=lease / 3)
    run_worker(
        Store(OneConnectionEach(database_url, "fcon-crash-worker"), SystemClock(), new_id),
        Context(tenant_id=tenant, actor="system:worker", request_id="crash-worker"),
        (HostedCode(Hosted(package, "1.0"), Path(folder), module),),
        threading.Event(),
        WorkerSettings(engine=engine),
    )


if __name__ == "__main__":
    main(*sys.argv[1:])
