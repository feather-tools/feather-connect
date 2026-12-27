"""The fault tests' harness (newest-version-wins, design § "The fault tests that prove it"), imported by name.

Against the real Postgres, the product runs through its own entry points: a worker's read, seal and
event seal (`run_read`, `run_seal`, `run_event_seal`, `run_plan`), the sweeper's backstops, and
events stored as a webhook stores them. What the harness adds is control of everything around them:

- `Shop`: the source system, as files beside the package's code, which the package's sources read in
  a real host. Each question (a list, a fetch of some keys, a page of a poll) is numbered and noted
  with its keys; a kind of question the test holds waits, the shop's answer already read, until the
  test lets that one go. So a comparison, an event seal and a check are made to overlap in the order
  the test chooses.
- `Worker`: one worker, with a store of its own, so its clock can be skewed (`SkewedClock`,
  `BackwardsClock`) and it can be killed after any of its transactions (`kill_after`): from then on
  it writes nothing, as a killed process, and its claims wait for their lease to run out.
- `Hub`: the test's tenant with the package recorded and its flows on, and what a test does to it:
  push events, start a comparison or a poll, run the next task or all work until nothing is left
  (waits run out only when nothing else can run), take over what a killed worker held, record
  another version, set the budget and move to its next window, and read what the hub keeps
  (`kept`, `history`, `questions`, `set_aside`, `errors`).
- `Background`: a step run on a thread of its own, joined with a time limit.
- `seeds`: the seeds of the random orderings, printed by the test that uses them.

The package's code (`CODE`) holds the datasets the tests share. `orders` is pushed, its source lists
every order and fetches by key, and its flow has a schedule: its comparison runs beside its events.
`stock` is the same behind a web API whose calls count against the budget "shop-api", read through
the connector package "fcon-connector-shop", whose connection `shop-login` signs in with OAuth2 at the
hub's own token address (`Login`): each token issued is new, and the test can make the one in force
expire (`Hub.expire_token`), after which the web API turns it down. `pages` is
polled, a page a question, for a poll sealed in parts. `notes` is read by no flow: a command's. A record the shop holds may be a
word instead of the record, for what the shop says when asked for it (`Shop.has`).
"""

import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg
from connections_kit import KEY_TEXT
from token_address_kit import StubAnswer, TokenHandler, TokenServer

from fcon_sdk import import_declarations
from fcon_sdk.catalog import catalog_definitions
from fcon_server import budgets
from fcon_server.api.environment import Environment
from fcon_server.budgets import NewLimits, set_limits
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.data.missing import answers_since, missing_keys
from fcon_server.data.partitions import parse_scheme
from fcon_server.data.snapshot import last_commit, records_as_of
from fcon_server.data.versions import Dataset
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
from fcon_server.store.transaction import ConnectionSource, Store, Transaction
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.event_seals import run_event_seal
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import Host, HostedCode, start_host
from fcon_server.worker.plans import run_plan
from fcon_server.worker.reads import RunningTask, run_read
from fcon_server.worker.seals import run_seal

SETTINGS = default_settings()
KEY = EncryptionKey(KEY_TEXT)  # the workers' key, which seals and opens the connection's secrets
TIME_LIMIT_S = 60.0  # a plan's, a seal's and an event seal's: none of the tests comes near it
WAIT_S = 20.0  # the longest the test waits for a question to be asked, or a step to end
STEPS = 60  # the most tasks `Hub.run_until_quiet` runs: work that goes on past it never ends (convention 19)
KINDS = ("plan", "read", "seal")  # the work a fault test runs; deliveries are the gate's tests' (`gate_kit`)

CODE = """
import json
import os
import pathlib
import time

import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, OAuth2, Stream
from fcon_sdk.testing import MemoryDestination, MemorySource

HERE = pathlib.Path(__file__).parent  # where the shop's files are: beside version 1.0's code, which others name
HERE = pathlib.Path((HERE / "shop.path").read_text()) if (HERE / "shop.path").exists() else HERE
HELD_FOR_S = 30  # the longest a held question waits for the test to let it go


def _number(kind):
    # The next number of a question of this kind, taken once across hosts.
    number = 1
    while True:
        try:
            os.close(os.open(HERE / f"{kind}-{number}.number", os.O_CREAT | os.O_EXCL))
            return number
        except FileExistsError:
            number += 1


def _read():
    return json.loads((HERE / "shop.json").read_text())


def ask(kind, keys=None):
    # One question to the shop: numbered, its keys noted, then held while the test holds its kind.
    # It gives what the shop held when asked, or when let go if the test said so.
    number = _number(kind)
    (HERE / f"{kind}-{number}.keys").write_text(json.dumps(keys))
    has = _read()
    (HERE / f"{kind}-{number}.asked").touch()
    held = HERE / f"{kind}.held"
    if held.exists():
        deadline = time.monotonic() + HELD_FOR_S
        while not (HERE / f"{kind}-{number}.go").exists() and not (HERE / "all.go").exists():
            if time.monotonic() > deadline:
                raise TimeoutError(f"{kind} {number} was never let go")
            time.sleep(0.01)
        if held.read_text() == "when-let-go":
            has = _read()
    return number, has


WORDS = {  # what the shop's system says for a record shop.json holds as one of these words
    "busy": fc.Retry(reason="the shop's system is busy"),
    "refused": fc.Fail("the shop refuses to say"),
}


def _answer(key, held, number):
    if held == "changing":  # a record that is different at every question
        return {"id": int(key), "status": f"turn-{number}"}
    if held == "slow":
        time.sleep(5)
    if isinstance(held, str):
        raise WORDS[held]
    return {name: value for name, value in held.items() if name != "unlisted"}


class Shop(fc.Source):
    # The shop's orders: pushed as events, listed whole for the comparison, fetched by key.

    def list_all(self, ctx):
        number, has = ask("list")
        listed = [_answer(key, held, number) for key, held in sorted(has.items())
                  if held == "changing" or (isinstance(held, dict) and not held.get("unlisted"))]
        yield fc.Block(listed, last=True)

    def fetch(self, ctx, keys):
        number, has = ask("fetch", list(keys))
        found = {key: _answer(key, has[key], number) for key in keys if key in has and has[key] != "silent"}
        gone = [fc.Deleted(key) for key in keys if key not in has]
        yield fc.Block(list(found.values()), deletes=gone, last=True)


class Counted(Shop):
    # The same shop behind a web API that counts against the budget "shop-api": a call for the list,
    # and for a fetch a call for each batch and one for each key; each call signed in.

    def _call(self, ctx, path):
        ctx.http.signed_in("GET", ctx.settings.base_url + path)

    def list_all(self, ctx):
        self._call(ctx, "/orders")
        yield from super().list_all(ctx)

    def fetch(self, ctx, keys):
        self._call(ctx, "/orders/batch")
        for key in keys:
            self._call(ctx, "/orders/" + key)
        yield from super().fetch(ctx, keys)


class Login(fc.Settings):
    # The connection to the shop's web API, which signs in with a refresh token.
    token_url: str = "https://shop.example.test/oauth/token"
    base_url: str = "https://shop.example.test/api"
    client_id: str
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")


login = ConnectorPackage(
    "fcon-connector-shop",
    system="the shop",
    connection=Login,
    capabilities=Capabilities(read_modes=("events",)),
    streams=[Stream("orders", Counted, key="id", change=fc.Events())],
    sign_in=OAuth2(
        grant="refresh_token",
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        refresh_token="refresh_token",
        base_url="base_url",
    ),
)


class Pages(fc.Source):
    # A poll of the shop's orders, a page a question, each page one order.

    def read(self, ctx, pos, partition=None):
        keys = sorted(_read())
        for at, key in enumerate(keys[pos or 0:], start=(pos or 0) + 1):
            number, has = ask("page", [key])
            yield fc.Block([_answer(key, has[key], number)], cursor=at, last=at == len(keys))


class Till(MemoryDestination):
    # The shop's till, which can say what it holds of an order.

    def current(self, ctx, changes):
        return {}


orders = fc.Dataset("orders", source=Shop(), key="id", change=fc.Events(), partition=fc.ByKeyHash(1))


@orders.transform
def usable(change, ctx):
    # An order whose status is "skipped" is left out by the dataset's transform.
    if change.record.get("status") == "skipped":
        return fc.Skip
    return change


prices = fc.Approval(rules={"price-moves": "amount moves over 30%"})
orders_flow = fc.Flow("orders-copy", orders, to=[fc.Route(Till("till"), approval=prices)], schedule="0 2 * * *")
stock = fc.Dataset("stock", source=login.stream("orders", connection="shop-login"), key="id", change=fc.Events(), partition=fc.ByKeyHash(1),
                   budget="shop-api")
stock_flow = fc.Flow("stock-copy", stock, to=[MemoryDestination("stock-out")], schedule="0 3 * * *")
notes = fc.Dataset("notes", source=MemorySource([], key="id"), key="id", change=fc.Full())  # read by no flow
pages = fc.Dataset("pages", source=Pages(), key="id", change=fc.Cursor("id"))
pages_flow = fc.Flow("pages-copy", pages, to=[MemoryDestination("pages-out")])
"""


class Login:
    """The shop's sign-in: its token address, which issues a new access token at each call, and the tokens that expired."""

    def __init__(self) -> None:
        self.issued: list[str] = []
        self.expired: set[str] = set()
        self.server = TokenServer(("127.0.0.1", 0), TokenHandler)
        self.server.reset()
        self.server.before_answer = self._issue

    @property
    def url(self) -> str:
        """The token address."""
        return f"http://127.0.0.1:{self.server.server_address[1]}/oauth/token"

    def _issue(self) -> None:
        """The next answer: a token never issued before, good for an hour."""
        self.issued.append(f"access-{len(self.issued) + 1}-{secrets.token_hex(4)}")
        body = json.dumps({"access_token": self.issued[-1], "token_type": "Bearer", "expires_in": 3600}).encode()
        self.server.answer = StubAnswer(200, {"Content-Type": "application/json"}, body)

    def accepts(self, authorization: str | None) -> bool:
        """Whether the web API takes a call with this Authorization header: a token issued that has not expired."""
        token = (authorization or "").removeprefix("Bearer ")
        return token in self.issued and token not in self.expired


class WorkerKilled(BaseException):  # a kill, not an error: nothing in the product catches it
    """A worker's process killed: raised in its thread, it writes nothing more."""


def order(order_id: int, status: str, **more: object) -> dict[str, object]:
    """Order `order_id` as the shop holds it, with its status and any other fields."""
    return {"id": order_id, "status": status, **more}


class Shop:
    """The source system, as the files the package's sources read, and the questions they were asked."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.has({})

    def has(self, records: Mapping[str, object]) -> None:
        """The shop holds these records, by key, from now on: a record, or a word for what it says of it.

        The words: "busy" (an error for now), "refused" (an error for good), "silent" (no word about
        it), "slow" (past a fetch's time limit), "changing" (different at every question, and listed). A record
        with `"unlisted": True` is left out of the list, and fetched.
        """
        (self.folder / "shop.json").write_text(json.dumps(records), encoding="utf-8")

    def holds(self) -> dict[str, Any]:
        """What the shop holds now, by key."""
        return json.loads((self.folder / "shop.json").read_text(encoding="utf-8"))

    def hold(self, kind: str, *, read_when_let_go: bool = False) -> None:
        """Questions of this kind ("list", "fetch", "page") wait from now on until the test lets each go.

        A held question has read the shop when it was asked, or reads it when let go if `read_when_let_go`.
        """
        (self.folder / f"{kind}.held").write_text("when-let-go" if read_when_let_go else "when-asked")

    def wait_asked(self, kind: str, number: int = 1) -> None:
        """Waits until question `number` of this kind was asked."""
        wait_for(lambda: (self.folder / f"{kind}-{number}.asked").exists(), f"{kind} {number} to be asked")

    def let_go(self, kind: str, number: int = 1) -> None:
        """Lets question `number` of this kind answer."""
        (self.folder / f"{kind}-{number}.go").touch()

    def let_all_go(self) -> None:
        """Lets every question answer, held now or later: what a test leaves held never waits."""
        (self.folder / "all.go").touch()

    def asked(self, kind: str) -> list[list[str] | None]:
        """The keys of each question of this kind, in order: None for a question of no keys (a list)."""
        found: list[list[str] | None] = []
        while (self.folder / f"{kind}-{len(found) + 1}.asked").exists():
            found.append(json.loads((self.folder / f"{kind}-{len(found) + 1}.keys").read_text(encoding="utf-8")))
        return found


# The backends that wait for the backend `blocker`, or for one that waits for it, and so on: a row's second
# waiter waits for its first.
BLOCKED_BY = """
    WITH RECURSIVE blocked(pid) AS (
        SELECT pid FROM pg_stat_activity WHERE %(blocker)s = ANY(pg_blocking_pids(pid))
        UNION SELECT waiting.pid FROM pg_stat_activity AS waiting
        JOIN blocked ON blocked.pid = ANY(pg_blocking_pids(waiting.pid))
    )
    SELECT count(*) FROM blocked
"""


@dataclass(frozen=True)
class _Pid:
    pid: int


def backend_pid(tx: Transaction) -> int:
    """The backend the transaction runs in, which other transactions' lock waits name."""
    found = tx.fetch_one(_Pid, "SELECT pg_backend_pid() AS pid", {})
    assert found is not None
    return found.pid


def wait_for(condition: Callable[[], bool], what: str, timeout_s: float = WAIT_S) -> None:
    """Waits until `condition` holds, failing with `what` past `timeout_s`."""
    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"waited {timeout_s:.0f} s for {what}")
        time.sleep(0.01)


class Background:
    """A step run on a thread of its own; `join` waits for it and raises what it raised."""

    def __init__(self, step: Callable[[], object]) -> None:
        self._raised: list[BaseException] = []
        self._thread = threading.Thread(target=self._run, args=(step,), daemon=True)
        self._thread.start()

    def _run(self, step: Callable[[], object]) -> None:
        try:
            step()
        except BaseException as err:  # noqa: BLE001  # handed to the test's thread by `join`
            self._raised.append(err)

    def is_running(self) -> bool:
        """Whether the step is still running."""
        return self._thread.is_alive()

    def wait(self) -> None:
        """Waits for the step to end, at most `WAIT_S`."""
        self._thread.join(WAIT_S)

    def join(self) -> None:
        """Waits for the step to end, and raises what it raised."""
        self.wait()
        assert not self._thread.is_alive(), f"a step still runs after {WAIT_S:.0f} s"
        if self._raised:
            raise self._raised[0]


class SkewedClock:
    """A worker's clock set `by` away from the real time."""

    def __init__(self, by: timedelta) -> None:
        self.by = by

    def now(self) -> datetime:
        """The real time, moved by the skew."""
        return datetime.now(UTC) + self.by


class BackwardsClock:
    """A worker's clock that runs backwards: each time asked, a second earlier than the last."""

    def __init__(self) -> None:
        self._at = datetime.now(UTC)

    def now(self) -> datetime:
        """A second before the time it gave last."""
        self._at -= timedelta(seconds=1)
        return self._at


class _Killable:
    """A worker's connections, which die after its `kill_after`-th transaction: from then on it writes nothing.

    Or which wait after its `pause_after`-th, before its next begins, until the test lets it go on.
    """

    def __init__(self, source: ConnectionSource) -> None:
        self._source = source
        self.kill_after: int | None = None
        self.kill_when: Callable[[], bool] | None = None
        self.pause_after: int | None = None
        self.paused = threading.Event()  # set while the worker waits, paused
        self.go_on = threading.Event()
        self.done = 0  # transactions ended so far

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[tuple[object, ...]]]:
        """A connection of the source; none once killed, and the kill raised once the fatal transaction ended."""
        if self.kill_after is not None and self.done >= self.kill_after:
            raise WorkerKilled
        if self.pause_after is not None and self.done == self.pause_after:
            self.pause_after = None
            self.paused.set()
            if not self.go_on.wait(WAIT_S):
                raise TimeoutError("the paused worker was never let go on")
        with self._source.connection() as connection:
            yield connection
        self.done += 1
        if self.done == self.kill_after or (self.kill_when is not None and self.kill_when()):
            self.kill_after = self.done
            raise WorkerKilled


@dataclass(frozen=True)
class _Id:
    id: UUID


@dataclass(frozen=True)
class _Claim:
    id: UUID
    claim_token: UUID


@dataclass(frozen=True)
class _Count:
    count: int


@dataclass(frozen=True)
class _Seconds:
    seconds: float


@dataclass(frozen=True)
class _Read:
    read_id: UUID
    list_asked: int


@dataclass(frozen=True)
class _State:
    state: str


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_READY = (
    "UPDATE fcon.task SET not_before = now() - interval '1 second' WHERE tenant_id = %(tenant_id)s AND state = 'queued'",
    "UPDATE fcon.inbox_event SET not_before = NULL, claim_expires_at = now() - interval '1 second'"  # noqa: ISC004
    " WHERE tenant_id = %(tenant_id)s AND state = 'waiting'",
)
_EXPIRE = (
    "UPDATE fcon.task SET lease_ends_at = now() - interval '1 second'"  # noqa: ISC004
    " WHERE tenant_id = %(tenant_id)s AND state = 'claimed'",
    "UPDATE fcon.version SET lease_expires_at = now() - interval '1 second'"  # noqa: ISC004
    " WHERE tenant_id = %(tenant_id)s AND state = 'open' AND lease_expires_at IS NOT NULL",
)
# The work a fault test runs not done (`KINDS`): tasks queued, claimed or waiting, versions open, events waiting.
_OUTSTANDING: dict[str, LiteralString] = {
    "tasks": "SELECT count(*) AS count FROM fcon.task WHERE tenant_id = %(tenant_id)s"
    " AND state IN ('queued', 'claimed', 'waiting') AND kind <> 'deliver'",
    "versions": "SELECT count(*) AS count FROM fcon.version WHERE tenant_id = %(tenant_id)s AND state = 'open'",
    "events": "SELECT count(*) AS count FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s AND state = 'waiting'",
}
_EVENTS_OF_KEY = """
    SELECT count(*) AS count FROM fcon.inbox_event
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s AND key = %(key)s
"""


def record_code(store: Store, tenant: Context, folder: Path, package: str, version: str, code: str) -> HostedCode:
    """Writes a package version's code under `folder`, records it in the tenant's catalog, and gives where it is.

    The connector package the code declares inline is installed beside it, as its distribution's metadata.
    """
    module = package.replace("-", "_")
    (folder / module).mkdir(parents=True)
    (folder / "fcon_connector_shop-1.0.dist-info").mkdir()
    (folder / "fcon_connector_shop-1.0.dist-info" / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: fcon-connector-shop\nVersion: 1.0\n", encoding="utf-8"
    )
    (folder / module / "__init__.py").write_text('"""A test package."""\n', encoding="utf-8")
    (folder / module / "datasets.py").write_text(code, encoding="utf-8")
    sys.path.insert(0, str(folder))
    try:
        definitions = catalog_definitions(import_declarations(module), package=package, version=version)
    finally:
        sys.path.remove(str(folder))
        for name in [each for each in sys.modules if each.startswith(module)]:
            del sys.modules[name]
    record(store, Caller(tenant, Role.OPERATOR), read_definitions(definitions))
    return HostedCode(Hosted(package, version), folder, module)


class Worker:
    """One worker of the hub: its own store, so its clock and its death are its own, and its own host."""

    def __init__(self, hub: Hub, clock: Clock) -> None:
        self.hub = hub
        self._connections = _Killable(hub.source)
        self.store = Store(self._connections, clock, new_id)
        self._hosts: dict[str, Host] = {}  # by package version
        self.killed = False
        # The claims (task id, claim token) of the tasks it runs now, and of those its kill left claimed, till their
        # lease runs out: a claim of the same task since is not one of them.
        self.running: set[tuple[UUID, UUID]] = set()
        self.held_when_killed: set[tuple[UUID, UUID]] = set()

    @property
    def transactions(self) -> int:
        """How many transactions the worker has ended."""
        return self._connections.done

    def kill_after(self, transactions: int) -> None:
        """Kills the worker once it has ended this many transactions in all; 0 kills it before its next one."""
        self._connections.kill_after = transactions

    def kill_when(self, condition: Callable[[], bool]) -> None:
        """Kills the worker once a transaction of it ends with `condition` holding."""
        self._connections.kill_when = condition

    def pause_after(self, transactions: int) -> None:
        """Pauses the worker once it has ended this many transactions in all, before its next one begins."""
        self._connections.pause_after = transactions

    def wait_paused(self) -> None:
        """Waits until the worker is paused."""
        wait_for(self._connections.paused.is_set, "the worker to pause")

    def go_on(self) -> None:
        """Lets the paused worker go on."""
        self._connections.go_on.set()

    def host(self, version: str) -> Host:
        """The worker's host of the package version, started again once spent, the spent one closed."""
        if version in self._hosts and self._hosts[version].is_spent:
            self._hosts.pop(version).close()
        if version not in self._hosts:
            self._hosts[version] = start_host(self.hub.codes[version])
        return self._hosts[version]

    def close(self) -> None:
        """Stops the worker's hosts."""
        for host in self._hosts.values():
            host.close()

    def run(self, claimed: ClaimedTask) -> None:
        """Runs the claimed task through the worker's entry point for its kind, as the supervisor does.

        A store error gives the task up, as the supervisor's does; a kill ends the step, its claim held.
        """
        task = RunningTask(claimed, SETTINGS, key=KEY, allow_http=True)
        context, version = self.hub.tenant, claimed.package_version
        claim = (claimed.id, claimed.claim_token)
        self.running.add(claim)
        try:
            if claimed.is_hosted:
                run_event_seal(self.store, context, task, self.host(version), self.hub.codes[version], TIME_LIMIT_S)
            elif claimed.kind == "read":
                run_read(self.store, context, task, self.host(version), self.hub.codes[version])
            elif claimed.kind == "seal":
                run_seal(self.store, context, task, TIME_LIMIT_S)
            else:
                run_plan(self.store, context, task, TIME_LIMIT_S)
        except StoreError:
            pass  # given up, as the supervisor gives it up: the sweeper returns it
        except WorkerKilled:
            self.killed = True
            self.held_when_killed.add(claim)
            for host in self._hosts.values():
                host.stop("lease_lost")  # a killed worker's hosts die with it
        finally:
            self.running.discard(claim)


@dataclass
class Hub:
    """The test's tenant, the package recorded with its flows on, its versions' code, and its workers."""

    store: Store
    source: ConnectionSource
    tenant: Context
    database_url: str
    package: str
    codes: dict[str, HostedCode]  # by version: 1.0, and any the test records after
    shop: Shop
    workers: list[Worker] = field(default_factory=list[Worker])
    steps: list[Background] = field(default_factory=list["Background"])
    pushed: Counter[int] = field(default_factory=Counter[int])  # the events the test pushed, by key
    login: Login = field(default_factory=Login)  # the shop's sign-in, for the stock dataset
    api: str = ""  # the shop's web API's address, once it runs

    def tokens_issued(self) -> int:
        """How many access tokens the shop's token address has issued."""
        return len(self.login.issued)

    def token(self, number: int) -> str:
        """The `number`-th access token issued, from 1."""
        return self.login.issued[number - 1]

    def expire_token(self) -> None:
        """The access token in force expires: the hub's copy says it ran out, and the shop's web API turns it down."""
        self.login.expired.add(self.login.issued[-1])
        self.execute(
            "UPDATE fcon.connection_token SET expires_at = statement_timestamp() WHERE tenant_id = %(tenant_id)s"
        )

    def shop_api_answers(self, token: str) -> int:
        """The status the shop's web API answers a call signed in with `token`."""
        url, authorization = self.api + "/orders", {"Authorization": f"Bearer {token}"}
        request = urllib.request.Request(url, headers=authorization)  # noqa: S310  # the test's own local server
        try:
            with urllib.request.urlopen(request, timeout=WAIT_S) as answer:  # noqa: S310  # the test's own local server
                return answer.status
        except urllib.error.HTTPError as refused:
            refused.close()
            return refused.code

    def record(self, version: str, code: str) -> None:
        """Records another version of the package from `code`, beside the first, as `fcon catalog record` does."""
        folder = self.shop.folder.parent.parent / version
        self.codes[version] = record_code(self.store, self.tenant, folder, self.package, version, code)
        (folder / self.codes[version].module / "shop.path").write_text(str(self.shop.folder), encoding="utf-8")

    def entry(self, name: str) -> UUID:
        """The id of the package's catalog entry `name`."""
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(_Id, _ENTRY, {"name": f"{self.package}.{name}"})
        assert found is not None
        return found.id

    def set(self, entry: str, setting: str, value: str) -> None:
        """Gives the entry the operator's value of the setting."""
        with self.store.transaction(self.tenant) as tx:
            tx.insert(OPERATOR_SETTING, {"entry_id": self.entry(entry), "setting": setting, "value": value})

    def worker(self, clock: Clock | None = None) -> Worker:
        """A new worker of the hub, with the real clock unless given one."""
        made = Worker(self, clock or SystemClock())
        self.workers.append(made)
        return made

    def execute(self, *statements: LiteralString) -> None:
        """Runs statements on the tenant's rows, as a person at the database would: for times no move can set."""
        with psycopg.connect(self.database_url) as connection:
            for statement in statements:
                connection.execute(statement, {"tenant_id": self.tenant.tenant_id})

    def background(self, step: Callable[[], object]) -> Background:
        """Runs `step` on a thread of its own; the hub waits for it at its end, should the test not."""
        started = Background(step)
        self.steps.append(started)
        return started

    def ready_now(self) -> None:
        """Every queued task and waiting event of the tenant may be claimed now: the tests never wait out a wait."""
        self.execute(*_READY)

    def push(self, *keys: int, dataset: str = "orders") -> None:
        """Stores an event naming each order, as a webhook stores it."""
        events = [Event(f"evt-{secrets.token_hex(4)}", key=str(key)) for key in keys]
        with self.store.transaction(self.tenant) as tx:
            store_events(tx, pushed_dataset(tx, f"{self.package}.{dataset}"), events)
        self.pushed.update(keys)

    def start_comparison(self, flow: str = "orders-copy", version: str = "1.0") -> None:
        """Starts a run of a pushed dataset's flow on its schedule, at the package `version`: its plan, which plans the comparison's read and seal."""
        flow_id = self.entry(flow)
        with self.store.transaction(self.tenant) as tx:
            run_id = add_run(tx, NewRun(flow_id, "schedule", scheduled_at=datetime.now(UTC)))
            assert run_id is not None
            add_task(tx, NewTask("plan", flow_id, version, run_id=run_id, trigger="comparison"))

    def start_poll(self) -> None:
        """Starts a run of the pages flow, as its poll would: its plan, which plans its read and seal."""
        flow_id = self.entry("pages-copy")
        with self.store.transaction(self.tenant) as tx:
            run_id = add_run(tx, NewRun(flow_id, "backfill"))
            assert run_id is not None
            add_task(tx, NewTask("plan", flow_id, "1.0", run_id=run_id))

    def limit(self, calls_a_day: int) -> None:
        """The operator limits the budget "shop-api" to `calls_a_day`, which the stock dataset's source spends."""
        caller = Caller(replace(self.tenant, reason="the shop's plan"), Role.OPERATOR)
        set_limits(self.store, caller, Environment("test"), "shop-api", NewLimits(per_day=calls_a_day))

    def next_window(self) -> None:
        """Today's calls of "shop-api" become yesterday's, and its waiters are woken, as the leader's tick at midnight.

        The end a task last waited for becomes yesterday's too: a wait in the next window is a new
        one, never the same wait woken early.
        """
        with self.store.transaction(self.tenant) as tx:
            tx.execute(
                "UPDATE fcon.budget_window SET window_start = window_start - interval '1 day'"
                " WHERE tenant_id = %(tenant_id)s AND budget = 'shop-api'",
                {},
            )
            budgets.wake(tx, "shop-api")
        self.execute(
            "UPDATE fcon.task SET budget_waited_until = budget_waited_until - interval '1 day'"
            " WHERE tenant_id = %(tenant_id)s AND budget_waited_until IS NOT NULL"
        )

    def claimed(self, kinds: Sequence[str] = KINDS, *, hosting: bool = True) -> ClaimedTask | None:
        """The tenant's next task of these kinds, claimed; None when there is none.

        What can be claimed now goes first; only when nothing can, the waits run out at once (`ready_now`),
        as time passing would, so a task tried again later never starves the others. A claim not
        `hosting` the package takes no event seal: a run's seal only, as one beside them is claimed.
        """
        found = self._claim(kinds, hosting=hosting)
        if found is None:
            self.ready_now()
            found = self._claim(kinds, hosting=hosting)
        return found

    def _claim(self, kinds: Sequence[str], *, hosting: bool) -> ClaimedTask | None:
        """Claims the next task of these kinds; another tenant's, which an earlier test left behind, is cancelled."""
        while True:
            with self.store.transaction(self.tenant) as tx:
                hosted = [(self.package, version) for version in self.codes] if hosting else []
                found = claim(tx, SETTINGS, hosted, kinds, self.tenant.tenant_id)
            if found is None or found.tenant_id == self.tenant.tenant_id:
                return found
            with psycopg.connect(self.database_url) as connection:  # as `empty_queue` does: no test looks at it again
                connection.execute(
                    "UPDATE fcon.task SET state = 'cancelled' WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
                    {"tenant_id": found.tenant_id, "id": found.id},
                )

    def run_next(self, worker: Worker, kind: str) -> ClaimedTask:
        """Claims the next task of `kind` and runs it with `worker`: "plan", "read", "seal", or "event-seal".

        A "seal" is a run's, never an event seal queued beside it (newest-version-wins, decision 5);
        an "event-seal", and its events, are made ready at once (`ready_now`), so it goes before a run's seal, as
        an event's work does (ADR 0056).
        """
        if kind == "event-seal":
            self.ready_now()
        claimed = self.claimed(["seal"] if kind == "event-seal" else [kind], hosting=kind != "seal")
        assert claimed is not None, f"no {kind} task to run"
        assert claimed.is_hosted == (kind == "event-seal"), f"the next {claimed.kind} task is not an {kind}"
        worker.run(claimed)
        return claimed

    def run_until_quiet(self, worker: Worker) -> None:
        """Runs the tenant's work with `worker` until none is left; work that never ends fails the test.

        Nothing left to claim is not all done: a task given up on a store error stays claimed till
        its lease runs out, so a task left claimed that no worker runs, nor a killed one held, fails
        the test too. Waiting for a budget is no such task.
        """
        for _ in range(STEPS):
            claimed = self.claimed()
            if claimed is None:
                stranded = self._claims() - {
                    each for one in self.workers for each in one.running | one.held_when_killed
                }
                assert not stranded, f"{len(stranded)} tasks left claimed by no worker: given up, not done"
                return
            worker.run(claimed)
        raise AssertionError(f"work still left after {STEPS} tasks: it never ends")

    def _claims(self) -> set[tuple[UUID, UUID]]:
        """The tenant's tasks claimed now, each with its claim's token."""
        with self.store.transaction(self.tenant) as tx:
            rows = tx.fetch_all(
                _Claim,
                "SELECT id, claim_token FROM fcon.task WHERE tenant_id = %(tenant_id)s AND state = 'claimed'",
            )
        return {(row.id, row.claim_token) for row in rows}

    def take_over(self) -> None:
        """What a dead worker held is freed, as once its leases ran out: the sweeper returns its tasks and adds missing seals."""
        self.execute(*_EXPIRE)
        sweeper = Context(tenant_id=self.tenant.tenant_id, actor="system:sweeper", request_id="fault-sweep")
        reclaim_expired_leases(self.store, sweeper)
        add_missing_seal_tasks(self.store, sweeper)

    def _dataset(self, name: str) -> Dataset:
        return Dataset(self.entry(name), "id", parse_scheme("bucket:1" if name in ("orders", "stock") else ""))

    def kept(self, key: int, dataset: str = "orders") -> dict[str, Any] | None:
        """The record the hub holds now of order `key`, None when it holds none."""
        history = self.history(key, dataset)
        return history[-1] if history else None

    def history(self, key: int, dataset: str = "orders") -> list[dict[str, Any] | None]:
        """Every copy of order `key` the hub has held, one per commit that changed it, oldest first; None while it held none."""
        found: list[dict[str, Any] | None] = []
        with self.store.transaction(self.tenant) as tx:
            data = self._dataset(dataset)
            for commit in range(1, last_commit(tx, data) + 1):
                held = records_as_of(tx, data, [str(key)], commit).get(str(key))
                if not found or held != found[-1]:
                    found.append(held)
        return found if any(each is not None for each in found) else []

    def questions(self, key: int, dataset: str = "orders") -> int:
        """How many events of order `key` the hub stored itself, to ask for it again: those no test pushed."""
        with self.store.transaction(self.tenant) as tx:
            stored = tx.fetch_one(_Count, _EVENTS_OF_KEY, {"dataset_id": self.entry(dataset), "key": str(key)})
        assert stored is not None
        return stored.count - self.pushed[key]

    def partition(self, dataset: str) -> UUID:
        """The id of the dataset's one slice: "All", or bucket 0 of a dataset split by its key's hash."""
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(
                _Id,
                "SELECT id FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
                {"dataset_id": self.entry(dataset)},
            )
        assert found is not None
        return found.id

    def open_versions(self, dataset: str) -> int:
        """How many versions of the dataset are open: reads under way."""
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(
                _Count,
                "SELECT count(*) AS count FROM fcon.version"
                " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s AND state = 'open'",
                {"dataset_id": self.entry(dataset)},
            )
        assert found is not None
        return found.count

    def errors(self, kind: str) -> list[str]:
        """What the attempts of the tenant's tasks of `kind` ended with, oldest first: those that said anything."""
        with self.store.transaction(self.tenant) as tx:
            rows = tx.fetch_all(
                _State,
                "SELECT attempt.error_message AS state FROM fcon.task_attempt AS attempt"
                " JOIN fcon.task AS task ON task.tenant_id = attempt.tenant_id AND task.id = attempt.task_id"
                " WHERE attempt.tenant_id = %(tenant_id)s AND task.tenant_id = %(tenant_id)s AND task.kind = %(kind)s"
                " AND attempt.error_message IS NOT NULL ORDER BY attempt.created_at, attempt.id",
                {"kind": kind},
            )
        return [row.state for row in rows]

    def _checking(self, tx: Transaction, data: Dataset) -> list[_Read]:
        """The dataset's open complete reads whose list ended: their checks under way."""
        return tx.fetch_all(
            _Read,
            "SELECT DISTINCT read_id, list_asked FROM fcon.version WHERE tenant_id = %(tenant_id)s"
            " AND dataset_id = %(dataset_id)s AND state = 'open' AND kind = 'complete' AND list_asked IS NOT NULL",
            {"dataset_id": data.id},
        )

    def answers(self, dataset: str = "orders") -> int:
        """How many answers the checks under way of the dataset have stored, a lasting lack of one included."""
        data = self._dataset(dataset)
        with self.store.transaction(self.tenant) as tx:
            reads = self._checking(tx, data)
            return sum(answers_since(tx, data, read.read_id, read.list_asked + 1).count() for read in reads)

    def candidates(self, dataset: str = "orders") -> int:
        """How many records the dataset's open versions hold to seal: those found different from what the hub holds."""
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(
                _Count,
                "SELECT coalesce(sum(block.row_count), 0)::int AS count FROM fcon.record_block AS block"
                " JOIN fcon.version AS version ON version.tenant_id = block.tenant_id AND version.id = block.version_id"
                " WHERE block.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s"
                " AND version.dataset_id = %(dataset_id)s AND version.state = 'open' AND block.kind = 'records'",
                {"dataset_id": self.entry(dataset)},
            )
        assert found is not None
        return found.count

    def outstanding(self) -> dict[str, int]:
        """The tenant's work a fault test runs not done, each kind counted, those of none left out: tasks, versions, events."""
        with self.store.transaction(self.tenant) as tx:
            counts = {name: tx.fetch_one(_Count, query, {}) for name, query in _OUTSTANDING.items()}
        return {name: found.count for name, found in counts.items() if found is not None and found.count}

    def lock_waiters(self, blocker: int) -> int:
        """How many transactions wait now for a lock of the backend `blocker`, directly or behind another waiter."""
        with psycopg.connect(self.database_url) as connection:
            row = connection.execute(
                BLOCKED_BY,
                {"blocker": blocker},
            ).fetchone()
        return 0 if row is None else int(row[0])

    def noted_unanswered(self, key: int, dataset: str = "orders") -> bool:
        """Whether an open complete read whose list ended has order `key` no more to check: answered, or noted as never to be."""
        data = self._dataset(dataset)
        with self.store.transaction(self.tenant) as tx:
            reads = self._checking(tx, data)
            return any(str(key) not in missing_keys(tx, data, read.read_id, read.list_asked) for read in reads)

    def held(self, keys: Sequence[int], dataset: str = "orders") -> int:
        """How many of these orders the hub holds now."""
        with self.store.transaction(self.tenant) as tx:
            data = self._dataset(dataset)
            return len(records_as_of(tx, data, [str(key) for key in keys], last_commit(tx, data)))

    def deleted_by_version(self, dataset: str) -> list[int]:
        """How many records each sealed version of the dataset deleted, those that deleted any, oldest first."""
        with self.store.transaction(self.tenant) as tx:
            rows = tx.fetch_all(
                _Count,
                "SELECT deleted AS count FROM fcon.version WHERE tenant_id = %(tenant_id)s"
                " AND dataset_id = %(dataset_id)s AND state = 'sealed' AND deleted > 0 ORDER BY commit_number",
                {"dataset_id": self.entry(dataset)},
            )
        return [row.count for row in rows]

    def run_states(self, flow: str) -> list[str]:
        """The states of the runs of the package's flow `flow`, oldest first."""
        with self.store.transaction(self.tenant) as tx:
            rows = tx.fetch_all(
                _State,
                "SELECT state FROM fcon.run WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s"
                " ORDER BY created_at, id",
                {"flow_id": self.entry(flow)},
            )
        return [row.state for row in rows]

    def task_states(self, kind: str) -> list[str]:
        """The states of the tenant's tasks of `kind`, oldest first."""
        with self.store.transaction(self.tenant) as tx:
            rows = tx.fetch_all(
                _State,
                "SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = %(kind)s ORDER BY created_at, id",
                {"kind": kind},
            )
        return [row.state for row in rows]

    def set_aside(self, key: int) -> list[str]:
        """The reasons order `key` was set aside for, as said, oldest first."""
        with self.store.transaction(self.tenant) as tx:
            rows = tx.fetch_all(
                _State,
                "SELECT reason AS state FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s"
                " AND key = %(key)s ORDER BY created_at, id",
                {"key": str(key)},
            )
        return [row.state for row in rows]

    def events_waiting(self, key: int) -> int:
        """How many events of order `key` wait to be sealed."""
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(
                _Count,
                "SELECT count(*) AS count FROM fcon.inbox_event"
                " WHERE tenant_id = %(tenant_id)s AND key = %(key)s AND state = 'waiting'",
                {"key": str(key)},
            )
        return 0 if found is None else found.count

    def event_wait_s(self, key: int) -> float:
        """How long order `key`'s waiting event waits for its next try, from its last move, in seconds."""
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(
                _Seconds,
                "SELECT extract(epoch FROM not_before - updated_at)::float AS seconds FROM fcon.inbox_event"
                " WHERE tenant_id = %(tenant_id)s AND key = %(key)s AND state = 'waiting'",
                {"key": str(key)},
            )
        assert found is not None, f"no event of order {key} waits"
        return found.seconds

    def seal_order(self, key: int, status: str, **more: object) -> None:
        """The hub comes to hold order `key` as the shop has it now: an event, its seal, all work done."""
        holds = self.shop.holds()
        self.shop.has({**holds, str(key): order(key, status, **more)})
        self.push(key)
        self.run_until_quiet(self.worker())


class _Api(ThreadingHTTPServer):
    """The shop's web API, which takes the calls its sign-in accepts."""

    login: Login


class _Answering(BaseHTTPRequestHandler):
    """The shop's web API: answers 200 a call signed in with a good token, 401 any other."""

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        self.send_response(200 if cast(_Api, self.server).login.accepts(self.headers.get("Authorization")) else 401)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Keeps the test's output quiet."""


@contextmanager
def _web_api(login: Login) -> Generator[str]:
    """The shop's web API and its token address running while the block runs; gives the API's address."""
    server = _Api(("127.0.0.1", 0), _Answering)
    server.login = login
    for each in (server, login.server):
        threading.Thread(target=each.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        for each in (server, login.server):
            each.shutdown()
            each.server_close()


def _signs_in(store: Store, tenant: Context, login: Login, api: str) -> None:
    """The operator points the connection `shop-login` at the shop's token address and web API, its secrets set."""
    caller = Caller(replace(tenant, reason="the shop's test system"), Role.OPERATOR)
    for name, value in (("token_url", login.url), ("base_url", api), ("client_id", "the-hub")):
        set_setting(store, caller, Target("shop-login", f"read.{name}"), value)
    for name, value in (("client-secret", "cl13nt-s3cr3t"), ("refresh-token", "r3fr3sh-t0k3n")):
        set_secret(store, caller, Target("shop-login", f"read.{name}"), value, key=KEY)


@contextmanager
def open_hub(  # the store's parts, the tenant, where the code goes, and the code
    store: Store, source: ConnectionSource, tenant: Context, database_url: str, folder: Path, code: str = CODE
) -> Generator[Hub]:
    """The package recorded from `code` under `folder`, its flows on, a hub on it; its hosts stopped after."""
    package = f"shop-{secrets.token_hex(3)}"
    first = record_code(store, tenant, folder / "1.0", package, "1.0", code)
    hub = Hub(store, source, tenant, database_url, package, {"1.0": first}, Shop(folder / "1.0" / first.module))
    for flow in ("orders-copy", "pages-copy", "stock-copy"):
        hub.set(flow, "on", "on")
    try:
        with _web_api(hub.login) as api:
            _signs_in(store, tenant, hub.login, api)
            hub.api = api
            yield hub
    finally:
        hub.shop.let_all_go()
        for worker in hub.workers:
            worker.go_on()
        for step in hub.steps:
            step.wait()
        for worker in hub.workers:
            worker.close()


def seeds(default: int = 3) -> list[int]:
    """The seeds of the random orderings: FCON_FAULT_SEED alone when set, else FCON_FAULT_SEEDS of them, else `default`."""
    if one := os.environ.get("FCON_FAULT_SEED"):
        return [int(one)]
    return list(range(int(os.environ.get("FCON_FAULT_SEEDS", default))))
