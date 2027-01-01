"""The operator's workers: `fcon worker --package <dir>` started in the
background, stopped or killed, and `fcon workers --json` read back (without
`--json`, for its words). The running-work scenarios.

A scenario's package is a small flow package this page object writes into a
folder of the scenario's own (`<package>-<version>/`, laid out as `fcon new`
lays out a project: `pyproject.toml` naming the package and its version,
`fcon.toml`, `src/<module>/`). Its dataset's source holds a given number of
records and behaves as the scenario says: it reads, hangs, crashes its host,
reads slowly, or records what it finds in its environment. Each record names
the version whose code read it. The flow of "orders" sends it to one or two
routes ("warehouse" when the words name none) whose destination writes each
record it gets to a file of the scenario's folder (`received/<route>/<key>.json`);
switched per route, it refuses every block with a `Fail`, or records what it
finds in its environment. The folder's path is written into the package's
code, as the switches file's is: the host that runs it starts with an empty
environment. The package's definitions file is written by
the flow library from that code (`fcon_sdk.write_catalog`) and recorded with
`fcon catalog record`, through the catalog's page object, on the scenario's
own database; every worker of the scenario runs on that database.

A run of a flow is queued with its plan task through support/engine_work.py
(`queue-run`), as the scheduler (#44) will; the run's state, its tasks, the
dataset's sealed versions and the route's deliveries are read from the
scenario's database.

The commands, their flags, the JSON answer's keys and every text the steps
rely on live here; the steps only ask questions.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from pages.database_commands import Result
from support import stack

# The commands and their flags.
WORKER = "worker"
WORKERS = "workers"
PACKAGE_FLAG = "--package"
JSON_FLAG = "--json"
DATABASE_SETTING = "FCON_DATABASE_URL"
REFUSED_EXIT = 2  # the error helper's exit code for a problem only a person can fix

# `fcon workers --json`: {"workers": [...], "unhosted": [...]}.
WORKERS_KEY = "workers"
WORKER_ID = "id"
CODE_VERSION = "code_version"
HOSTS = "hosts"
HOST_PACKAGE = "package"
HOST_VERSION = "version"
LAST_HEARD_FROM = "last_heard_from"  # ISO 8601, with its offset
GONE = "gone"
ISOLATION = "isolation"  # how the worker runs its package hosts: isolated, unisolated, development
UNHOSTED_KEY = "unhosted"  # package versions queued reads need and no live worker hosts
UNHOSTED_PACKAGE = "package"
UNHOSTED_VERSION = "version"
WAITING_KEY = "waiting"  # {"plan": 1, "read": 0, "seal": 0, "deliver": 0}: waiting work by kind
PLAN, READ, SEAL, DELIVER = "plan", "read", "seal", "deliver"
TASK_KINDS = (PLAN, READ, SEAL, DELIVER)

# What a worker refusing changed code says.
CODE_DIFFERS = "error: the code of %s differs from version %s in the catalog."
RECORD_IT_FIRST = "Record it first"

# How long the page object waits: a worker's first start may sync uv's environment.
START_TIMEOUT_S = stack.COMMAND_TIMEOUT_S
POLL_S = 1.0
GONE_AFTER_S = 30  # silent for three heartbeats of 10 s
GONE_MARGIN_S = 15  # a heartbeat's period, and the listing's own time

# The test packages: each declares these datasets, each read by a flow "<dataset>-copy" (a flow
# and its dataset cannot share a name in the catalog, so the words' flow "orders" is "orders-copy").
DATASETS_OF = {"orders": ("orders", "returns"), "invoices": ("invoices",)}
FLOW_SUFFIX = "-copy"
# The routes a dataset's flow sends it to, through the scenario's folder destination; every other
# dataset's flow sends it to a destination in memory.
DEFAULT_ROUTES = {"orders": ("warehouse",)}
RECEIVED_FOLDER = "received"  # received/<route>/<key>.json: one file per record a route received
RECORDS = 3  # what a dataset's source holds when the words don't say
DEFAULT_VERSION = "1.0"  # the version of a package when the words name none

# What a read does, switched per dataset at read time by the scenario's switches file, which
# lives outside the package folders: the packages' code never changes with a switch.
READS, HANGS, CRASHES, SLOW, LOOKS_AROUND = "reads", "hangs", "crashes", "slow", "looks-around"
STALLS = "stalls"  # gives its first record, then hangs
TOO_MUCH_MEMORY = "too-much-memory"  # a read that asks for more memory than its host may use
TOO_MUCH_BYTES = 4 * 1024**3  # what it asks for, at once: past HOST_MEMORY_MB, never really used
SWITCHES_FILE = "switches.json"
SLOW_RECORDS = 5
SLOW_BLOCK_S = 2  # a slow read: one record a block, one block every SLOW_BLOCK_S seconds
CRASH_EXIT = 70
ROUTE_SWITCH = "route:%s"  # a route's switch in the switches file
REFUSES = "refuses"  # a route whose destination refuses every block, with the reason under REFUSAL
REFUSAL = "route:%s:reason"
DATABASE_ADDRESS_FIELD = "found_database_address"
SECRET_KEY_FIELD = "found_secret_key"
CODE_FIELD = "read_by_version"

_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "A test package of the acceptance suite."
requires-python = ">=3.14"
dependencies = ["fcon-sdk"]
"""

_FCON_TOML = "contract = 1\n"

_INIT = '"""The test package %(package)s, written by the acceptance suite."""\n'

_MODULE_HEAD = '''"""The datasets of the test package %(package)s %(version)s.

Each source holds the records it is given; each record names the version whose
code read it. What a read does is switched per dataset, at read time, by the
scenario's switches file: read, hang, crash its process, read slowly, or
record what it finds in its environment. A route's destination writes each
record it gets to a file of the scenario's folder, or, switched, refuses every
block or records what it finds in its environment.
"""

import json
import os
import time
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

VERSION = "%(version)s"
SWITCHES = Path(%(switches)r)
RECEIVED = Path(%(received)r)


def _found(name):
    """Whether this process can see the setting `name`, or any value naming a Postgres address."""
    return name in os.environ or any(value.startswith("postgres") for value in os.environ.values())


def _switch(dataset):
    """What the scenario switched this dataset's reads to."""
    if not SWITCHES.exists():
        return "%(reads)s"
    return json.loads(SWITCHES.read_text(encoding="utf-8")).get(dataset, "%(reads)s")


class ScenarioDestination(fc.Destination):
    """A route's destination: each record it gets written to received/<route>/<key>.json in the scenario's folder.

    Switched per route by the scenario: refuse every block with a `Fail`, or record in each
    record it writes what it finds in its environment.
    """

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write(self, ctx, block):
        """Writes each change's record to its file (a delete removes it), unless the route refuses every block."""
        switch = _switch("%(route_switch)s" %% self.name)
        if switch == "%(refuses)s":
            raise fc.Fail(_switch("%(refusal)s" %% self.name))
        folder = RECEIVED / self.name
        folder.mkdir(parents=True, exist_ok=True)
        for change in block.changes:
            path = folder / (str(change.key) + ".json")
            if change.op == "delete":
                path.unlink(missing_ok=True)
                continue
            record = dict(change.record or {})
            if switch == "%(looks_around)s":
                record["%(database_field)s"] = _found("FCON_DATABASE_URL")
                record["%(secret_field)s"] = "FCON_SECRET_KEY" in os.environ
            path.write_text(json.dumps(record, default=str), encoding="utf-8")
        return fc.Outcomes.all_applied(block)


class ScenarioSource(MemorySource):
    """A dataset's records, one a block, read as the scenario's switch says."""

    def __init__(self, dataset, count):
        records = [{"id": number, "%(code_field)s": VERSION} for number in range(1, count + 1)]
        super().__init__(records, key="id", block_size=1)
        self.dataset = dataset

    def read(self, ctx, pos, partition=None):
        """Hangs, crashes its process, or reads each block (slowly, or with what it found)."""
        switch = _switch(self.dataset)
        if switch == "%(hangs)s":
            while True:
                time.sleep(1)
        if switch == "%(crashes)s":
            os._exit(%(crash_exit)d)
        if switch == "%(too_much_memory)s":
            bytearray(%(too_much_bytes)d)
        for block in super().read(ctx, pos, partition):
            if switch == "%(slow)s":
                time.sleep(%(slow_s)d)
            if switch == "%(looks_around)s":
                for record in block.records:
                    record["%(database_field)s"] = _found("FCON_DATABASE_URL")
                    record["%(secret_field)s"] = "FCON_SECRET_KEY" in os.environ
            yield block
            while switch == "%(stalls)s":
                time.sleep(1)
'''

# One dataset of the module, and the flow that reads it.
_MODULE_DATASET = '''

%(variable)s = fc.Dataset(
    "%(dataset)s", source=ScenarioSource("%(dataset)s", %(count)d), key="id", change=fc.Full()%(allow_empty)s
)
%(variable)s_flow = fc.Flow("%(dataset)s%(suffix)s", %(variable)s, to=[%(routes)s])
'''

# What "the developer has changed the package's code" adds: one more dataset.
_CHANGE = '''

refunds = fc.Dataset("refunds", source=MemorySource([], key="id"), key="id", change=fc.Full())
'''

# The engine's work and the stored records, through the product's own functions.
ENGINE_WORK = stack.ACCEPTANCE / "support" / "engine_work.py"

# The worker's settings a scenario sets.
READ_TIME_LIMIT_SETTING = "FCON_WORKER_READ_TIME_LIMIT"  # seconds
SHORT_READ_TIME_LIMIT_S = 5
TASKS_SETTING = "FCON_WORKER_TASKS"  # tasks at once
HOST_MEMORY_SETTING = "FCON_HOST_MEMORY_MB"  # what a host may use (host-isolation)
HOST_MEMORY_MB = 512  # room for a host to start (about 200 MB of address space), not for TOO_MUCH_BYTES
OUT_OF_MEMORY = "(out_of_memory)"  # how the worker's log line names a read's host that ran out of memory

# A task's row (#43's fcon.task and fcon.task_attempt), and what this change adds to it.
WAITING_STATES = ("queued",)  # waiting to run: no worker has claimed it
CLAIMED = "claimed"
ENDED_STATES = ("done", "failed", "cancelled")
DONE, FAILED = "done", "failed"
RETRIED = "retried"  # an attempt's outcome: to be tried again later
READ_COUNT_COLUMN = "records_read"  # records read, on the task, written at its end
CRASH_COUNT_COLUMN = "host_crash_count"
CRASHES_TO_FAIL = 3
CRASHED_THREE_TIMES = "crashed three times"  # in the failed attempt's message
OVER_TIME = "over its time limit"  # in an attempt's message; the setting that gives a read more time beside it
TRIES_TO_FAIL = 6  # the engine's tries of work that fails for now
READ_ENDS_WITHIN_S = 90  # a worker's start (uv may sync), its host's start, and the read
KILL_MARGIN_S = 30  # past a time limit: the next renewal, and the host's kill
MOMENTS_S = 15  # "moments ago": a heartbeat's period, and the listing's own time

_TASK = "SELECT state, not_before > statement_timestamp() AS later FROM fcon.task WHERE id = %(id)s"
_READ_COUNT = "SELECT " + READ_COUNT_COLUMN + " FROM fcon.task WHERE id = %(id)s"
_CRASH_COUNT = "SELECT " + CRASH_COUNT_COLUMN + " FROM fcon.task WHERE id = %(id)s"
_ATTEMPTS = "SELECT outcome, error_message FROM fcon.task_attempt WHERE task_id = %(id)s ORDER BY attempt, ended_at"
# "Time passes": the wait before a crashed read's next try (the engine's first is a minute), skipped.
_TRY_NOW = """
    UPDATE fcon.task SET not_before = statement_timestamp() WHERE id = %(id)s AND state = 'queued' RETURNING id
"""

# "Time passes" for a whole run: the wait before each of its queued tasks' next try, skipped. A try
# that made progress spends none, so its wait is skipped too.
_TRY_RUN_NOW = """
    UPDATE fcon.task SET not_before = statement_timestamp()
    WHERE run_id = %(id)s AND state = 'queued' AND not_before > statement_timestamp() RETURNING id
"""

# A run (#43's fcon.run), its tasks, the dataset's sealed versions and the route's deliveries (#36).
SUCCEEDED = "succeeded"
RUN_ENDED_STATES = (SUCCEEDED, FAILED, "cancelled", "skipped")
RUN_ENDS_WITHIN_S = 120  # a worker's start (uv may sync), its host's start, the plan, the read and the seal
DELIVERED_WITHIN_S = 60  # after the run: the deliver tasks' claims and their host's writes
DELIVERY_ENDED_STATES = ("applied", "failed", "skipped", "superseded", "reversed", "lost", "held")
DELIVERY_FAILED = "failed"
RETURNED_NOTHING = "returned no records"  # what a run whose read found nothing says, with the dataset's name

_RUN = "SELECT state FROM fcon.run WHERE id = %(id)s"
_RUN_TASKS = """
    SELECT task.kind, task.state, (
        SELECT attempt.error_message FROM fcon.task_attempt AS attempt
        WHERE attempt.tenant_id = task.tenant_id AND attempt.task_id = task.id
        ORDER BY attempt.attempt DESC, attempt.ended_at DESC LIMIT 1
    ) AS message
    FROM fcon.task AS task WHERE task.run_id = %(id)s ORDER BY task.created_at
"""
_SEALED_VERSIONS = """
    SELECT version.number, version.added FROM fcon.version AS version
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = version.tenant_id AND dataset.id = version.dataset_id
    WHERE dataset.name = %(name)s AND dataset.kind = 'dataset' AND version.state = 'sealed'
    ORDER BY version.number
"""
_DELIVERIES = """
    SELECT delivery.id, version.number, delivery.kind, delivery.state, delivery.reason, (
        SELECT string_agg(coalesce(attempt.error_message, ''), ' | ' ORDER BY attempt.number)
        FROM fcon.delivery_attempt AS attempt
        WHERE attempt.tenant_id = delivery.tenant_id AND attempt.delivery_id = delivery.id
    ) AS messages, (
        SELECT string_agg(task.state, ', ') FROM fcon.task AS task
        WHERE task.tenant_id = delivery.tenant_id AND task.delivery_id = delivery.id
    ) AS tasks
    FROM fcon.delivery AS delivery
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    LEFT JOIN fcon.version AS version ON version.tenant_id = delivery.tenant_id AND version.id = delivery.version_id
    WHERE route.name = %(name)s
    ORDER BY delivery.created_at
"""

_CATALOG_SCRIPT = """
import sys
import fcon_sdk as fc

fc.write_catalog(sys.argv[1], fc.import_declarations(sys.argv[2]), package=sys.argv[3], version=sys.argv[4])
"""


def _module(package):
    """The package's import name: "shop-flows" -> "shop_flows"."""
    return package.replace("-", "_")


def _workspace_fcon():
    """The workspace's own `fcon` executable, synced by the run's `uv run` boot.

    A worker is started with it directly, not through `uv run`: on Windows `uv run` ends at
    a stop signal while the worker under it goes on, and the scenario follows the worker.
    """
    scripts = stack.REPO_ROOT / ".venv" / ("Scripts" if sys.platform == "win32" else "bin")
    fcon = scripts / ("fcon.exe" if sys.platform == "win32" else "fcon")
    if not fcon.exists():
        raise AssertionError("no %s: run `uv sync` in the repository first" % fcon)
    return fcon


def _routes_code(routes, dataset):
    """The code of a flow's destinations: the scenario's folder destination for each route, else one in memory."""
    if not routes:
        return 'MemoryDestination("%s-destination")' % dataset
    return ", ".join('fc.Route(ScenarioDestination("%s"), name="%s")' % (route, route) for route in routes)


def package_of(dataset):
    """The test package that declares the dataset."""
    return next(package for package, datasets in DATASETS_OF.items() if dataset in datasets)


def other_dataset(dataset):
    """Another dataset its package declares: "orders" -> "returns"."""
    return next(each for each in DATASETS_OF[package_of(dataset)] if each != dataset)


class Workers:
    """The scenario's packages, reads and workers, and what `fcon workers` lists."""

    def __init__(self, world, catalog, folder=None):
        self.world = world
        self.catalog = catalog
        self._parent = folder  # the scenario's folder: one of this page's own when None, made when first needed
        self.folders = {}  # ("orders", "1.0") -> the folder written for that package version
        self.latest = {}  # "orders" -> the version written last
        self.record_counts = {}  # ("orders", "1.0") -> {"orders": 3, "returns": 3}
        self.switches = {}  # "orders" -> what its reads do (READS when not named); "route:warehouse" -> its writes
        self.holding = {}  # "orders" -> how many records its source holds, in the versions written from now on
        self.routes = dict(DEFAULT_ROUTES)  # "orders" -> the routes its flow sends it to
        self.not_empty = set()  # the datasets declared allow_empty=False in so many words
        self.runs = []  # (flow, run id) of every run queued, in order
        self.reads = []  # (dataset, version, task id) of every read queued, in order
        self.settings = {}  # the scenario's own worker settings
        self.runner = None  # runs `fcon` elsewhere (the standard setup's container); None: here
        self.process = None  # the latest worker started
        self.log = None  # where it writes what it prints
        self.exit_code = None
        self.worker_id = None  # the worker the scenario watches
        self.listing = None  # the latest `fcon workers --json`
        self._processes = []

    # -- the scenario's packages ---------------------------------------------

    def _scenario_folder(self):
        """The scenario's own folder: its packages, definitions files and workers' output."""
        if self._parent is None:
            self._parent = Path(tempfile.mkdtemp(prefix="fcon-workers-"))
        return self._parent

    def write_package(self, package, version, records=None):
        """The package version's folder, each of its datasets holding the
        number of records `records` gives it (RECORDS when it names none)."""
        folder = self._scenario_folder() / ("%s-%s" % (package, version))
        given = {**self.holding, **(records or {})}
        counts = {dataset: given.get(dataset, RECORDS) for dataset in DATASETS_OF[package]}
        names = {
            "package": package, "version": version, "switches": str(self._scenario_folder() / SWITCHES_FILE),
            "received": str(self._received()), "route_switch": ROUTE_SWITCH, "refuses": REFUSES, "refusal": REFUSAL,
            "reads": READS, "hangs": HANGS, "crashes": CRASHES, "slow": SLOW, "looks_around": LOOKS_AROUND,
            "stalls": STALLS,
            "too_much_memory": TOO_MUCH_MEMORY, "too_much_bytes": TOO_MUCH_BYTES,
            "slow_s": SLOW_BLOCK_S, "crash_exit": CRASH_EXIT, "code_field": CODE_FIELD,
            "database_field": DATABASE_ADDRESS_FIELD, "secret_field": SECRET_KEY_FIELD,
        }  # fmt: skip
        module = _MODULE_HEAD % names
        for dataset, count in counts.items():
            module += _MODULE_DATASET % {
                "variable": dataset.replace("-", "_"), "dataset": dataset, "count": count, "suffix": FLOW_SUFFIX,
                "allow_empty": ", allow_empty=False" if dataset in self.not_empty else "",
                "routes": _routes_code(self.routes.get(dataset), dataset),
            }  # fmt: skip
        code = folder / "src" / _module(package)
        code.mkdir(parents=True, exist_ok=True)
        (folder / "pyproject.toml").write_text(_PYPROJECT % names, encoding="utf-8")
        (folder / "fcon.toml").write_text(_FCON_TOML, encoding="utf-8")
        (code / "__init__.py").write_text(_INIT % names, encoding="utf-8")
        (code / "datasets.py").write_text(module, encoding="utf-8")
        self.folders[(package, version)] = folder
        self.latest[package] = version
        self.record_counts[(package, version)] = counts
        return folder

    def records_of(self, dataset, version):
        """How many records the dataset's source holds in that version of its package."""
        return self.record_counts[(package_of(dataset), version)][dataset]

    def _write_switches(self):
        (self._scenario_folder() / SWITCHES_FILE).write_text(json.dumps(self.switches), encoding="utf-8")

    def switch(self, dataset, behaviour):
        """From now on a read of the dataset, in any version, does what `behaviour` says."""
        self.switches[dataset] = behaviour
        self._write_switches()
        self.world.screen.note("the reads of %s switched to: %s" % (dataset, behaviour))

    def switch_route(self, route, behaviour, reason=None):
        """From now on the route's destination does what `behaviour` says: REFUSES (saying `reason`) or LOOKS_AROUND."""
        self.switches[ROUTE_SWITCH % route] = behaviour
        if reason is not None:
            self.switches[REFUSAL % route] = reason
        self._write_switches()
        self.world.screen.note("the route %s switched to: %s%s" % (route, behaviour, ", saying %r" % reason if reason else ""))

    def _not_written_yet(self, dataset, what):
        """Fails when the dataset's package was written already: `what` changes its code, which is recorded once."""
        if package_of(dataset) in self.latest:
            raise AssertionError("%s must come before the package %s is written and recorded" % (what, package_of(dataset)))

    def hold(self, dataset, count):
        """The dataset's source holds `count` records in the package versions written from now on."""
        self._not_written_yet(dataset, "what the source of %s holds" % dataset)
        self.holding[dataset] = count

    def send_to(self, dataset, *routes):
        """The dataset's flow sends it to these routes, each through the scenario's folder destination."""
        self._not_written_yet(dataset, "the routes of %s" % dataset)
        self.routes[dataset] = routes

    def may_not_be_empty(self, dataset):
        """The dataset is declared with allow_empty=False: a read that finds nothing may not empty it."""
        self._not_written_yet(dataset, "whether %s may be empty" % dataset)
        self.not_empty.add(dataset)

    def _received(self):
        """The folder the routes' destinations write each record they get to: received/<route>/<key>.json."""
        return self._scenario_folder() / RECEIVED_FOLDER

    def _workspace_python(self, script, arguments, env, stdin_text=""):
        """`uv run --project <repo> python <script> <arguments>`: the workspace's
        Python, with the flow library and the product; its finished process."""
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "python", str(script),
                   *arguments]  # fmt: skip
        env = stack.fcon_environment({"PYTHONIOENCODING": "utf-8", **env})
        try:
            return subprocess.run(  # noqa: S603 - our own uv, our own script
                command, cwd=str(self._scenario_folder()), env=env, input=stdin_text, capture_output=True,
                text=True, encoding="utf-8", timeout=stack.COMMAND_TIMEOUT_S)  # fmt: skip
        except subprocess.TimeoutExpired as err:  # say where it hung: the script dumps its stack (faulthandler)
            raise AssertionError(f"{script} timed out; its output:\n{err.stdout}\n{err.stderr}") from err

    def _definitions(self, package, version):
        """The package version's definitions, written by the flow library from its code."""
        folder = self.folders[(package, version)]
        path = self._scenario_folder() / ("%s-%s.definitions.json" % (package, version))
        script = self._scenario_folder() / "write_definitions.py"
        script.write_text(_CATALOG_SCRIPT, encoding="utf-8")
        done = self._workspace_python(script, [str(path), _module(package), package, version],
                                      {"PYTHONPATH": str(folder / "src")})  # fmt: skip
        if done.returncode != 0:
            raise AssertionError("the flow library did not write the definitions of %s %s:\n%s%s"
                                 % (package, version, done.stdout, done.stderr))  # fmt: skip
        return json.loads(path.read_text(encoding="utf-8"))

    def in_catalog(self, package, version, records=None):
        """The package version written and recorded in the catalog; None, or why not."""
        self.write_package(package, version, records)
        result = self.catalog.record(self._definitions(package, version))
        return None if result.ended_well() else "%s %s was not recorded: %r" % (package, version, result)

    def record_folder(self, folder, package, version):
        """A package version written elsewhere (pages/budget_project.py), taken as this scenario's and recorded in the
        catalog from its code's definitions: None, or why it was not recorded."""
        self.folders[(package, version)] = folder
        self.latest[package] = version
        result = self.catalog.record(self._definitions(package, version))
        return None if result.ended_well() else "%s %s was not recorded: %r" % (package, version, result)

    def ensure_in_catalog(self, package, version):
        """The package version in the catalog, unless the scenario has written it already; None, or why not."""
        return None if (package, version) in self.folders else self.in_catalog(package, version)

    def change_code(self):
        """The developer's change to the latest package version's code, not recorded."""
        package = next(reversed(self.latest))
        folder = self.folders[(package, self.latest[package])]
        with (folder / "src" / _module(package) / "datasets.py").open("a", encoding="utf-8") as file:
            file.write(_CHANGE)

    # -- a worker ---------------------------------------------------------------

    def _settings(self):
        """A worker's settings: the scenario's database, the run's secret key and key for secrets, its own."""
        return {DATABASE_SETTING: self.world.scenario_database, stack.SECRET_KEY_SETTING: stack.SECRET_KEY,
                stack.ENCRYPTION_KEY_SETTING: stack.ENCRYPTION_KEY, **self.settings}  # fmt: skip

    def worker_settings(self):
        """The settings a worker of the scenario starts with, for another command run as a worker would be."""
        return self._settings()

    def short_read_time_limit(self):
        """The scenario's workers stop a read after SHORT_READ_TIME_LIMIT_S."""
        self.settings[READ_TIME_LIMIT_SETTING] = str(SHORT_READ_TIME_LIMIT_S)

    def small_host_memory(self):
        """The scenario's workers' hosts may use HOST_MEMORY_MB of memory."""
        self.settings[HOST_MEMORY_SETTING] = str(HOST_MEMORY_MB)

    def one_task_at_a_time(self):
        """The scenario's workers take one task at once."""
        self.settings[TASKS_SETTING] = "1"

    def start(self, *packages):
        """A worker for the latest version written of each package."""
        return self.start_versions(*((package, self.latest[package]) for package in packages))

    def start_versions(self, *package_versions):
        """`fcon worker --package <dir> ...` for each (package, version), in the background, its output in a file."""
        arguments = [WORKER]
        for package_version in package_versions:
            arguments += [PACKAGE_FLAG, str(self.folders[package_version])]
        command = [str(_workspace_fcon()), *arguments]
        own_group = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            if sys.platform == "win32"
            else {"start_new_session": True}
        )
        self.log = self._scenario_folder() / ("worker-%d.log" % len(self._processes))
        with self.log.open("wb") as output:
            self.process = subprocess.Popen(  # noqa: S603 - our own uv, our own command
                command, cwd=str(self._scenario_folder()), env=stack.fcon_environment(self._settings()),
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, **own_group)  # fmt: skip
        stack.track(self.process, "fcon " + " ".join(arguments))
        self._processes.append(self.process)
        self.exit_code = None
        self.world.screen.note("$ fcon %s   (in the background)" % " ".join(arguments))
        return self.process

    def output(self):
        """What the latest worker printed so far."""
        if self.log is None or not self.log.exists():
            return ""
        return self.log.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")

    def _ended(self, timeout_s):
        """The latest worker's exit code once it ended, within timeout_s; None while it runs."""
        try:
            self.exit_code = self.process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return None
        stack.forget(self.process)
        return self.exit_code

    def kill(self):
        """The worker's whole process tree killed, without warning."""
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.process.pid)], check=False, capture_output=True)  # noqa: S603, S607
        else:
            os.killpg(self.process.pid, signal.SIGKILL)  # the group: the worker and its hosts
        self.process.wait(timeout=15)
        stack.forget(self.process)
        self.world.screen.note("the worker's process killed without warning")

    def ask_to_stop(self):
        """A stop signal, as an operator's Ctrl+C or the container's stop gives it."""
        if sys.platform == "win32":
            self.process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(self.process.pid, signal.SIGTERM)
        self.world.screen.note("the worker asked to stop")

    def stop(self):
        """The latest worker stopped, its process ended: the next one started takes its place."""
        self.ask_to_stop()
        if self._ended(stack.COMMAND_TIMEOUT_S) is None:
            raise AssertionError("the worker did not stop when asked to:\n%s" % self.output())

    def close(self):
        """Every worker of the scenario stopped, its package folders removed."""
        for process in self._processes:
            stack.stop(process)
        if self._parent is not None:
            shutil.rmtree(self._parent, ignore_errors=True)

    # -- the list of workers --------------------------------------------------

    def list_workers(self):
        """`fcon workers --json`, here or through the runner: its parsed answer, or None; and the result."""
        if self.runner is not None:
            code, out, err, timed_out = self.runner([WORKERS, JSON_FLAG])
        else:
            code, out, err, timed_out = stack.finish_fcon(stack.start_fcon([WORKERS, JSON_FLAG], self._settings()))
        result = Result("%s %s" % (WORKERS, JSON_FLAG), code, out, err, timed_out)
        self.world.screen.command("fcon " + result.command, out + err, code)
        try:
            self.listing = json.loads(out) if result.ended_well() else None
        except ValueError:
            self.listing = None
        return self.listing, result

    def hosts(self, worker):
        """The (package, version) pairs a listed worker hosts."""
        return [(host[HOST_PACKAGE], host[HOST_VERSION]) for host in worker[HOSTS]]

    def live(self, listing):
        """The listed workers not shown as gone."""
        return [worker for worker in listing[WORKERS_KEY] if not worker[GONE]]

    def _wait_for(self, found, timeout_s, what):
        """Lists the workers until found(listing) is true; None, or why it never was."""
        deadline = time.monotonic() + timeout_s
        listing, result = None, None
        while True:
            if self.process is not None and self.process.poll() is not None and self.worker_id is None:
                return "the worker ended (exit %s) before %s:\n%s" % (self.process.returncode, what, self.output())
            listing, result = self.list_workers()
            if listing is not None and found(listing):
                return None
            if time.monotonic() > deadline:
                return "after %d s, not %s; the last list: %r\nthe worker printed:\n%s" % (
                    timeout_s, what, result, self.output())  # fmt: skip
            time.sleep(POLL_S)

    def shows_one_worker_running_hosts(self, isolation):
        """Why the list does not come to show one live worker running its package hosts as `isolation` says, if it does not."""

        def found(listing):
            live = self.live(listing)
            return len(live) == 1 and live[0].get(ISOLATION) == isolation

        return self._wait_for(found, START_TIMEOUT_S, "one live worker running its hosts %s" % isolation)

    def shows_one_worker_hosting(self, package, version):
        """Why the list does not come to show one live worker hosting that version, if it does not."""

        def found(listing):
            live = self.live(listing)
            return len(live) == 1 and (package, version) in self.hosts(live[0])

        why = self._wait_for(found, START_TIMEOUT_S, "one worker hosting %s %s" % (package, version))
        if why is None:
            self.worker_id = self.live(self.listing)[0][WORKER_ID]
        return why

    def running(self, *package_versions):
        """A worker started for these (package, version) pairs, and seen hosting them; None, or why not."""
        self.start_versions(*package_versions)

        def found(listing):
            live = self.live(listing)
            return len(live) == 1 and set(package_versions) <= set(self.hosts(live[0]))

        why = self._wait_for(found, START_TIMEOUT_S, "one worker hosting %r" % (package_versions,))
        if why is None:
            self.worker_id = self.live(self.listing)[0][WORKER_ID]
        return why

    def heard_from_within(self, seconds):
        """Why the watched worker was not last heard from within `seconds`, if it was not."""
        worker = next(each for each in self.listing[WORKERS_KEY] if each[WORKER_ID] == self.worker_id)
        heard = datetime.fromisoformat(worker[LAST_HEARD_FROM])
        ago = (datetime.now(UTC) - heard).total_seconds()
        return None if -5 <= ago <= seconds else "last heard from %.1f s ago: %r" % (ago, worker)

    def shows_one_heard_from_within(self, seconds):
        """Why the list does not come to show one live worker, last heard from within `seconds`, if it does not."""
        why = self._wait_for(lambda listing: len(self.live(listing)) == 1, START_TIMEOUT_S, "one worker listed")
        if why is not None:
            return why
        self.worker_id = self.live(self.listing)[0][WORKER_ID]
        return self.heard_from_within(seconds)

    def hosts_no_package(self):
        """Why the watched worker hosts a package, if it does: until packages are installed (D-06), it hosts none."""
        listing, result = self.list_workers()
        if listing is None:
            return "the workers could not be listed: %r" % result
        hosts = [each[HOSTS] for each in listing[WORKERS_KEY] if each[WORKER_ID] == self.worker_id]
        return None if hosts == [[]] else "the worker hosts %r" % hosts

    def no_longer_listed(self):
        """Why the watched worker is still listed, gone or not, if it is."""
        listing, result = self.list_workers()
        if listing is None:
            return "the workers could not be listed: %r" % result
        listed = [each for each in listing[WORKERS_KEY] if each[WORKER_ID] == self.worker_id]
        return "the worker is still listed: %r" % listed if listed else None

    def shown_gone(self):
        """Why the watched worker is not shown as gone within half a minute and a heartbeat, if it is not."""

        def found(listing):
            return any(each[WORKER_ID] == self.worker_id and each[GONE] for each in listing[WORKERS_KEY])

        return self._wait_for(found, GONE_AFTER_S + GONE_MARGIN_S, "worker %s shown as gone" % self.worker_id)

    def says_unhosted(self, package, version):
        """Why the latest list does not say no worker hosts that version, if it does not."""
        listing = self.listing
        if listing is None:
            return "the workers could not be listed"
        unhosted = [(each[UNHOSTED_PACKAGE], each[UNHOSTED_VERSION]) for each in listing[UNHOSTED_KEY]]
        return None if (package, version) in unhosted else "%s %s is not among %r: %r" % (
            package, version, unhosted, listing)  # fmt: skip

    def printed(self):
        """What `fcon workers` prints, without --json: its lines."""
        code, out, err, timed_out = stack.finish_fcon(stack.start_fcon([WORKERS], self._settings()))
        result = Result(WORKERS, code, out, err, timed_out)
        self.world.screen.command("fcon " + result.command, out + err, code)
        assert result.ended_well(), "the workers could not be listed: %r" % result
        return [line.strip() for line in out.splitlines()]

    def look_at_list(self):
        """The operator lists the workers."""
        return self.list_workers()

    # -- reads, queued and ended ------------------------------------------------

    def _engine_work(self, what, asked):
        """support/engine_work.py: what it answered, as JSON."""
        asked = {"database_url": self.world.scenario_database, **asked}
        done = self._workspace_python(ENGINE_WORK, [what], {}, json.dumps(asked))
        if done.returncode != 0:
            raise AssertionError("engine_work.py %s failed:\n%s%s" % (what, done.stdout, done.stderr))
        return json.loads(done.stdout)

    def engine_work(self, what, asked):
        """support/engine_work.py on the scenario's database, for another page object: what it answered."""
        return self._engine_work(what, asked)

    def queue_read(self, dataset, version):
        """A read of the dataset, waiting to run on that version of its package: its task's id."""
        package = package_of(dataset)
        asked = {"package": package, "dataset": dataset, "flow": dataset + FLOW_SUFFIX, "version": version}
        task_id = self._engine_work("queue-read", asked)["task_id"]
        self.reads.append((dataset, version, task_id))
        self.world.screen.note("a read of %s waiting to run on %s %s (task %s)" % (dataset, package, version, task_id))
        return task_id

    def last_read(self, dataset=None):
        """The task id of the latest read queued (of that dataset, when named)."""
        return next(task for each, _version, task in reversed(self.reads) if dataset in (None, each))

    def _rows(self, query, task_id):
        """The rows of a plain query on the scenario's database, about that task."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(query, {"id": task_id}).fetchall()

    def _query(self, query, task_id):
        """The first row of a plain query on the scenario's database, about that task."""
        rows = self._rows(query, task_id)
        return rows[0] if rows else None

    def task_state(self, task_id):
        """The task's state, as its row holds it now."""
        return self._query(_TASK, task_id)[0]

    def still_waiting(self, task_id):
        """Why the task is no longer waiting to run, if it is not."""
        state = self.task_state(task_id)
        return None if state in WAITING_STATES else "the read is %s, not waiting" % state

    def _why(self, task_id, state, wanted):
        """What a task not in the state wanted shows: its attempts, and what the worker printed."""
        return "the read is %s, not %s; its attempts: %r; the worker printed:\n%s" % (
            state, wanted, self._rows(_ATTEMPTS, task_id), self.output())  # fmt: skip

    def _wait_for_state(self, task_id, states, timeout_s):
        """The task's state once it is one of `states`, or once the time or the worker ran out."""
        deadline = time.monotonic() + timeout_s
        while self.task_state(task_id) not in states and time.monotonic() < deadline and self.process.poll() is None:
            time.sleep(POLL_S)
        return self.task_state(task_id)

    def ended_done(self, task_id):
        """Why the task did not end done within the time a read takes, if it did not."""
        state = self._wait_for_state(task_id, ENDED_STATES, READ_ENDS_WITHIN_S)
        return None if state == DONE else self._why(task_id, state, DONE)

    def claimed(self, task_id):
        """Why no worker came to claim the task, if none did."""
        state = self._wait_for_state(task_id, (CLAIMED, *ENDED_STATES), READ_ENDS_WITHIN_S)
        return None if state == CLAIMED else self._why(task_id, state, CLAIMED)

    def records_read(self, task_id):
        """The read's count of records read, as its task holds it."""
        return self._query(_READ_COUNT, task_id)[0]

    def stored_records(self, dataset):
        """The records stored in the dataset's open versions: read, ready to be sealed."""
        return self._engine_work("stored", {"package": package_of(dataset), "dataset": dataset})["records"]

    def read_by_own_version(self):
        """Why each read's records were not read by the code of its own version, if they were not."""
        problems = []
        for dataset, version, _task in self.reads:
            read_by = [record.get(CODE_FIELD) for record in self.stored_records(dataset)]
            expected = [version] * self.records_of(dataset, version)
            if read_by != expected:
                problems.append("%s: read by %r, expected %r" % (dataset, read_by, expected))
        return "; ".join(problems) or None

    def found_in_environment(self, dataset):
        """What the package's code found, over every stored record: (a database address?, a secret key?)."""
        records = self.stored_records(dataset)
        if not records:
            raise AssertionError("no records stored for %s" % dataset)
        return (any(record.get(DATABASE_ADDRESS_FIELD) for record in records),
                any(record.get(SECRET_KEY_FIELD) for record in records))  # fmt: skip

    # -- reads that hang or crash ----------------------------------------------

    def past_time_limit(self, task_id):
        """Waits until an attempt of the read has ended, past its time limit; None, or why none did."""
        deadline = time.monotonic() + READ_ENDS_WITHIN_S + SHORT_READ_TIME_LIMIT_S + KILL_MARGIN_S
        while not self._rows(_ATTEMPTS, task_id) and time.monotonic() < deadline and self.process.poll() is None:
            time.sleep(POLL_S)
        return None if self._rows(_ATTEMPTS, task_id) else self._why(task_id, self.task_state(task_id), "stopped")

    def stopped_for_later(self, task_id):
        """Why the read was not stopped, to be tried again later, if it was not."""
        state, later = self._query(_TASK, task_id)
        attempts = self._rows(_ATTEMPTS, task_id)
        if state in WAITING_STATES and later and attempts and attempts[-1][0] == RETRIED:
            return None
        return "the read is %s (to be tried later: %s); its attempts: %r" % (state, later, attempts)

    def stopped_for_memory(self, task_id):
        """Why the read was not stopped for running out of memory, to be tried again later, if it was not."""
        deadline = time.monotonic() + READ_ENDS_WITHIN_S
        while not self._rows(_ATTEMPTS, task_id) and time.monotonic() < deadline and self.is_running():
            time.sleep(POLL_S)
        later = self.stopped_for_later(task_id)
        if later is not None:
            return later
        output = self.output()
        return None if OUT_OF_MEMORY in output else "the worker never said %r of the read:\n%s" % (OUT_OF_MEMORY, output)

    def tried_until_ended(self, task_id):
        """Lets the worker try the read until it ends, each wait before a try skipped; None, or why it never ended."""
        deadline = time.monotonic() + READ_ENDS_WITHIN_S * CRASHES_TO_FAIL
        while self.task_state(task_id) not in ENDED_STATES and time.monotonic() < deadline:
            if self.process.poll() is not None:
                break
            self._rows(_TRY_NOW, task_id)
            time.sleep(POLL_S)
        state = self.task_state(task_id)
        return None if state in ENDED_STATES else self._why(task_id, state, "ended")

    def failed_as_crashing(self, task_id):
        """Why the read is not failed, saying its package crashed three times, if it is not."""
        state = self.task_state(task_id)
        attempts = self._rows(_ATTEMPTS, task_id)
        message = attempts[-1][1] if attempts else None
        if state != FAILED or not message or CRASHED_THREE_TIMES not in message:
            return self._why(task_id, state, "failed, saying %r" % CRASHED_THREE_TIMES)
        crashes = self._query(_CRASH_COUNT, task_id)[0]
        return None if crashes == CRASHES_TO_FAIL else "the read counts %r crashes, not %d" % (crashes, CRASHES_TO_FAIL)

    def failed_over_time(self, task_id):
        """Why the read is not failed after its six tries, saying it is over its time limit and what to set, if it is not."""
        state = self.task_state(task_id)
        attempts = self._rows(_ATTEMPTS, task_id)
        message = attempts[-1][1] if attempts else ""
        if state != FAILED or OVER_TIME not in message or READ_TIME_LIMIT_SETTING not in message:
            return self._why(task_id, state, "failed, saying %r and %r" % (OVER_TIME, READ_TIME_LIMIT_SETTING))
        return None if len(attempts) == TRIES_TO_FAIL else "the read was tried %d times" % len(attempts)

    # -- runs, from waiting to their deliveries --------------------------------

    def _select(self, query, **params):
        """The rows of a plain query on the scenario's database."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(query, params).fetchall()

    def queue_run(self, dataset):
        """A run of the dataset's flow, started by hand and waiting, with its plan task: the run's id.

        The dataset's package is written and recorded first, unless the scenario has done it.
        """
        package = package_of(dataset)
        version = self.latest.get(package, DEFAULT_VERSION)
        problem = self.ensure_in_catalog(package, version)
        if problem is not None:
            raise AssertionError(problem)
        asked = {"package": package, "flow": dataset + FLOW_SUFFIX, "version": version}
        run_id = self._engine_work("queue-run", asked)["run_id"]
        self.runs.append((dataset, run_id))
        self.world.screen.note("a run of %s waiting, with its plan task, on %s %s (run %s)"
                               % (dataset + FLOW_SUFFIX, package, version, run_id))  # fmt: skip
        return run_id

    def run_project_flow(self, folder, package, flow, version):
        """A run of a flow of a project written and recorded elsewhere (pages/delivery_project.py), queued with
        its plan task on that version, and a worker for the project's folder started: the run's id."""
        run_id = self.queue_project_flow(folder, package, flow, version)
        self.start_versions((package, version))
        return run_id

    def queue_project_flow(self, folder, package, flow, version):
        """A run of a flow of a project written and recorded elsewhere, queued with its plan task on that version, for
        a worker on the project's folder: the run's id."""
        self.folders[(package, version)] = folder
        self.latest[package] = version
        run_id = self._engine_work("queue-run", {"package": package, "flow": flow, "version": version})["run_id"]
        self.runs.append((flow, run_id))
        self.world.screen.note("a run of %s waiting on %s %s (run %s)" % (flow, package, version, run_id))
        return run_id

    def is_running(self):
        """Whether the latest worker started is still running."""
        return self.process is not None and self.process.poll() is None

    def last_run(self):
        """The id of the latest run queued."""
        return self.runs[-1][1]

    def run_state(self, run_id):
        """The run's state, as its row holds it now."""
        return self._select(_RUN, id=run_id)[0][0]

    def _run_shown(self, run_id):
        """The run as a failure message shows it: its state, each task's kind, state and last error, and the worker's output."""
        tasks = "; ".join("%s %s%s" % (kind, state, " (%s)" % message if message else "")
                          for kind, state, message in self._select(_RUN_TASKS, id=run_id))  # fmt: skip
        return "the run is %s; its tasks: %s\nthe worker printed:\n%s" % (
            self.run_state(run_id), tasks or "none", self.output())  # fmt: skip

    def _run_ended(self, run_id):
        """The run's state once it ended, or once RUN_ENDS_WITHIN_S or the worker ran out."""
        deadline = time.monotonic() + RUN_ENDS_WITHIN_S
        while self.run_state(run_id) not in RUN_ENDED_STATES and time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                break
            time.sleep(POLL_S)
        return self.run_state(run_id)

    def run_shown(self, run_id):
        """The run as a failure message shows it, for another page object: its state, its tasks, the worker's output."""
        return self._run_shown(run_id)

    def run_ended(self, run_id):
        """The run's state once it ended, succeeded or not, or once RUN_ENDS_WITHIN_S or the worker ran out."""
        return self._run_ended(run_id)

    def run_ended_waits_skipped(self, run_id):
        """The run's state once it ended, each wait before a task's next try skipped ("time passes"), its tries all its own;
        or once the worker ran out, or after RUN_ENDS_WITHIN_S for each of CRASHES_TO_FAIL tries.

        For a run whose task fails for now try after try: the engine's waits add up to about 30 minutes.
        """
        deadline = time.monotonic() + RUN_ENDS_WITHIN_S * CRASHES_TO_FAIL
        while self.run_state(run_id) not in RUN_ENDED_STATES and time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                break
            self._rows(_TRY_RUN_NOW, run_id)
            time.sleep(POLL_S)
        return self.run_state(run_id)

    def run_succeeded(self, run_id):
        """Why the run did not end succeeded within RUN_ENDS_WITHIN_S, if it did not."""
        state = self._run_ended(run_id)
        if state == SUCCEEDED:
            return None
        return "the run did not succeed within %d s; %s" % (RUN_ENDS_WITHIN_S, self._run_shown(run_id))

    def run_failed_saying(self, run_id, *texts):
        """Why the run did not end failed, a failed task of it saying every one of `texts`, if it did not."""
        state = self._run_ended(run_id)
        messages = [message or "" for _kind, task_state, message in self._select(_RUN_TASKS, id=run_id)
                    if task_state == FAILED]  # fmt: skip
        if state == FAILED and any(all(text in message for text in texts) for message in messages):
            return None
        return "the run did not end failed, saying %r, within %d s; %s" % (texts, RUN_ENDS_WITHIN_S, self._run_shown(run_id))

    def sealed_versions(self, dataset):
        """The dataset's sealed versions: (number, records added) of each, in order."""
        name = "%s.%s" % (package_of(dataset), dataset)
        return [(number, added) for number, added in self._select(_SEALED_VERSIONS, name=name)]

    def deliveries_of(self, name):
        """The deliveries of the route named in full ("shop-flows.prices"), each a dict: id, version (its number),
        kind, state, reason, messages, tasks."""
        columns = ("id", "version", "kind", "state", "reason", "messages", "tasks")
        return [dict(zip(columns, row, strict=True)) for row in self._select(_DELIVERIES, name=name)]

    def deliveries(self, route, dataset="orders"):
        """The route's deliveries, each a dict: id, version (its number), kind, state, reason, messages, tasks."""
        return self.deliveries_of("%s.%s" % (package_of(dataset), route))

    def route_delivery_failed_saying(self, name, *texts):
        """Why no delivery of the route named in full ended failed, saying every one of `texts`, within
        DELIVERED_WITHIN_S of the latest run's end, if none did."""
        if self.runs:
            self._run_ended(self.last_run())
        deadline = time.monotonic() + DELIVERED_WITHIN_S
        while (not any(each["state"] in DELIVERY_ENDED_STATES for each in self.deliveries_of(name))
               and time.monotonic() < deadline):  # fmt: skip
            if self.process is not None and self.process.poll() is not None:
                break
            time.sleep(POLL_S)
        deliveries = self.deliveries_of(name)
        for delivery in deliveries:
            said = "%s %s" % (delivery["reason"] or "", delivery["messages"] or "")
            if delivery["state"] == DELIVERY_FAILED and all(text in said for text in texts):
                return None
        run = self._run_shown(self.last_run()) if self.runs else "no run queued"
        return "no delivery of %s ended failed, saying %r, within %d s; its deliveries: %r; %s" % (
            name, texts, DELIVERED_WITHIN_S, deliveries, run)  # fmt: skip

    def received(self, route):
        """The records the route's destination wrote to its folder, by their key."""
        folder = self._received() / route
        if not folder.is_dir():
            return {}
        return {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.glob("*.json"))}

    def _deliveries_shown(self, route):
        """What a failure message shows of the route: its deliveries, what it received, the latest run."""
        run = self._run_shown(self.last_run()) if self.runs else "no run queued"
        return "the route %s received %r; its deliveries: %r; %s" % (
            route, sorted(self.received(route)), self.deliveries(route), run)  # fmt: skip

    def received_records(self, route, count):
        """Why the route's folder did not come to hold `count` records, if it did not: within DELIVERED_WITHIN_S
        of the latest run's end (deliveries go on after it), the run given RUN_ENDS_WITHIN_S to end."""
        if self.runs:
            self._run_ended(self.last_run())
        deadline = time.monotonic() + DELIVERED_WITHIN_S
        while len(self.received(route)) < count and time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                break
            time.sleep(POLL_S)
        if len(self.received(route)) == count:
            return None
        return "the route %s did not receive %d records within %d s; %s" % (
            route, count, DELIVERED_WITHIN_S, self._deliveries_shown(route))  # fmt: skip

    def found_by_destination(self, route):
        """What the route's destination code found, over every record it received: (a database address?, a secret key?)."""
        records = self.received(route).values()
        return (any(record.get(DATABASE_ADDRESS_FIELD) for record in records),
                any(record.get(SECRET_KEY_FIELD) for record in records))  # fmt: skip

    def received_nothing(self, route):
        """Why the route received a record or has a delivery, if it did."""
        if not self.received(route) and not self.deliveries(route):
            return None
        return "the route %s was sent something; %s" % (route, self._deliveries_shown(route))

    def delivery_failed_saying(self, route, version, text):
        """Why the route's delivery of that version did not end failed, saying `text`, within DELIVERED_WITHIN_S."""
        deadline = time.monotonic() + DELIVERED_WITHIN_S

        def of_version():
            return [each for each in self.deliveries(route) if each["version"] == version]

        while not any(each["state"] in DELIVERY_ENDED_STATES for each in of_version()) and time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                break
            time.sleep(POLL_S)
        for delivery in of_version():
            said = "%s %s" % (delivery["reason"] or "", delivery["messages"] or "")
            if delivery["state"] == DELIVERY_FAILED and text in said:
                return None
        return "the delivery of version %d to %s did not end failed, saying %r, within %d s; %s" % (
            version, route, text, DELIVERED_WITHIN_S, self._deliveries_shown(route))  # fmt: skip

    # -- waiting work ------------------------------------------------------------

    def no_live_worker(self):
        """Why a live worker is listed, if one is."""
        listing, result = self.list_workers()
        if listing is None:
            return "the workers could not be listed: %r" % result
        live = self.live(listing)
        return "a worker is running: %r" % live if live else None

    def waiting_by_kind(self):
        """The latest list's waiting work, by kind ({"plan": 1, ...}); None when it does not say."""
        if self.listing is None:
            return None
        return self.listing.get(WAITING_KEY)

    # -- a worker that does not start ----------------------------------------

    def did_not_start(self):
        """Why the latest worker did not end, refusing, without ever being listed, if it did not."""
        code = self._ended(START_TIMEOUT_S)
        if code is None:
            return "the worker is still running after %d s:\n%s" % (START_TIMEOUT_S, self.output())
        listing, result = self.list_workers()
        if listing is None:
            return "the workers could not be listed: %r" % result
        if listing[WORKERS_KEY]:
            return "a worker was listed: %r" % listing
        return None if code == REFUSED_EXIT else "expected exit %d, got %s:\n%s" % (REFUSED_EXIT, code, self.output())

    def says_code_differs(self, package, version):
        """Why the worker did not say the package's code differs from the recorded version, if it did not."""
        output = self.output()
        missing = [text for text in (CODE_DIFFERS % (package, version), RECORD_IT_FIRST) if text not in output]
        if missing or "Traceback" in output:
            return "missing %r (or a traceback) in what the worker printed:\n%s" % (missing, output)
        return None
