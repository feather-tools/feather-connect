"""The simulator app (simulator/, openspec/changes/simulator-app) as a scenario
starts it: `uv run --project simulator fcon-simulator` on a free port of the
scenario's own, with only the settings the scenario names, waited for until
/readyz answers, its output in reports/logs/simulator.log, and stopped when
the scenario ends, after its pages close (World.stop_at_end). Its state file
(FCON_SIMULATOR_DATABASE) is in a folder of the scenario's own, removed when it
ends, so no scenario sees another's state; restart() stops it and starts it on
the same file.

It also runs the command to its end, for a scenario that expects it to refuse
to start, and gives the page objects (pages/simulator_*.py, pages/erp_*.py,
pages/pos_*.py) an HTTP client to its address. It never imports
the simulator's code: the suite drives it from outside, as it does the product.
"""

import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from support import stack

SIMULATOR_PROJECT = stack.REPO_ROOT / "simulator"
COMMAND = ["uv", "run", "--project", str(SIMULATOR_PROJECT), "fcon-simulator"]
READY_PATH = "/readyz"
LOG_NAME = "simulator"

# The settings it starts with unless a scenario names others: a test
# environment, on 127.0.0.1, with ERP 1 and POS 1 (their default seed).
ENVIRONMENT_SETTING = "FCON_ENVIRONMENT"
DEFAULT_SETTINGS = {
    ENVIRONMENT_SETTING: "test",
    "FCON_SIMULATOR_HOST": "127.0.0.1",
    "FCON_SIMULATOR_SYSTEMS": "erp-1,pos-1",
}
PORT_SETTING = "FCON_SIMULATOR_PORT"
DATABASE_SETTING = "FCON_SIMULATOR_DATABASE"
DATABASE_NAME = "simulator.sqlite3"

# A refusal ends at once; `uv run` may first sync the simulator's environment.
EXIT_TIMEOUT_S = 120


@dataclass
class Exit:
    """How a run of the command that was expected to end, ended."""

    code: int | None
    stderr: str
    timed_out: bool
    port: int


class Simulator:
    """One scenario's simulator: its settings, its process once started, and
    an HTTP client to its address."""

    def __init__(self, world):
        self.world = world
        self.folder = tempfile.mkdtemp(prefix="fcon-simulator-state-")
        self.settings = {**DEFAULT_SETTINGS, DATABASE_SETTING: str(Path(self.folder) / DATABASE_NAME)}
        self.base_url = None  # set once it runs
        self._process = None
        self._http = None

    def name_in_settings(self, name, value):
        """A setting the simulator is started with, beside the defaults."""
        self.settings[name] = value

    def start(self):
        """Starts the simulator, unless it already runs for this scenario, and
        waits until it is ready. Returns its base address."""
        if self.base_url is not None:
            return self.base_url
        port = stack.free_port()
        base_url = "http://127.0.0.1:%d" % port
        process = stack.start_service(
            LOG_NAME, COMMAND, {**self.settings, PORT_SETTING: str(port)}, base_url + READY_PATH,
            only_given_settings=True,
        )  # fmt: skip
        self.world.stop_at_end(process)
        self._process = process
        self.base_url = base_url
        return base_url

    def restart(self):
        """Stops the running simulator and starts it again on the same state
        file, as a developer stopping it and starting it later would."""
        if self._process is None:
            raise RuntimeError("the simulator is not running: start() it first")
        self.close_client()
        stack.stop(self._process)
        self._process = None
        self.base_url = None
        return self.start()

    def url(self, path):
        """The full address of `path` on the running simulator."""
        if self.base_url is None:
            raise RuntimeError("the simulator is not running: start() it first")
        return self.base_url + path

    def http(self):
        """A plain HTTP client to the running simulator (Playwright's request
        context: no browser needed), closed when the scenario ends."""
        if self._http is None:
            self._http = self.world.run.playwright.request.new_context(base_url=self.url(""))
        return self._http

    def run_until_it_exits(self):
        """Runs the command with the scenario's settings, on a free port, as a
        developer would, from an empty folder, and waits for it to end (or
        stops it after EXIT_TIMEOUT_S). Returns its Exit."""
        port = stack.free_port()
        env = stack.fcon_environment({**self.settings, PORT_SETTING: str(port)})
        own_group = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            if sys.platform == "win32"
            else {"start_new_session": True}
        )
        empty = tempfile.mkdtemp(prefix="fcon-simulator-")
        command = [shutil.which(COMMAND[0]) or COMMAND[0], *COMMAND[1:]]
        process = subprocess.Popen(
            command, cwd=empty, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            **own_group,
        )  # fmt: skip
        stack.track(process, "fcon-simulator")
        timed_out = False
        try:
            _out, err = process.communicate(timeout=EXIT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            timed_out = True
            stack.stop(process)
            _out, err = process.communicate()
        stack.forget(process)
        shutil.rmtree(empty, ignore_errors=True)
        stderr = err.decode("utf-8", errors="replace").replace("\r\n", "\n")
        return Exit(code=process.returncode, stderr=stderr, timed_out=timed_out, port=port)

    def close_client(self):
        """Closes the HTTP client, if one is open."""
        if self._http is not None:
            self._http.dispose()
            self._http = None

    def close(self):
        """Closes the HTTP client; the process itself is stopped by the World
        once the scenario's pages are closed, and its state folder removed
        after it (stack.stop_all at the latest)."""
        self.close_client()
        self.world.remove_at_end(self.folder)
