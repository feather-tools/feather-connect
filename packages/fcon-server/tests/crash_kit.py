"""The crash tests' harness (fault-tests, design), imported by name.

Against the real Postgres, the product's work runs through its own entry points, whole: from an event to
the warehouse's answer. The source and the destination are the shop and the warehouse of
`scripts/outside_systems.py`, which no kill touches and which say what truly took effect.

- `CODE`: the test package, with those of `FLOWS` the test asks for. `orders` is pushed, fetched by key and listed for its comparison; The others are
  polled by the shop's own numbers, a page a block. Each flow sends to
  a route of the warehouse of its own.
- `CrashHub`: a tenant with that package, its flows on as the test says, and what a test does to it.
- `Worker`: runs one claimed task at a time and can be killed around any of its database writes (`Kill`):
  right after it, just before the next, or before the first one that finds a condition of the test's true. From then on it writes nothing and its package's process is gone, as when
  its container ends; what it held waits for its leases to run out (`CrashHub.take_over`).
- `RealWorker`: the same as a process of its own, which the operating system kills or freezes.
- `settled`: what must hold once no work is left: every change took effect once, none after a newer one, the
  newest everywhere, nothing left open.

It edits nothing of `fault_kit.py`, whose harness covers reads and seals alone (design decision 6).
"""

import os
import re
import secrets
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import LiteralString
from uuid import UUID

import psycopg
import pytest
from outside_systems import OutsideSystems, Way, backwards, doubled

from fcon_sdk import import_declarations
from fcon_sdk.catalog import catalog_definitions
from fcon_server import budgets
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.sweeper import add_missing_seal_tasks, reclaim_expired_leases
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.events.inbox import Event, pushed_dataset, store_events
from fcon_server.store.clock import Clock, SystemClock
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import OPERATOR_SETTING
from fcon_server.store.transaction import ConnectionSource, Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.deliveries import run_deliver
from fcon_server.worker.event_seals import run_event_seal
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import Host, HostedCode, start_host
from fcon_server.worker.plans import run_plan
from fcon_server.worker.reads import RunningTask, run_read
from fcon_server.worker.seals import run_seal

SETTINGS = default_settings()
TIME_LIMIT_S = 60.0  # a plan's, a seal's and an event seal's: no test comes near it
STEPS = 200  # the most tasks `run_until_quiet` runs: work that goes on past it never ends (convention 19)
# What a server's step in the test started for the tenants of earlier tests, whose flows are on: a claim reads them all.
_CANCEL_OTHERS: LiteralString = (
    "UPDATE fcon.task SET state = 'cancelled' WHERE tenant_id <> %(tenant_id)s AND state = 'queued'"
)
KINDS = ("plan", "read", "seal", "deliver")

CODE = """
import importlib
import json
import os
import signal
import urllib.request
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import fcon_sdk as fc

HERE = Path(__file__).parent
URL = %(url)r
PAGE = 2  # orders in a page of the shop, so in a block read: a few orders are a few blocks


def ask(path, **asked):
    # One question to a system outside, as JSON; an answer that never comes is a passing error.
    data = json.dumps(asked, default=str).encode()
    request = urllib.request.Request(URL + path, data=data)
    try:
        with urllib.request.urlopen(request, timeout=120) as answer:
            return json.loads(answer.read())
    except (OSError, ValueError) as err:
        raise fc.Retry(reason=f"no answer: {type(err).__name__}")


def paged(kind, after):
    # Every page of the shop's list or changes past `after`.
    while True:
        page = ask("/shop/" + kind, after=after, limit=PAGE)
        yield page["orders"], page["last"]
        if page["last"]:
            return
        after = page["orders"][-1]["id" if kind == "list" else "version"]


class Orders(fc.Source):
    # The shop's orders: pushed as events, fetched by key, and listed whole for the comparison.

    def list_all(self, ctx):
        for orders, last in paged("list", 0):
            yield fc.Block(orders, last=last)

    def fetch(self, ctx, keys):
        found = {str(each["id"]): each for each in ask("/shop/fetch", keys=list(keys))}
        yield fc.Block(list(found.values()), deletes=[fc.Deleted(each) for each in keys if each not in found], last=True)


class Changes(fc.Source):
    # What changed in the shop since the last read, by the shop's own number: a poll. Of the records of one
    # `kind`, when it names one; a call through the counted web client for each page, when it is `counted`; saying
    # that all of the next week is in too, when it `closes`.

    def __init__(self, kind=None, counted=False, closes=False):
        self.kind = kind
        self.counted = counted
        self.closes = closes

    def read(self, ctx, pos, partition=None):
        for orders, last in paged("changes", pos or 0):
            if self.counted:
                ctx.http.request("GET", URL + "/shop/changes?after=0&limit=0")
            wanted = [each for each in orders if self.kind in (None, each.get("kind"))]
            yield fc.Block(wanted, cursor=orders[-1]["version"] if orders else pos, last=last,
                           closed_through=datetime.now(UTC) + timedelta(days=7) if self.closes and last else None)


class Warehouse(fc.Destination):
    # A route of the warehouse, which recognises a repeat in the way `repeat_safe` says.

    def __init__(self, name, repeat_safe="update_by_key"):
        super().__init__(name)
        self.repeat_safe = repeat_safe

    def _ask(self, kind, block):
        changes = [{"change_id": each.change_id, "idem_key": each.idem_key, "op": each.op, "key": each.key,
                    "record": each.record and dict(each.record)} for each in block.changes]
        said = ask(f"/warehouse/{self.name}/{kind}", changes=changes)
        words = {"applied": "applied", "repeat": "already_current", "refused": "refused"}
        return fc.Outcomes({each: fc.Outcome(words[answer], dest_id=each) for each, answer in said.items()})

    def write(self, ctx, block):
        return self._ask("write", block)

    def reverse(self, ctx, block):
        return self._ask("reverse", block)

    def find(self, ctx, change):
        found = ask(f"/warehouse/{self.name}/find", id=change.change_id)
        return fc.Outcome("applied", dest_id=change.change_id) if found else None

    def current(self, ctx, changes):
        return ask(f"/warehouse/{self.name}/current", ids=[each.change_id for each in changes])


class OneByOne(Warehouse):
    # A route written a call for each change: one block is many requests.

    def write(self, ctx, block):
        outcomes = fc.Outcomes()
        for change in block.changes:
            outcomes.update(self._ask("write", replace(block, changes=(change,))))
        return outcomes


orders = fc.Dataset("orders", source=Orders(), key="id", change=fc.Events(), partition=fc.ByKeyHash(1))
polled = fc.Dataset("polled", source=Changes(), key="id", change=fc.Cursor("version"))
regions = fc.Dataset("regions", source=Changes(), key="id", change=fc.Cursor("version"), partition=fc.ByValue("region"))
counted = fc.Dataset("counted", source=Changes(counted=True), key="id", change=fc.Cursor("version"), budget="shop-api")
closing = fc.Dataset("closing", source=Changes(closes=True), key="id", change=fc.Cursor("version"))
parents = fc.Dataset("parents", source=Changes("parent"), key="id", change=fc.Cursor("version"))
children = fc.Dataset("children", source=Changes("child"), key="id", change=fc.Cursor("version"))


@orders.transform
def usable(change, ctx):
    # An order marked "kills" ends the process that transforms it, as a crash of the package.
    if change.record.get("kills") and (HERE / "kills").exists():
        os.kill(os.getpid(), signal.SIGKILL)
    return change
"""
FLOWS = {  # each flow by name, with the setting-up it needs, added to the code of a test that asks for it
    "orders-copy": 'fc.Flow("orders-copy", orders, to=[Warehouse("warehouse")], schedule="0 2 * * *")',
    "orders-each": 'fc.Flow("orders-each", orders, to=[OneByOne("each")])',
    "orders-judged": 'fc.Flow("orders-judged", orders, to=[fc.Route(Warehouse("judged"), approval=fc.Approval('
    'rules={"price-moves": "price change > 50%"}))])',
    "orders-keyed": 'fc.Flow("orders-keyed", orders, to=[Warehouse("keyed", "idempotency_key")])',
    "orders-ours": 'fc.Flow("orders-ours", orders, to=[Warehouse("ours", "external_id")])',
    "orders-searched": 'fc.Flow("orders-searched", orders, to=[Warehouse("searched", "search_first")])',
    "orders-logged": 'fc.Flow("orders-logged", orders, to=[fc.Route(importlib.import_module("fcon_connector_duckdb")'
    '.package.operation("append", connection="log-file", table="order_log", key="id"), name="logged",'
    ' write_mode="append", dedupe_key="id")])',
    "polled-copy": 'fc.Flow("polled-copy", polled, to=[Warehouse("polled-out")], schedule="*/5 * * * *")',
    "regions-copy": 'fc.Flow("regions-copy", regions, to=[Warehouse("regions-out")])',
    "counted-copy": 'fc.Flow("counted-copy", counted, to=[Warehouse("counted-out")])',
    "closing-copy": 'fc.Flow("closing-copy", closing, to=[Warehouse("closing-out")])',
    "report": 'fc.Flow("report", polled, to=[Warehouse("report-out")], when_ready=fc.Ready([closing], period="hour"))',
    "parents-copy": 'fc.Flow("parents-copy", parents, to=[Warehouse("parents-out")])',
    "children-copy": 'fc.Flow("children-copy", children, to=[fc.Route(Warehouse("children-out"),'
    ' parent=fc.ParentRoute(parents, "parents-out", "parent_id"))])',
}
WAYS: dict[str, Way] = {
    "keyed": "idempotency_key",
    "ours": "our_id",
    "searched": "search",
}  # each route's way at the warehouse


class WorkerKilled(BaseException):  # a kill, not an error: nothing in the product catches it
    """A process killed: raised in its thread, it writes nothing more."""


class KnownFaultError(AssertionError):
    """What a test shows that the product does wrong today."""


def known_fault(issue: str, what: str) -> pytest.MarkDecorator:
    """Marks a test that shows a fault the product has: it must fail until the issue is fixed, and pass from then on.

    Strictly: once it passes the run turns red until the mark is removed. Only the fault itself counts (`must`);
    anything else that goes wrong fails the test as ever. The issue is named by its number (#202), with the letter of the
    fault in design.md when it has no issue of its own yet.
    """
    assert re.fullmatch(r"#\d+( [A-F])?", issue), f"a known fault names its issue, not {issue!r}"
    return pytest.mark.xfail(strict=True, raises=KnownFaultError, reason=f"{issue}: {what}")


def must(condition: object, what: str) -> None:
    """Checks what a known fault breaks today, saying what is wrong when it does not hold."""
    if not condition:
        raise KnownFaultError(what)


@dataclass(frozen=True)
class Kill:
    """A kill around a database write: right after the `write`-th transaction, or just before the one after it opens."""

    write: int
    is_before_next: bool = False


@dataclass(frozen=True)
class LostAnswer:
    """The connection breaks as the `write`-th transaction commits: it is written, and the process, which lives on, is told it failed."""

    write: int


@dataclass(frozen=True)
class NoConnection:
    """The database can't be reached for the `write`-th transaction, once: nothing of it is written, and the process lives on."""

    write: int


type Fault = (
    Kill | LostAnswer | NoConnection | Callable[[], bool]
)  # or killed before the first write that finds it true


class Killable:
    """The connections of one process, which end at its kill: from then on it writes nothing, on any thread.

    Only the transactions of the thread that made it count: a lease renewed on a thread of its own comes
    when it comes, and would make the same kill fall somewhere else each time.
    """

    def __init__(self, source: ConnectionSource, kill: Fault | None = None) -> None:
        self._source = source
        self._thread = threading.current_thread()
        self.kill = kill
        self.writes: int = 0  # transactions ended so far
        self.is_dead = False
        self.has_broken = False  # a `LostAnswer` or a `NoConnection` came
        self.after_each: Callable[[int], None] | None = None  # told the number of each transaction as it ends
        self.requests: Callable[[], int] = lambda: 0  # how many requests the systems outside got so far
        self._requests_then = 0
        self.called_out: list[int] = []  # the writes after which a system outside was asked before the next one

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[tuple[object, ...]]]:
        """A connection of the source; none once dead."""
        is_counted = threading.current_thread() is self._thread
        if is_counted:
            if self.requests() != self._requests_then:
                self.called_out.append(self.writes)
            self.is_dead = self.is_dead or self._dies_before_the_next()
            if self.kill == NoConnection(self.writes + 1):
                self.kill, self.has_broken = None, True
                raise psycopg.OperationalError("the database can't be reached")
        self._end_if_dead(is_counted=is_counted)
        with self._source.connection() as connection:
            yield connection
        if not is_counted:
            return
        self.writes += 1
        self._requests_then = self.requests()
        if self.after_each is not None:
            self.after_each(self.writes)
        if self.kill == LostAnswer(self.writes):
            self.has_broken = True
            raise psycopg.OperationalError("the connection broke as the transaction was committed")
        if self.kill == Kill(self.writes):
            self.is_dead = True
        self._end_if_dead(is_counted=True)

    def count_the_writes_of(self, thread: threading.Thread) -> None:
        """Counts the transactions of this thread from now on, in place of the one that made it."""
        self._thread = thread

    def _dies_before_the_next(self) -> bool:
        if isinstance(self.kill, Kill):
            return self.kill.is_before_next and self.writes == self.kill.write
        return callable(self.kill) and self.kill()

    def _end_if_dead(self, *, is_counted: bool) -> None:
        if not self.is_dead:
            return
        if is_counted:
            raise WorkerKilled
        raise psycopg.OperationalError("the process of this thread was killed")  # its own thread just ends


@dataclass(frozen=True)
class _Id:
    id: UUID


@dataclass(frozen=True)
class _Count:
    count: int


@dataclass(frozen=True)
class _State:
    state: str


# What a dead process held runs out: its tasks, the reads it had open, the deliveries it was sending.
_EXPIRE_TASKS: tuple[LiteralString, ...] = (
    "UPDATE fcon.task SET lease_ends_at = now() - interval '1 second'"  # noqa: ISC004
    " WHERE tenant_id = %(tenant_id)s AND state = 'claimed'",
    "UPDATE fcon.version SET lease_expires_at = now() - interval '1 second'"  # noqa: ISC004
    " WHERE tenant_id = %(tenant_id)s AND state = 'open' AND lease_expires_at IS NOT NULL",
)
_EXPIRE_DELIVERIES: LiteralString = (
    "UPDATE fcon.delivery_attempt SET lease_ends_at = now() - interval '1 second'"
    " WHERE tenant_id = %(tenant_id)s AND state = 'running'"
)
_READY: tuple[LiteralString, ...] = (
    "UPDATE fcon.task SET not_before = now() - interval '1 second' WHERE tenant_id = %(tenant_id)s AND state = 'queued'",
    "UPDATE fcon.inbox_event SET not_before = NULL, claim_expires_at = now() - interval '1 second'"  # noqa: ISC004
    " WHERE tenant_id = %(tenant_id)s AND state = 'waiting'",
)
# What is not done yet, by what it is.
_LEFT: dict[str, LiteralString] = {
    "tasks": "SELECT count(*) AS count FROM fcon.task WHERE tenant_id = %(tenant_id)s"
    " AND state IN ('queued', 'claimed', 'waiting')",
    "failed tasks": "SELECT count(*) AS count FROM fcon.task WHERE tenant_id = %(tenant_id)s AND state = 'failed'",
    "reads open": "SELECT count(*) AS count FROM fcon.version WHERE tenant_id = %(tenant_id)s AND state = 'open'",
    "events": "SELECT count(*) AS count FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s AND state = 'waiting'",
    "runs": "SELECT count(*) AS count FROM fcon.run WHERE tenant_id = %(tenant_id)s"
    " AND state IN ('queued', 'running') AND started_by <> 'day'",
    "deliveries": "SELECT count(*) AS count FROM fcon.delivery WHERE tenant_id = %(tenant_id)s"
    " AND state IN ('waiting', 'applying', 'reversing', 'failed')",
}


class Worker:
    """One worker's process: its own connections, its own clock, its own package host, and its kill."""

    def __init__(self, hub: CrashHub, kill: Fault | None = None, clock: Clock | None = None) -> None:
        self.hub = hub
        self.connections = hub.killable(kill)
        self.store = Store(self.connections, clock or SystemClock(), new_id)
        self._host: Host | None = None

    @property
    def is_dead(self) -> bool:
        """Whether its kill came."""
        return self.connections.is_dead

    def in_background(self, claimed: ClaimedTask) -> threading.Thread:
        """Runs the claimed task on a thread of its own, whose transactions now count as the process's."""
        thread = threading.Thread(target=self.run, args=(claimed,), name="crash-worker", daemon=True)
        self.connections.count_the_writes_of(thread)
        thread.start()
        return thread

    def _hosting(self) -> Host:
        """Its package host, started again once spent."""
        if self._host is not None and self._host.is_spent:
            self.close()
        if self._host is None:
            self._host = start_host(self.hub.code)
        return self._host

    def close(self) -> None:
        """Ends its package host."""
        if self._host is not None:
            self._host.stop("worker_stopping")  # it may wait for an answer that never comes
            self._host.close()
            self._host = None

    def run(self, claimed: ClaimedTask) -> None:
        """Runs the claimed task as the supervisor does; a kill ends it there, its package's process with it."""
        task, context, store, code = RunningTask(claimed, SETTINGS), self.hub.tenant, self.store, self.hub.code
        try:
            if claimed.is_hosted:
                run_event_seal(store, context, task, self._hosting(), code, TIME_LIMIT_S)
            elif claimed.kind == "read":
                run_read(store, context, task, self._hosting(), code)
            elif claimed.kind == "deliver":
                run_deliver(store, context, task, self._hosting(), code)
            elif claimed.kind == "seal":
                run_seal(store, context, task, TIME_LIMIT_S)
            else:
                run_plan(store, context, task, TIME_LIMIT_S)
        except StoreError:
            pass  # given up, as the supervisor gives it up: the sweeper returns it
        except WorkerKilled:
            if self._host is not None:
                self._host.stop("lease_lost")


class RealWorker:
    """A worker as a process of its own (`crash_worker.py`), its packages' processes with it, killed or frozen by the operating system."""

    def __init__(self, hub: CrashHub, database_url: str, lease_s: float) -> None:
        where = [hub.tenant.tenant_id, hub.package, str(hub.code.source), hub.code.module, str(lease_s)]
        self._process = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("crash_worker.py")), database_url, *where],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self._left: list[int] = []  # its packages' processes still running after it was killed alone

    def _packages(self) -> list[int]:
        """The processes it started: each in a session of its own, so none dies with it."""
        children = Path(f"/proc/{self._process.pid}/task").glob("*/children")
        return [int(pid) for each in children for pid in each.read_text().split()]

    def kill(self) -> None:
        """Kills it and its packages' processes at once, as its container's end does."""
        self._signal(signal.SIGKILL)
        self._process.wait()

    def kill_alone(self) -> None:
        """Kills it and leaves its packages' processes running, as the operating system does when it runs out of memory."""
        self._left = self._packages()
        self._process.kill()
        self._process.wait()

    def freeze(self) -> None:
        """Stops it and its packages' processes where they are, as a machine that is paused."""
        self._signal(signal.SIGSTOP)

    def wake(self) -> None:
        """Lets it go on where it was."""
        self._signal(signal.SIGCONT)

    def _signal(self, number: signal.Signals) -> None:
        for pid in (*self._packages(), self._process.pid):
            os.kill(pid, number)

    def close(self) -> None:
        """Ends it, and whatever it left running."""
        if self._process.poll() is None:
            self.kill()
        for pid in self._left:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


@dataclass
class CrashHub:
    """The test's tenant, its package and the systems outside, and what a test does to them."""

    store: Store
    source: ConnectionSource
    tenant: Context
    database_url: str
    code: HostedCode
    outside: OutsideSystems
    workers: list[Worker | RealWorker] = field(default_factory=list["Worker | RealWorker"])

    @property
    def package(self) -> str:
        """The package's name."""
        return self.code.hosted.package

    # -- its settings -----------------------------------------------------------------------------------

    def entry(self, name: str) -> UUID:
        """The id of the package's catalog entry `name`."""
        query: LiteralString = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(_Id, query, {"name": f"{self.package}.{name}"})
        assert found is not None, name
        return found.id

    def set(self, entry: str, **settings: str) -> None:
        """Gives the entry the operator's values, each setting's `-` written `_`."""
        entry_id = self.entry(entry)
        with self.store.transaction(self.tenant) as tx:
            for name, value in settings.items():
                values = {"entry_id": entry_id, "setting": name.replace("_", "-"), "value": value}
                tx.insert(OPERATOR_SETTING, values)

    def execute(self, *statements: LiteralString) -> None:
        """Runs statements on the tenant's rows, as time passing would: for times no move of the product can set."""
        with psycopg.connect(self.database_url) as connection:
            for statement in statements:
                connection.execute(statement, {"tenant_id": self.tenant.tenant_id})

    # -- what arrives ------------------------------------------------------------------------------------

    def push(self, *keys: int, event_id: str | None = None, store: Store | None = None) -> None:
        """Stores an event naming each order, as a webhook stores it, by `store` when it is another process."""
        events = [Event(event_id or f"evt-{secrets.token_hex(6)}", key=str(key)) for key in keys]
        with (store or self.store).transaction(self.tenant) as tx:
            store_events(tx, pushed_dataset(tx, f"{self.package}.orders"), events)

    def start(self, flow: str) -> None:
        """Starts a scheduled run of the flow: its poll, or a pushed flow's comparison."""
        flow_id = self.entry(flow)
        is_pushed = flow.startswith("orders")
        with self.store.transaction(self.tenant) as tx:
            run_id = add_run(tx, NewRun(flow_id, "schedule", scheduled_at=datetime.now(UTC)))
            assert run_id is not None
            trigger = "comparison" if is_pushed else "poll"
            add_task(tx, NewTask("plan", flow_id, "1.0", run_id=run_id, trigger=trigger))

    # -- its work ----------------------------------------------------------------------------------------

    def worker(self, kill: Fault | None = None, clock: Clock | None = None) -> Worker:
        """A new worker, killed at `kill` when given one: around a write, or before the first one that finds it true."""
        made = Worker(self, kill, clock)
        self.workers.append(made)
        return made

    def real_worker(self, *, lease_s: float = 30.0, database_url: str | None = None) -> RealWorker:
        """A worker process of its own, started: its tasks' leases last `lease_s`; it reaches the database at another address when given one."""
        made = RealWorker(self, database_url or self.database_url, lease_s)
        self.workers.append(made)
        return made

    def killable(self, kill: Fault | None = None) -> Killable:
        """The connections of one process, killed at `kill` when given one."""
        made = Killable(self.source, kill)
        made.requests = lambda: len(self.outside.requests())
        return made

    def ready_now(self) -> None:
        """Every wait of the tenant is over: a test never waits one out."""
        self.execute(*_READY)

    def claimed(self, kinds: Sequence[str] = KINDS) -> ClaimedTask | None:
        """The tenant's next task of these kinds, claimed.

        When nothing else is left the waits run out, a delivery's lease with them (a minute passes and nobody
        renews it), and the sweeper looks.
        """
        for is_waited in (False, True):
            if is_waited:
                self.expire_deliveries()
                self.ready_now()
                self.sweep()  # and what it adds starts a moment later
                self.ready_now()
            self.execute(_CANCEL_OTHERS)
            with self.store.transaction(self.tenant) as tx:
                hosted = [(self.package, "1.0")]
                found = claim(tx, SETTINGS, hosted, kinds, self.tenant.tenant_id)
            if found is not None:
                assert found.tenant_id == self.tenant.tenant_id, "another test left a task queued"
                return found
        return None

    def run_next(self, worker: Worker, kind: str) -> ClaimedTask:
        """Claims the next task of the kind and runs it with the worker."""
        found = self.claimed([kind])
        assert found is not None, f"no {kind} task to run"
        worker.run(found)
        return found

    def run_until_quiet(self, worker: Worker) -> None:
        """Runs the tenant's work with the worker until none can be claimed, or the worker's kill comes."""
        for _ in range(STEPS):
            found = self.claimed()
            if found is None:
                return
            worker.run(found)
            if worker.is_dead:
                return
        raise AssertionError(f"work still left after {STEPS} tasks: it never ends")

    def next_day(self, budget: str) -> None:
        """Today's calls of the budget become yesterday's, and what waits for it is woken, as the leader does at midnight."""
        self.execute(
            "UPDATE fcon.budget_window SET window_start = window_start - interval '1 day' WHERE tenant_id = %(tenant_id)s",
            "UPDATE fcon.task SET budget_waited_until = budget_waited_until - interval '1 day'"
            " WHERE tenant_id = %(tenant_id)s AND budget_waited_until IS NOT NULL",
        )
        with self.store.transaction(self.tenant) as tx:
            budgets.wake(tx, budget)

    def expire_tasks(self) -> None:
        """What dead workers held of the engine's runs out, but no delivery's own lease; the sweeper hands it on."""
        self.execute(*_EXPIRE_TASKS)
        self.sweep()

    def expire_deliveries(self) -> None:
        """The leases of the deliveries dead workers were sending run out."""
        self.execute(_EXPIRE_DELIVERIES)

    def sweep(self) -> None:
        """What the scheduler's leader does every 30 seconds for work a dead worker held."""
        sweeper = Context(tenant_id=self.tenant.tenant_id, actor="system:sweeper", request_id="crash-sweep")
        reclaim_expired_leases(self.store, sweeper)
        add_missing_seal_tasks(self.store, sweeper)

    def take_over(self) -> None:
        """All that dead workers held runs out, and the sweeper hands it on."""
        self.expire_deliveries()
        self.expire_tasks()

    def finish(self) -> None:
        """What dead workers held is handed on, and a new worker does all the work that is left."""
        self.take_over()
        self.run_until_quiet(self.worker())

    # -- what became of it --------------------------------------------------------------------------------

    def ids(self, query: LiteralString) -> list[UUID]:
        """The ids the query finds of the test's tenant."""
        with self.store.transaction(self.tenant) as tx:
            return [row.id for row in tx.fetch_all(_Id, query)]

    def written(self) -> list[tuple[object, ...]]:
        """What the hub has written of the tenant's work: each task, its ended tries, each delivery and each sealed version."""
        query: LiteralString = """
            SELECT 'task', id::text, state, row_version FROM fcon.task WHERE tenant_id = %(tenant_id)s
            UNION ALL SELECT 'try', id::text, outcome, 1 FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s
            UNION ALL SELECT 'delivery', id::text, state, row_version FROM fcon.delivery WHERE tenant_id = %(tenant_id)s
            UNION ALL SELECT 'version', id::text, state, 1 FROM fcon.version
                WHERE tenant_id = %(tenant_id)s AND state = 'sealed'
            ORDER BY 1, 2
        """
        with psycopg.connect(self.database_url) as connection:
            return connection.execute(query, {"tenant_id": self.tenant.tenant_id}).fetchall()

    def holds_waiting(self) -> list[UUID]:
        """The tenant's holds nobody has decided, oldest first."""
        return self.ids(
            "SELECT id FROM fcon.hold WHERE tenant_id = %(tenant_id)s AND state = 'waiting' ORDER BY created_at, id"
        )

    def errors(self) -> list[str]:
        """What the tries of the tenant's tasks said went wrong, oldest first."""
        query: LiteralString = (
            "SELECT error_message AS state FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s"
            " AND error_message IS NOT NULL ORDER BY created_at, id"
        )
        with self.store.transaction(self.tenant) as tx:
            return [row.state for row in tx.fetch_all(_State, query)]

    def left(self) -> dict[str, int]:
        """What is not done, by what it is; empty once all is."""
        with self.store.transaction(self.tenant) as tx:
            counts = {name: tx.fetch_one(_Count, query, {}) for name, query in _LEFT.items()}
        return {name: found.count for name, found in counts.items() if found is not None and found.count}

    def states(self, table: str) -> list[str]:
        """The states of the tenant's tasks, deliveries, runs or events, oldest first."""
        queries: dict[str, LiteralString] = {
            "task": "SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s ORDER BY created_at, id",
            "delivery": "SELECT state FROM fcon.delivery WHERE tenant_id = %(tenant_id)s ORDER BY created_at, id",
            "run": "SELECT state FROM fcon.run WHERE tenant_id = %(tenant_id)s ORDER BY created_at, id",
            "event": "SELECT state FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s ORDER BY created_at, id",
        }
        with self.store.transaction(self.tenant) as tx:
            return [row.state for row in tx.fetch_all(_State, queries[table])]

    def settled(self, *routes: str, orders: Mapping[str, object] | None = None, forced: int = 0) -> None:
        """Checks what every crash test must end with, for these routes of the warehouse.

        Each change took effect at most once and none after a newer one; the warehouse holds what the shop does now
        (or `orders`); and nothing is left to do. `forced` is how many times a person asked for a change to be sent
        anew: each of those takes effect once more, and only once.
        """
        effects = self.outside.effects()
        assert len(doubled(effects)) == forced, f"took effect twice, but for {forced} asked for: {doubled(effects)}"
        assert not backwards(effects), f"an older change landed on a newer one: {backwards(effects)}"
        assert not (left := self.left()), f"not done: {left}, {self.errors()}"
        expected = self.outside.orders() if orders is None else orders
        for route in routes:
            held = self.outside.records(route)
            assert held == expected, f"{route} holds {held}, not {expected}"


@dataclass
class Killed:
    """What killing a piece of work around each of its writes came to: how many writes it has, and how many come after a request outside."""

    writes: int
    called_out: int


def kill_around_each_write(
    hub: CrashHub,
    begin: Callable[[], None],
    check: Callable[[], None],
    work: Callable[[Worker], None] | None = None,
    *,
    lives_on: bool = False,
) -> Killed:
    """Does a piece of work once whole to count its writes, then once more for each kill around one of them.

    `begin` makes the work; a worker does it (`work`, or all there is), dying at the kill; another finishes it, and
    `check` sees what became of it. A kill comes right after each write, and just before the next one where a system
    outside was asked in between, which is the moment no database can settle. With `lives_on`, the worker is not killed:
    its connection breaks once instead, at each write, before it is made and just after (`NoConnection`, `LostAnswer`).
    """
    does = work or hub.run_until_quiet
    begin()
    whole = hub.worker()
    does(whole)
    whole.close()
    check()
    writes, called_out = whole.connections.writes, whole.connections.called_out
    every = range(1, writes + 1)
    kills: list[Fault] = [*map(Kill, every), *(Kill(each, is_before_next=True) for each in called_out)]
    if lives_on:
        kills = [*map(LostAnswer, every), *map(NoConnection, every)]
    next_one = hub.worker()
    for kill in kills:
        begin()
        dying = hub.worker(kill)
        try:
            does(dying)
            assert dying.is_dead is not lives_on, "the work ended before the kill"
            assert not lives_on or dying.connections.has_broken, "the work ended before its connection broke"
            hub.take_over()
            does(next_one)
            check()
        except AssertionError as err:
            raise AssertionError(f"killed at {kill} of {writes}: {err}") from err
        finally:
            dying.close()
    return Killed(writes, len(called_out))


@contextmanager
def open_crash_hub(  # the store's parts, the tenant, where the code goes, and the flows switched on
    store: Store,
    source: ConnectionSource,
    tenant: Context,
    database_url: str,
    folder: Path,
    flows: Sequence[str] = ("orders-copy",),
) -> Generator[CrashHub]:
    """A hub with the package recorded under `folder` and these flows on, its shop and warehouse serving; its hosts end after."""
    with OutsideSystems().running() as outside:
        for route, way in WAYS.items():
            outside.recognises(route, way)
        code = CODE % {"url": outside.url} + "".join(f"\n{each.replace('-', '_')} = {FLOWS[each]}\n" for each in flows)
        hub = CrashHub(store, source, tenant, database_url, _record(store, tenant, folder, code), outside)
        for flow in flows:
            hub.set(flow, on="on")
        try:
            yield hub
        finally:
            outside.drop()
            for worker in hub.workers:
                worker.close()
            # Its flows are off again, or a later test's scheduling server would start their runs.
            hub.execute("DELETE FROM fcon.operator_setting WHERE tenant_id = %(tenant_id)s")


def _record(store: Store, tenant: Context, folder: Path, code: str) -> HostedCode:
    """Writes the package of this code under `folder`, records it in the tenant's catalog, and gives where it is."""
    package = f"shop-{secrets.token_hex(4)}"
    module = package.replace("-", "_")
    (folder / module).mkdir(parents=True)
    (folder / module / "__init__.py").write_text('"""A test package."""\n', encoding="utf-8")
    (folder / module / "datasets.py").write_text(code, encoding="utf-8")
    sys.path.insert(0, str(folder))
    try:
        definitions = catalog_definitions(import_declarations(module), package=package, version="1.0")
    finally:
        sys.path.remove(str(folder))
        for name in [each for each in sys.modules if each.startswith(module)]:
            del sys.modules[name]
    record(store, Caller(tenant, Role.OPERATOR), read_definitions(definitions))
    return HostedCode(Hosted(package, "1.0"), folder, module)


def freeze_around_each_write(hub: CrashHub, begin: Callable[[], None], check: Callable[[], None]) -> int:
    """Does a piece of work once for each of its writes, the worker frozen after it while another does the work, then woken.

    `check` sees what became of it once the first has woken and ended. Gives how many writes it froze after.
    """
    write = 0
    while True:
        write += 1
        begin()
        frozen, wakes = threading.Event(), threading.Event()

        def freeze(
            ended: int, at: int = write, frozen: threading.Event = frozen, wakes: threading.Event = wakes
        ) -> None:
            if ended == at:
                frozen.set()
                wakes.wait(60)

        sleeper, other = hub.worker(), hub.worker()
        sleeper.connections.after_each = freeze
        running = threading.Thread(target=hub.run_until_quiet, args=(sleeper,), daemon=True)
        sleeper.connections.count_the_writes_of(running)
        running.start()
        while running.is_alive() and not frozen.wait(0.05):
            pass
        if not frozen.is_set():
            check()
            return write - 1
        hub.take_over()
        hub.run_until_quiet(other)
        written = hub.written()
        wakes.set()
        running.join(60)
        try:
            assert not running.is_alive(), "the woken worker never ended"
            assert hub.written() == written, "the woken worker wrote what another had done"
            check()
        except AssertionError as err:
            raise AssertionError(f"frozen after write {write}: {err}") from err
        finally:
            sleeper.close()
            other.close()


type Opens = Callable[..., AbstractContextManager[CrashHub]]  # the fixture `opens`: a hub with the flows it is given


def blocked_by(database_url: str, holding: psycopg.Connection[tuple[object, ...]]) -> bool:
    """Whether another session waits for a lock that this connection holds."""
    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT 1 FROM pg_stat_activity WHERE %(pid)s = ANY(pg_blocking_pids(pid))",
            {"pid": holding.info.backend_pid},
        ).fetchone()
    return found is not None


def operator(hub: CrashHub) -> Caller:
    """An operator of the test's tenant, who may decide holds."""
    return Caller(replace(hub.tenant, reason="the crash test"), Role.OPERATOR, may_decide_holds=True)
