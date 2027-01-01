"""The hub of a durability run: its database in Docker, two servers, two workers, and what goes wrong with them.

`scripts/durability_run.py` starts one, sends it work and breaks it with `HubFaults`. The hub reaches its database
through a relay (`relay.py`), which slows or cuts the connection. A process or the database is killed
outright, a worker with its packages' processes, and started again after a while, as an operator's service
manager does. The package's code is here too: the shop's three systems, each found in its own way.
"""

import base64
import contextlib
import http.client
import json
import os
import random
import secrets
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, LiteralString

import psycopg
from process_tree import kill_tree
from relay import Relay
from restore_drill import DrillError, Pace, answer, fcon_command, free_port, required, run_command, wait_until

from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.tenant import DEFAULT_TENANT

IMAGE = "postgres:18"
LABEL = "fcon-durability-run"  # the run's container carries it, to find a leftover
PACKAGE, MODULE, VERSION = "durability-flows", "durability_flows", "1.0"
SECRET = secrets.token_urlsafe(24)
ORDERS, POLLED, COMPARED = "orders", "polled", "compared"  # each a dataset; its flow is `<dataset>-out`
SWITCHED_OFF = "0 0 1 1 *"  # a schedule that does not come up during a run
START_WITHIN_S = 120.0

CODE = '''"""The durability run's package: three systems of the shop, copied to the warehouse."""

import json
import urllib.request

import fcon_sdk as fc

URLS = %(urls)r


def ask(url, **asked):
    """One question to a system outside, as JSON; an answer that never comes is a passing error."""
    request = urllib.request.Request(url, data=json.dumps(asked, default=str).encode())
    try:
        with urllib.request.urlopen(request, timeout=120) as answer:
            return json.loads(answer.read())
    except (OSError, ValueError) as err:
        raise fc.Retry(reason="no answer: " + type(err).__name__)


def paged(url, after, place):
    """Every page of a system's list, or of its changes, past `after`."""
    while True:
        page = ask(url, after=after)
        yield page["orders"], page["last"]
        if page["last"]:
            return
        after = page["orders"][-1][place]


class Shop(fc.Source):
    """A system whose changes are named by events, asked for by key, or listed whole."""

    connection = "shop"

    def __init__(self, name):
        self.url = URLS[name]

    def list_all(self, ctx):
        """Every order it has, a page a block."""
        for orders, last in paged(self.url + "/shop/list", 0, "id"):
            yield fc.Block(orders, last=last)

    def fetch(self, ctx, keys):
        """What it has now of each key."""
        found = {str(each["id"]): each for each in ask(self.url + "/shop/fetch", keys=list(keys))}
        yield fc.Block(list(found.values()), deletes=[fc.Deleted(key) for key in keys if key not in found], last=True)


class Changed(Shop):
    """A system read by what changed in it since the last time."""

    def read(self, ctx, pos, partition=None):
        """The changes past the position, a page a block."""
        for orders, last in paged(self.url + "/shop/changes", pos or 0, "version"):
            yield fc.Block(orders, cursor=orders[-1]["version"] if orders else pos, last=last)


class Warehouse(fc.Destination):
    """The warehouse, which updates its records by key."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write(self, ctx, block):
        """Sends the block's changes in one request."""
        changes = [{"change_id": each.change_id, "idem_key": each.idem_key, "op": each.op, "key": each.key,
                    "record": each.record and dict(each.record)} for each in block.changes]
        said = ask(URLS[self.name] + "/warehouse/" + self.name + "/write", changes=changes)
        words = {"applied": "applied", "repeat": "already_current"}
        return fc.Outcomes({each: fc.Outcome(words[answer], dest_id=each) for each, answer in said.items()})


def by_event(name):
    """Named by the shop's events, signed with a secret of the dataset's own."""
    return fc.Events(secret=fc.Secret(name + "_webhook"), signature="hmac-sha256")


orders = fc.Dataset("orders", source=Shop("orders"), key="id", change=by_event("orders"), partition=fc.ByKeyHash(16))
orders_out = fc.Flow("orders-out", orders, to=[fc.Route(
    Warehouse("orders"), name="to-orders", approval=fc.Approval(rules={"price-moves": "price change > 50%%"}))])

polled = fc.Dataset("polled", source=Changed("polled"), key="id", change=fc.Cursor("version"))
polled_out = fc.Flow("polled-out", polled, to=[fc.Route(Warehouse("polled"), name="to-polled")], schedule="* * * * *")

compared = fc.Dataset("compared", source=Shop("compared"), key="id", change=by_event("compared"),
                      partition=fc.ByKeyHash(%(slices)d))
compared_out = fc.Flow("compared-out", compared, to=[fc.Route(Warehouse("compared"), name="to-compared")],
                       schedule="*/%(compare_every_min)d * * * *")
'''

_DEFINITIONS = """
import sys
import fcon_sdk as fc

fc.write_catalog(sys.argv[1], fc.import_declarations(sys.argv[2]), package=sys.argv[3], version=sys.argv[4])
"""

# A poll or comparison that lost its worker three times is failed by design, and the next one does its work. A lost
# worker writes no attempt, so one with an attempt that failed is an error of its own.
_IS_GIVEN_UP: LiteralString = """
    task.state = 'failed' AND task.kind IN ('plan', 'read', 'seal') AND task.trigger IN ('poll', 'comparison')
    AND NOT EXISTS (
        SELECT FROM fcon.task_attempt AS attempt
        WHERE attempt.tenant_id = task.tenant_id AND attempt.task_id = task.id AND attempt.outcome = 'failed'
    )
"""
# What is still to do or failed, by what it is, but for those.
_WORK_LEFT: LiteralString = f"""
    SELECT kind || ' tasks ' || state AS what, count(*) FROM fcon.task AS task
    WHERE state IN ('queued', 'claimed', 'waiting', 'failed') AND NOT ({_IS_GIVEN_UP})
    GROUP BY kind, state
    UNION ALL SELECT 'events ' || state, count(*) FROM fcon.inbox_event WHERE state <> 'done' GROUP BY state
    UNION ALL SELECT 'deliveries ' || state, count(*) FROM fcon.delivery
    WHERE state IN ('waiting', 'applying', 'reversing', 'failed', 'held') GROUP BY state
"""  # noqa: S608 - this file's own words
_GIVEN_UP: LiteralString = f"SELECT count(DISTINCT run_id) FROM fcon.task AS task WHERE {_IS_GIVEN_UP}"  # noqa: S608 - as above
_TRIES: LiteralString = "SELECT max(attempt) FROM fcon.task_attempt GROUP BY tenant_id, task_id HAVING max(attempt) > 1"


class HubError(Exception):
    """The hub of the run could not be set up; the message says what failed."""


class RefusedError(Exception):
    """A server answered the approver with a refusal (4xx): what was asked was not done."""


@dataclass(frozen=True)
class _Id:
    id: Any


def database_command(name: str, port: int) -> list[str]:
    """The command that starts the run's Postgres, on a port of 127.0.0.1 it keeps when it is started again."""
    words = ["docker", "run", "-d", "--pull=never", "--name", name, "--label", LABEL, "-e", "POSTGRES_PASSWORD=feather"]
    return [*words, "-p", f"127.0.0.1:{port}:5432", IMAGE]


@dataclass
class Hub:
    """A run's hub: its database, its processes by name, and the operator's commands.

    The load tests' hub (`load_hub.py`) is this one with a package, processes and settings of its own: what it
    changes is `package`, `module`, `workers`, `code`, `prepare`, `database`, `process_command` and `remove`.
    """

    package: ClassVar[str] = PACKAGE
    module: ClassVar[str] = MODULE
    workers: ClassVar[Sequence[str]] = ("worker-1", "worker-2")

    folder: Path
    urls: Mapping[str, str]  # each of the shop's systems' address, by its dataset
    compare_every_min: int
    slices: int = 8
    pace: Pace = field(default_factory=Pace)

    def __post_init__(self) -> None:
        self.container = f"fcon-durability-{secrets.token_hex(4)}"
        self.database_port = free_port()
        self.relay = Relay(("127.0.0.1", self.database_port))
        self.server_ports = {"server-1": free_port(), "server-2": free_port()}
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        self.token = ""
        kept = {name: value for name, value in os.environ.items() if not name.startswith("FCON_")}
        self.environment: dict[str, str] = kept | {
            "FCON_DATABASE_URL": f"postgresql://postgres:feather@127.0.0.1:{self.relay.port}/postgres",
            "FCON_SECRET_KEY": secrets.token_urlsafe(32),
            "FCON_ENCRYPTION_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
            "FCON_ENVIRONMENT": "durability",
            "FCON_LOG_FORMAT": "json",
        }

    @property
    def direct_url(self) -> str:
        """The database's own address, past the relay: for what the run itself asks."""
        return f"postgresql://postgres:feather@127.0.0.1:{self.database_port}/postgres"

    # -- setting up ------------------------------------------------------------------------------------

    @contextmanager
    def running(self) -> Generator[Hub]:
        """The hub set up and running while the block does; every process and the container are gone after it."""
        try:
            with self.relay.running():
                self._set_up()
                yield self
        finally:
            for name in list(self.processes):
                self.kill(name)
            with contextlib.suppress(DrillError, OSError, subprocess.SubprocessError):
                self.remove()

    def _set_up(self) -> None:
        run_command(self.database())
        self.wait_database()
        self.fcon("db", "upgrade")
        package = self.folder / self.package
        self._write_package(package)
        definitions = self.folder / "definitions.json"
        script = [sys.executable, "-c", _DEFINITIONS, str(definitions), self.module, self.package, VERSION]
        run_command(script, env=self.environment | {"PYTHONPATH": str(package / "src")}, cwd=self.folder)
        self.fcon("catalog", "record", str(definitions))
        self.prepare()
        for name in (*self.server_ports, *self.workers):
            self.start(name)
        for name in self.server_ports:
            wait_until(lambda name=name: self.is_ready(name), f"{name} is ready", self.pace, START_WITHIN_S)

    def database(self) -> list[str]:
        """The command that starts its Postgres."""
        return database_command(self.container, self.database_port)

    def prepare(self) -> None:
        """What an operator does before the first start: the webhooks' secrets, the approver, and which flows are on."""
        for dataset in (ORDERS, COMPARED):
            words = ("connections", "set-secret", "shop", f"{dataset}_webhook", "--reason", "the durability run")
            self.fcon(*words, stdin=SECRET + "\n")
        password = secrets.token_urlsafe(16) + "\n"
        self.fcon("users", "add", "approver", "--admin", "--approver", "--personal-data", stdin=password)
        told = self.fcon(
            "tokens", "add", "run", "--user", "approver", "--role", "operator", "--approver", "--personal-data"
        )
        self.token = next(line.strip() for line in told.splitlines() if line.startswith("fcon_"))
        for dataset in (ORDERS, POLLED, COMPARED):
            self.set(f"{dataset}-out", "on", "on" if dataset == ORDERS else "off")

    def remove(self) -> None:
        """Removes its container."""
        run_command(["docker", "rm", "-f", "-v", self.container])

    def _write_package(self, folder: Path) -> None:
        code = folder / "src" / self.module
        code.mkdir(parents=True)
        (folder / "pyproject.toml").write_text(
            f'[project]\nname = "{self.package}"\nversion = "{VERSION}"\ndescription = "A run\'s package."\n'
            'requires-python = ">=3.14"\ndependencies = ["fcon-sdk"]\n',
            encoding="utf-8",
        )
        (folder / "fcon.toml").write_text("contract = 1\n", encoding="utf-8")
        (code / "__init__.py").write_text(self.code(), encoding="utf-8")

    def code(self) -> str:
        """The code of the run's package."""
        return CODE % {"urls": dict(self.urls), "slices": self.slices, "compare_every_min": self.compare_every_min}

    def fcon(self, *words: str, stdin: str = "") -> str:
        """An operator's `fcon` command on the hub's machine: what it printed."""
        return run_command(fcon_command(*words), env=self.environment, stdin=stdin, cwd=self.folder)

    def set(self, entry: str, setting: str, value: str) -> None:
        """An operator's value of an entry's setting."""
        self.fcon("settings", "set", f"{self.package}.{entry}", setting, value)

    # -- its processes -----------------------------------------------------------------------------------

    def start(self, name: str) -> None:
        """Starts the server or the worker of that name, its output added to a log of its own."""
        if name in self.server_ports:
            words = ("server", "--host", "127.0.0.1", "--port", str(self.server_ports[name]))
        else:
            words = ("worker", "--package", str(self.folder / self.package))
        with (self.folder / f"{name}.log").open("ab") as log:
            self.processes[name] = subprocess.Popen(  # noqa: S603 - the workspace's own fcon
                self.process_command(words),
                cwd=self.folder,
                env=self.environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )

    def process_command(self, words: Sequence[str]) -> list[str]:
        """The `fcon` command of a server or a worker as this machine runs it."""
        return fcon_command(*words)

    def kill(self, name: str) -> None:
        """Kills the process of that name, and its packages' with it."""
        process = self.processes.pop(name)
        kill_tree(process.pid)
        process.wait()

    def is_ready(self, name: str) -> bool:
        """Whether that server answers that it is ready."""
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.server_ports[name]}/readyz", timeout=2):
                return True
        except OSError:
            return False

    # -- its database --------------------------------------------------------------------------------------

    def wait_database(self) -> None:
        """Waits until the database takes connections."""
        wait_until(lambda: answer(self.direct_url, "SELECT true") is True, "the database is up", self.pace)

    def kill_database(self) -> None:
        """Ends every process of the database at once."""
        run_command(["docker", "kill", self.container])

    def start_database(self) -> None:
        """Starts the database again on the files it left."""
        run_command(["docker", "start", self.container])
        self.wait_database()

    def rows(self, query: LiteralString) -> list[tuple[Any, ...]]:
        """What the database answers the run itself."""
        with psycopg.connect(self.direct_url, autocommit=True, connect_timeout=5) as connection:
            return connection.execute(query).fetchall()

    def work_left(self) -> dict[str, int]:
        """What is still to do or failed, by what it is; empty once all is done."""
        return {str(what): int(count) for what, count in self.rows(_WORK_LEFT)}

    def given_up(self) -> int:
        """How many polls and comparisons were given up after losing their worker three times."""
        return int(self.rows(_GIVEN_UP)[0][0])

    def tries(self) -> list[int]:
        """How often each piece of work that needed more than one try was taken up."""
        return [int(count) for (count,) in self.rows(_TRIES)]

    def start_run(self, dataset: str) -> None:
        """Starts one run of the dataset's flow by hand: its poll, or its comparison."""
        store = Store(OneConnectionEach(self.direct_url, "fcon-durability-run"), SystemClock(), new_id)
        query: LiteralString = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
        with store.transaction(Context(DEFAULT_TENANT, "system:durability", "durability")) as tx:
            flow = required(
                tx.fetch_one(_Id, query, {"name": f"{self.package}.{dataset}-out"}), f"the flow of {dataset}"
            )
            run_id = add_run(tx, NewRun(flow.id, "hand", start_key=secrets.token_hex(8)))
            add_task(tx, NewTask("plan", flow.id, VERSION, run_id=run_id))

    # -- the approver's calls ---------------------------------------------------------------------------------

    def call(self, method: str, path: str, body: Mapping[str, object] | None = None) -> dict[str, Any] | None:
        """What the first server that answers says to the approver; None when no server did, or one failed (5xx).

        Raises `RefusedError` when a server refused it (4xx), such as a decision on a hold that changed since it was shown,
        and no server before it failed: one that failed may have done it, so the next one's refusal is no answer either.
        """
        unsure = False  # a server before this one may have done it, and failed before it answered
        for port in self.server_ports.values():
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1{path}",
                data=None if body is None else json.dumps(body).encode(),
                method=method,
                headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(request, timeout=30) as said:  # noqa: S310 - our own local server
                    return json.loads(said.read())
            except urllib.error.HTTPError as refused:
                refused.close()
                if refused.code < http.HTTPStatus.INTERNAL_SERVER_ERROR and not unsure:
                    raise RefusedError(f"{method} {path}: {refused.code}") from refused
                unsure = True
            except OSError, ValueError, http.client.HTTPException:  # no server there, or killed as it answered
                unsure = True
        return None


type Fault = Callable[[random.Random], None]


class HubFaults:
    """What a run does wrong to its hub, each by a name the report gives, and undone before it ends."""

    def __init__(self, hub: Hub, stopped: threading.Event) -> None:
        self._hub = hub
        self._stopped = stopped  # a run that ends cuts the wait of a fault short, never its repair
        self.all: dict[str, Fault] = {
            "a worker killed": lambda dice: self._killed(dice, dice.choice(["worker-1", "worker-2"])),
            "both workers killed": lambda dice: self._killed(dice, "worker-1", "worker-2"),
            "a server killed": lambda dice: self._killed(dice, dice.choice(["server-1", "server-2"])),
            "both servers killed": lambda dice: self._killed(dice, "server-1", "server-2"),
            "the database killed": self._database_killed,
            "the database slow": self._slow,
            "the database's connections cut": self._cut,
        }

    def _for(self, dice: random.Random, least_s: float, most_s: float) -> None:
        self._stopped.wait(dice.uniform(least_s, most_s))

    def _killed(self, dice: random.Random, *names: str) -> None:
        for name in names:
            self._hub.kill(name)
        self._for(dice, 1, 15)
        for name in names:
            self._hub.start(name)

    def _database_killed(self, dice: random.Random) -> None:
        self._hub.kill_database()
        self._for(dice, 1, 15)
        self._hub.start_database()

    def _slow(self, dice: random.Random) -> None:
        self._hub.relay.slow(dice.uniform(0.02, 0.1))
        self._for(dice, 10, 30)
        self._hub.relay.slow(0)

    def _cut(self, dice: random.Random) -> None:
        for _each in range(dice.randint(1, 3)):
            self._hub.relay.cut()
            self._for(dice, 0.5, 3)
