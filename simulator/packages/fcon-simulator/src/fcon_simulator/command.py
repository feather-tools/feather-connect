"""The `fcon-simulator` command: reads the settings, finds the systems, and serves the app with Uvicorn.

Refuses to start with production settings (design decision 7). An expected problem prints what
is wrong and what to do, with no traceback, and ends with exit code 2. Each call a system answers
is one line on stderr: `simulator <system> <METHOD> <path> <status> <ms>ms`.
"""

import logging
import os
import signal
import sys
from collections.abc import Callable, Mapping
from types import FrameType
from typing import NoReturn

import uvicorn
from fastapi import FastAPI

from fcon_simulator.app import build_app
from fcon_simulator.plugins import installed_systems, pick_systems
from fcon_simulator.problems import Problem
from fcon_simulator.settings import Settings, read_settings
from fcon_simulator.store import Store

PROBLEM_EXIT_CODE = 2  # the settings could not be used; nothing was started
# What a host or a person at a terminal sends to stop it (Windows: Ctrl+Break). Uvicorn shuts down
# gracefully, then raises the signal again to the handler it found: `_stop`.
STOP_SIGNALS = [sig for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", None)) if sig is not None]

logger = logging.getLogger("fcon_simulator")

type Serve = Callable[[FastAPI, Settings], None]


def main() -> int:
    """Run the command with this process's environment; its exit code."""
    return run(os.environ, serve)


def run(environ: Mapping[str, str], serve_app: Serve) -> int:
    """Read the settings from `environ`, pick the systems and hand the app to `serve_app`; the exit code.

    The state file is opened first and closed once `serve_app` returns (the app has stopped).
    """
    try:
        settings = read_settings(environ)
        systems = pick_systems(installed_systems(), settings.systems)
        store = Store(settings.database)
    except Problem as problem:
        print(problem.text(), file=sys.stderr)
        return PROBLEM_EXIT_CODE
    try:
        hosts = (settings.host, *settings.allowed_hosts)
        app = build_app(systems, seed=settings.seed, hosts=hosts, store=store)
    except Problem as problem:  # an entry the state file holds that a system no longer takes
        store.close()
        print(problem.text(), file=sys.stderr)
        return PROBLEM_EXIT_CODE
    try:
        serve_app(app, settings)
    finally:
        store.close()
    return 0


def serve(app: FastAPI, settings: Settings) -> None:
    """Serve `app` with Uvicorn until stopped; one line per call answered, on stderr.

    A stop signal ends it with exit status 0 once Uvicorn has shut down, as `fcon server` does.
    """
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    logger.info("Feather Connect simulator on http://%s:%d/ (stop it with Ctrl+C)", settings.host, settings.port)
    for stop_signal in STOP_SIGNALS:
        signal.signal(stop_signal, _stop)
    uvicorn.run(app, host=settings.host, port=settings.port, access_log=False, log_level="warning")


def _stop(_signum: int, _frame: FrameType | None) -> NoReturn:
    """End the command on a stop signal, with exit status 0 (the state file is closed on the way out)."""
    raise SystemExit(0)
