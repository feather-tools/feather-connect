"""Read and deliver tasks whose work names a budget, run by a worker (call-budgets, design decisions 6 to 8).

The package's code runs in a real host and calls a stub web API in the test, through the shared
web client, so every call counts against the budget "shop-api". A read that reaches a limit is
parked waiting for the budget, spending no try, its version, cursor and read lock kept, and its
next claim carries on from the cursor; a delivery's attempt ends kept, spending no try, its
delivery still applying, and its next attempt sends the block again. A read or a call that could
never fit fails at once, lasting. Every test starts with no other tenant's task queued.
"""

import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast
from uuid import UUID

import pytest

from fcon_server import budgets
from fcon_server.api.environment import Environment
from fcon_server.budgets import NewLimits, set_limits
from fcon_server.connections.tokens import WaitForSignIn
from fcon_server.data.blocks import decode_records
from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.delivery import ledger
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.operators import cancel_task, retry_task
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.engine.triggers import Trigger
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.deliveries import run_deliver
from fcon_server.worker.hosts import Host, HostedCode, start_host
from fcon_server.worker.reads import RunningTask, run_read

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

ENGINE = default_settings()

CODE = """
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

API = %(api)r


class Pages(fc.Source):
    # Three pages of orders: each page one call, and its details another; carrying on after the page `pos` names.

    def __init__(self, cost=1):
        self.cost = cost

    def read(self, ctx, pos, partition=None):
        for page in range((pos or {}).get("page", 0) + 1, 4):
            ctx.http.request("GET", API + "/orders/" + str(page), cost=self.cost)
            ctx.http.request("GET", API + "/orders/" + str(page) + "/details")
            yield fc.Block([{"id": page}], cursor={"page": page}, last=page == 3)


class Listing(fc.Source):
    # A pushed dataset's records, which its source can also list, one call a record; it is never read.

    def read(self, ctx, pos, partition=None):
        raise AssertionError("a listing read never reads")

    def list_all(self, ctx):
        for key in (1, 2):
            ctx.http.request("GET", API + "/listing/" + str(key))
            yield fc.Block([{"id": key}], last=key == 2)


class Cursorless(fc.Source):
    # Two pages, one call each, the first block with no cursor: a try after a wait starts over.

    def read(self, ctx, pos, partition=None):
        ctx.http.request("GET", API + "/orders/1")
        yield fc.Block([{"id": 1}])
        ctx.http.request("GET", API + "/orders/2")
        yield fc.Block([{"id": 2}], last=True)


class Alternating(fc.Source):
    # A buggy paging: from page A it reads page B, from B page A again, one call a page, and never ends.

    def read(self, ctx, pos, partition=None):
        while True:
            ctx.http.request("GET", API + "/orders/1")
            pos = {"page": "B"} if pos == {"page": "A"} else {"page": "A"}
            yield fc.Block([{"id": 1}], cursor=pos)


class Stock(fc.Destination):
    write_mode = "upsert"
    # The shop's stock: each change posted by one call.

    repeat_safe = "update_by_key"

    def write(self, ctx, block):
        for change in block.changes:
            ctx.http.request("POST", API + "/stock/" + change.key)
        return fc.Outcomes.all_applied(block)

    def reverse(self, ctx, block):
        for change in block.changes:
            ctx.http.request("POST", API + "/stock/" + change.key + "/undo")
        return fc.Outcomes.all_applied(block)


class Shelf(Stock):
    # A stock whose levels can be read, a call a change.

    def current(self, ctx, changes):
        for change in changes:
            ctx.http.request("GET", API + "/stock/" + change.key)
        return {change.change_id: {"id": int(change.key), "count": 10} for change in changes}


orders = fc.Dataset("orders", source=Pages(), key="id", change=fc.Full(), budget="shop-api")
orders_flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])
heavy = fc.Dataset("heavy", source=Pages(cost=20), key="id", change=fc.Full(), budget="shop-api")
heavy_flow = fc.Flow("heavy-copy", heavy, to=[MemoryDestination("heavy-copy-destination")])
restarting = fc.Dataset("restarting", source=Cursorless(), key="id", change=fc.Full(), budget="shop-api")
restarting_flow = fc.Flow("restarting-copy", restarting, to=[MemoryDestination("restarting-copy-destination")])
cycling = fc.Dataset("cycling", source=Alternating(), key="id", change=fc.Full(), budget="shop-api")
cycling_flow = fc.Flow("cycling-copy", cycling, to=[MemoryDestination("cycling-copy-destination")])
free = fc.Dataset("free", source=Pages(), key="id", change=fc.Full())
free_flow = fc.Flow("free-copy", free, to=[MemoryDestination("free-copy-destination")])
listed = fc.Dataset(
    "listed", source=Listing(), key="id", change=fc.Events(), partition=fc.ByKeyHash(1), budget="shop-api"
)
listed_flow = fc.Flow("listed-copy", listed, to=[MemoryDestination("listed-copy-destination")], schedule="0 2 * * *")
levels = fc.Dataset("levels", source=MemorySource([], key="id"), key="id", change=fc.Full())
levels_flow = fc.Flow("levels-copy", levels, to=[fc.Route(Stock("stock"), budget="shop-api")])
counts = fc.Dataset("counts", source=MemorySource([], key="id"), key="id", change=fc.Full())
moves = fc.Approval(rules={"count-moves": "count change > 50%%"})
counts_flow = fc.Flow("counts-copy", counts, to=[fc.Route(Shelf("shelf"), budget="shop-api", approval=moves)])
"""


class _Answering(BaseHTTPRequestHandler):
    """Answers every call 200, keeping its method and path."""

    def do_GET(self) -> None:
        self._answer()

    def do_POST(self) -> None:
        self._answer()

    def _answer(self) -> None:
        cast(_Api, self.server).called.append(f"{self.command} {self.path}")
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Keeps the test's output quiet."""


class _Api(ThreadingHTTPServer):
    """A web API that keeps each call it answered."""

    called: list[str]


@pytest.fixture(scope="module")
def api_server() -> Iterator[_Api]:
    server = _Api(("127.0.0.1", 0), _Answering)
    server.called = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def api(api_server: _Api) -> _Api:
    api_server.called.clear()
    return api_server


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass(frozen=True)
class TaskRow:
    state: str
    waiting_reason: str | None
    waits_for_budget: str | None
    not_before: datetime
    tries_spent: int
    records_read: int | None
    trigger: str


@dataclass(frozen=True)
class Version:
    row_version: int


@dataclass(frozen=True)
class Used:
    used: int


@dataclass(frozen=True)
class OpenVersion:
    read_cursor: object
    has_lease: bool


@dataclass(frozen=True)
class Data:
    data: bytes


@dataclass(frozen=True)
class AttemptRow:
    state: str
    is_chargeable: bool
    error_message: str | None


@dataclass(frozen=True)
class Started:
    block_started: int | None


@dataclass(frozen=True)
class ErrorRow:
    error_message: str | None


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_TASK = """
    SELECT state, waiting_reason, waits_for_budget, not_before, tries_spent, records_read, trigger
    FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""
_USED_TODAY = """
    SELECT used FROM fcon.budget_window
    WHERE tenant_id = %(tenant_id)s AND budget = 'shop-api' AND length = 'day'
"""
_OPEN_VERSIONS = """
    SELECT read_cursor, lease_expires_at IS NOT NULL AS has_lease FROM fcon.version
    WHERE tenant_id = %(tenant_id)s AND read_id = %(id)s AND state = 'open'
"""
_RECORDS_OF_READ = """
    SELECT block.data FROM fcon.record_block AS block
    JOIN fcon.version AS version ON version.tenant_id = block.tenant_id AND version.id = block.version_id
    WHERE block.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s AND version.read_id = %(id)s
        AND block.kind = 'records'
"""
_TASK_ERROR = """
    SELECT error_message FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s
    ORDER BY attempt DESC LIMIT 1
"""
_DELIVERY_ATTEMPTS = """
    SELECT state, is_chargeable, error_message FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s ORDER BY number
"""
_LOG_LINES = """
    SELECT message AS error_message FROM fcon.task_log_line
    WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s AND logger = 'fcon.budgets' ORDER BY logged_at, id
"""
_CLAIMABLE_NOW = """
    UPDATE fcon.task SET state = 'queued', waiting_reason = NULL, not_before = statement_timestamp() - interval '1 second'
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""
_USE_TODAY = """
    UPDATE fcon.budget_window SET used = %(calls)s
    WHERE tenant_id = %(tenant_id)s AND budget = 'shop-api' AND length = 'day'
"""
_NEXT_DAY = """
    UPDATE fcon.budget_window SET window_start = window_start - interval '1 day'
    WHERE tenant_id = %(tenant_id)s AND budget = 'shop-api'
"""
_DELIVERY_STATE = "SELECT state AS error_message FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
_DELIVERY_OF_ROUTE = """
    SELECT delivery.id FROM fcon.delivery AS delivery
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE delivery.tenant_id = %(tenant_id)s AND route.tenant_id = %(tenant_id)s AND route.name = %(name)s
"""


@dataclass
class Shop:
    """The recorded package, a host of it, and what the tests do and read."""

    store: Store
    tenant: Context
    code: HostedCode
    host: Host
    api: _Api

    @property
    def package(self) -> str:
        return self.code.hosted.package

    def entry(self, name: str) -> UUID:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(Id, _ENTRY, {"name": f"{self.package}.{name}"})
        assert found is not None
        return found.id

    def limits(self, **limits: int) -> None:
        """The operator sets the limits of "shop-api", which wakes its waiters."""
        caller = Caller(replace(self.tenant, reason="the shop's plan"), Role.OPERATOR)
        set_limits(self.store, caller, Environment("test"), "shop-api", NewLimits(**limits))

    def claimed_read(
        self,
        dataset: str = "orders",
        scheme: str = "",
        values: dict[str, object] | None = None,
        trigger: Trigger = "poll",
    ) -> ClaimedTask:
        """A run of the dataset's flow with a read of the whole dataset, or its slice of `values`, claimed; started by `trigger`."""
        with self.store.transaction(self.tenant) as tx:
            flow_id, dataset_id = self.entry(f"{dataset}-copy"), self.entry(dataset)
            partition = ensure_partition(tx, dataset_id, parse_scheme(scheme), values or {})
            run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="backfill"))
            assert run_id is not None
            start_run(tx, run_id)
            add_task(tx, NewTask("read", flow_id, "1.0", run_id=run_id, partition_id=partition.id, trigger=trigger))
        return self.claim(["read"])

    def claim(self, kinds: list[str]) -> ClaimedTask:
        with self.store.transaction(self.tenant) as tx:
            found = claim(tx, ENGINE, hosted=[(self.package, "1.0")], kinds=kinds)
        assert found is not None
        return found

    def read(self, claimed: ClaimedTask) -> None:
        run_read(self.store, self.tenant, RunningTask(claimed, ENGINE), self.host, self.code)

    def deliver(self, claimed: ClaimedTask) -> None:
        run_deliver(self.store, self.tenant, RunningTask(claimed, ENGINE), self.host, self.code, jitter=lambda: 0.0)

    def seal_levels(self, *ids: int) -> UUID:
        """Reads and seals stock levels of these ids, which makes a delivery to the route "stock"; gives it."""
        return self.seal("levels", "stock", [{"id": each} for each in ids])

    def seal(self, dataset: str, route: str, records: list[dict[str, object]]) -> UUID:
        """Reads and seals these records of the dataset, which makes a delivery to its one route; gives it."""
        read = start_read(self.store, self.tenant, Dataset(self.entry(dataset), "id"))
        read.add(records)
        read.seal()
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(Id, _DELIVERY_OF_ROUTE, {"name": f"{self.package}.{route}"})
        assert found is not None
        return found.id

    def task(self, task_id: UUID) -> TaskRow:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(TaskRow, _TASK, {"id": task_id})
        assert found is not None
        return found

    def task_error(self, task_id: UUID) -> str | None:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(ErrorRow, _TASK_ERROR, {"id": task_id})
        assert found is not None
        return found.error_message

    def used_today(self) -> int:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(Used, _USED_TODAY)
        return 0 if found is None else found.used

    def open_versions(self, read_id: UUID) -> list[tuple[object, bool]]:
        """Each open version of the read: its cursor, and whether a worker holds its lease."""
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_all(OpenVersion, _OPEN_VERSIONS, {"id": read_id})
        return [(each.read_cursor, each.has_lease) for each in found]

    def read_ids(self, read_id: UUID) -> list[object]:
        with self.store.transaction(self.tenant) as tx:
            blocks = tx.fetch_all(Data, _RECORDS_OF_READ, {"id": read_id})
        return sorted(record.fields["id"] for block in blocks for record in decode_records(block.data))

    def delivery_attempts(self, delivery_id: UUID) -> list[AttemptRow]:
        with self.store.transaction(self.tenant) as tx:
            return tx.fetch_all(AttemptRow, _DELIVERY_ATTEMPTS, {"id": delivery_id})

    def budget_lines(self, task_id: UUID) -> list[str]:
        """The lines the budget service kept in the task's log, in order."""
        with self.store.transaction(self.tenant) as tx:
            return [str(each.error_message) for each in tx.fetch_all(ErrorRow, _LOG_LINES, {"id": task_id})]

    def row_version(self, task_id: UUID) -> int:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(
                Version,
                "SELECT row_version FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
                {"id": task_id},
            )
        assert found is not None
        return found.row_version

    def used(self, calls: int) -> None:
        """Today's window of "shop-api" has used `calls` calls."""
        budgets.take(self.store, self.tenant.tenant_id, "shop-api", "high", want=1, cost=1)
        with self.store.transaction(self.tenant) as tx:
            tx.execute(_USE_TODAY, {"calls": calls})

    def next_day(self) -> None:
        """Today's calls of "shop-api" become yesterday's, and its waiters are woken, as the leader's tick would at midnight."""
        with self.store.transaction(self.tenant) as tx:
            tx.execute(_NEXT_DAY)
            budgets.wake(tx, "shop-api")

    def blocks_started(self, delivery_id: UUID) -> list[int | None]:
        """Each attempt's block started, which makes it maybe sent to the next attempt."""
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_all(
                Started,
                "SELECT block_started FROM fcon.delivery_attempt"
                " WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s ORDER BY number",
                {"id": delivery_id},
            )
        return [row.block_started for row in found]

    def last_wait_was_yesterday(self, task_id: UUID) -> None:
        """The task's last wait for its budget ended a day before the one it would wait for now."""
        with self.store.transaction(self.tenant) as tx:
            tx.execute(
                "UPDATE fcon.task SET budget_waited_until = budget_waited_until - interval '1 day'"
                " WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
                {"id": task_id},
            )

    def delivery_state(self, delivery_id: UUID) -> str | None:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(ErrorRow, _DELIVERY_STATE, {"id": delivery_id})
        assert found is not None
        return found.error_message


@pytest.fixture
def shop(store: Store, tenant: Context, record_package: Callable[[str], HostedCode], api: _Api) -> Iterator[Shop]:
    code = record_package(CODE % {"api": f"http://127.0.0.1:{api.server_address[1]}"})
    host = start_host(code)
    yield Shop(store, tenant, code, host, api)
    host.close()


def next_midnight() -> datetime:
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)


class TestABudgetedRead:
    def test_with_no_limits_it_ends_done_and_its_calls_are_counted_today(self, shop: Shop):
        claimed = shop.claimed_read()

        shop.read(claimed)

        assert shop.task(claimed.id).state == "done"
        assert (len(shop.api.called), shop.used_today()) == (6, 6)

    def test_reaching_its_limit_it_waits_for_the_budget_spending_no_try_its_read_kept(self, shop: Shop):
        shop.limits(per_day=4)
        claimed = shop.claimed_read()

        shop.read(claimed)

        task = shop.task(claimed.id)
        assert (task.state, task.waiting_reason, task.waits_for_budget) == ("waiting", "budget", "shop-api")
        assert (task.not_before, task.tries_spent) == (next_midnight(), 0)
        assert shop.open_versions(claimed.id) == [({"page": 2}, False)]
        assert shop.read_ids(claimed.id) == [1, 2]
        assert (len(shop.api.called), shop.used_today()) == (4, 4)

    def test_raising_the_limit_lets_it_carry_on_from_its_cursor_reading_each_page_once(self, shop: Shop):
        shop.limits(per_day=4)
        shop.read(shop.claimed_read())
        shop.limits(per_day=100)
        claimed = shop.claim(["read"])

        shop.read(claimed)

        assert (shop.task(claimed.id).state, shop.task(claimed.id).records_read) == ("done", 3)
        assert shop.read_ids(claimed.id) == [1, 2, 3]
        assert sorted(shop.api.called) == sorted(
            f"GET /orders/{page}{part}" for page in (1, 2, 3) for part in ("", "/details")
        )

    def test_resumed_then_waiting_for_its_sign_in_it_keeps_its_place(self, shop: Shop, monkeypatch: pytest.MonkeyPatch):
        """Adversarial round 1, L2-9: else the sign-in's wait loses the parked read, and its pages are read again."""
        shop.limits(per_day=4)
        shop.read(shop.claimed_read())
        shop.limits(per_day=100)

        def no_token_yet(*_: object) -> WaitForSignIn:
            return WaitForSignIn(timedelta(minutes=1))

        with monkeypatch.context() as patched:
            patched.setattr("fcon_server.worker.reads.connection_values", no_token_yet)
            put_off = shop.claim(["read"])
            shop.read(put_off)
        assert [has_lease for _, has_lease in shop.open_versions(put_off.id)] == [False]
        with shop.store.transaction(shop.tenant) as tx:
            tx.execute(_CLAIMABLE_NOW, {"id": put_off.id})
        claimed = shop.claim(["read"])

        shop.read(claimed)

        assert shop.task(claimed.id).state == "done"
        assert sorted(shop.api.called) == sorted(
            f"GET /orders/{page}{part}" for page in (1, 2, 3) for part in ("", "/details")
        )

    def test_cancelled_while_waiting_its_read_lock_goes_to_the_slices_next_read(self, shop: Shop):
        """Convention 19: else the slice's reads retry behind a read nobody will finish until its run ends."""
        shop.limits(per_day=4)
        waiting = shop.claimed_read()
        shop.read(waiting)
        with shop.store.transaction(shop.tenant) as tx:  # its run stays open, as a day's run does
            add_task(tx, NewTask("plan", shop.entry("orders-copy"), "1.0", run_id=waiting.run_id))
            cancel_task(tx, waiting.id, shop.row_version(waiting.id))
        shop.limits(per_day=100)
        claimed = shop.claimed_read()

        shop.read(claimed)

        assert (shop.task(claimed.id).state, shop.open_versions(waiting.id)) == ("done", [])

    def test_whose_one_call_never_fits_fails_at_its_first_try_without_a_call(self, shop: Shop):
        shop.limits(per_second=10)
        claimed = shop.claimed_read("heavy")

        shop.read(claimed)

        assert shop.task(claimed.id).state == "failed"
        assert shop.task_error(claimed.id) == "one call counts as 20 and shop-api allows 10 a second"
        assert shop.api.called == []

    def test_a_pushed_datasets_comparison_waiting_for_its_budget_is_cleaned_up_as_it_lists_all_again(self, shop: Shop):
        shop.limits(per_day=3)
        shop.used(2)
        claimed = shop.claimed_read("listed", scheme="bucket:1", values={"bucket": 0}, trigger="comparison")

        shop.read(claimed)

        assert (shop.task(claimed.id).state, shop.open_versions(claimed.id)) == ("waiting", [])

    def test_a_pushed_datasets_comparison_needing_more_than_a_window_fails_as_never_fitting(self, shop: Shop):
        """Convention 19: a listing starts over after every wait, so 2 calls through 1 a day would wait for ever."""
        shop.limits(per_day=1)
        claimed = shop.claimed_read("listed", scheme="bucket:1", values={"bucket": 0}, trigger="comparison")

        shop.read(claimed)

        assert (shop.task(claimed.id).state, shop.open_versions(claimed.id)) == ("failed", [])
        assert shop.task_error(claimed.id) == "never fits budget shop-api (1 call per day): raise the limit or retry"

    def test_a_block_with_no_cursor_is_no_progress_so_more_than_a_window_since_the_start_fails(self, shop: Shop):
        """Adversarial round 3, L1-3: its next try starts over, so 2 calls through 1 a day would replay every day."""
        shop.limits(per_day=1)
        claimed = shop.claimed_read("restarting")

        shop.read(claimed)

        assert shop.task(claimed.id).state == "failed"
        assert shop.task_error(claimed.id) == "never fits budget shop-api (1 call per day): raise the limit or retry"

    def test_a_cursor_alternating_across_claims_fails_after_three_waits_without_progress(self, shop: Shop):
        """The owner, 23-Dec-2026 (R5-1): each claim ends at a cursor an earlier one wrote, so it never gets on."""
        shop.limits(per_day=1)
        claimed = shop.claimed_read("cycling")
        for _ in range(6):  # A and B are new once each; then three waits back at them; the next is never
            shop.read(claimed)
            if shop.task(claimed.id).state != "waiting":
                break
            shop.next_day()
            shop.last_wait_was_yesterday(claimed.id)  # the clock stays: else each wait is the same day's, woken early
            claimed = shop.claim(["read"])

        assert shop.task(claimed.id).state == "failed"
        assert str(shop.task_error(claimed.id)).startswith("made no progress through budget shop-api in 3 waits")

    def test_a_wait_whose_claim_was_lost_writes_nothing_and_its_next_claim_cleans_the_read_up(
        self, shop: Shop, monkeypatch: pytest.MonkeyPatch
    ):
        def lost(*args: object, **kwargs: object) -> None:
            raise LeaseLostError

        shop.limits(per_day=4)
        claimed = shop.claimed_read()
        monkeypatch.setattr("fcon_server.budgets.park", lost)

        shop.read(claimed)

        assert shop.task(claimed.id).state == "claimed"
        assert shop.open_versions(claimed.id) == [({"page": 2}, True)]

    def test_asked_to_cancel_after_its_last_block_it_ends_cancelled_its_read_cleaned_up(
        self, shop: Shop, monkeypatch: pytest.MonkeyPatch
    ):
        parking = budgets.park

        def asked_to_cancel_first(tx: Transaction, claimed: ClaimedTask, *args: Any, **kwargs: Any) -> str:
            tx.execute(
                "UPDATE fcon.task SET is_cancel_requested = true WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
                {"id": claimed.id},
            )
            return parking(tx, claimed, *args, **kwargs)

        shop.limits(per_day=4)
        claimed = shop.claimed_read()
        monkeypatch.setattr("fcon_server.budgets.park", asked_to_cancel_first)

        shop.read(claimed)

        assert (shop.task(claimed.id).state, shop.open_versions(claimed.id)) == ("cancelled", [])

    def test_a_read_whose_dataset_names_no_budget_is_held_back_by_none(self, shop: Shop):
        shop.limits(per_day=1)
        claimed = shop.claimed_read("free")

        shop.read(claimed)

        assert shop.task(claimed.id).state == "done"
        assert shop.used_today() == 0


class TestABudgetedDelivery:
    def test_reaching_its_limit_its_attempt_ends_kept_spending_no_try_the_delivery_and_its_task_waiting(
        self, shop: Shop
    ):
        shop.limits(per_day=2)
        delivery_id = shop.seal_levels(1, 2, 3)
        claimed = shop.claim(["deliver"])

        shop.deliver(claimed)

        task = shop.task(claimed.id)
        assert (task.state, task.waits_for_budget, task.tries_spent) == ("waiting", "shop-api", 0)
        assert shop.delivery_state(delivery_id) == "waiting"
        midnight = f"{next_midnight():%Y-%m-%d %H:%M:%S} UTC"
        assert shop.delivery_attempts(delivery_id) == [
            AttemptRow("retried", is_chargeable=False, error_message=f"waiting for budget shop-api until {midnight}")
        ]
        assert len(shop.api.called) == 2

    def test_one_parked_with_an_events_delivery_behind_it_takes_its_urgency_and_tries_again(
        self, shop: Shop, force_task: Callable[..., None]
    ):
        """An event's delivery came while this one was claimed, so none lent it urgency: parking, it borrows it (#214)."""
        shop.limits(per_day=2)
        in_front = shop.seal_levels(1, 2, 3)
        claimed = shop.claim(["deliver"])
        with shop.store.transaction(shop.tenant) as tx:  # started, so the next seal makes a delivery of its own
            ledger.move(tx, ledger.read(tx, in_front), "applying")
        shop.seal_levels(1, 2, 3, 4)
        other = "SELECT id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'deliver' AND id <> %(id)s"
        with shop.store.transaction(shop.tenant) as tx:
            [behind] = tx.fetch_all(Id, other, {"id": claimed.id})
        force_task(shop.tenant, behind.id, trigger="event")

        shop.deliver(claimed)

        parked = shop.task(claimed.id)
        assert (parked.state, parked.trigger) == ("queued", "event")

    def test_a_block_that_waited_before_any_counted_call_may_still_have_been_sent(self, shop: Shop):
        """Adversarial round 8, L1-3: a call counted as 0 may have reached the destination, so the block is found first."""
        shop.limits(per_day=100)
        shop.used(100)  # today's window full: the block waits before its first counted call
        delivery_id = shop.seal_levels(1)

        shop.deliver(shop.claim(["deliver"]))

        assert shop.blocks_started(delivery_id) == [0]

    def test_a_reverse_reaching_its_limit_stays_reversing_and_its_task_waits(self, shop: Shop):
        delivery_id = shop.seal_levels(1, 2)
        shop.deliver(shop.claim(["deliver"]))
        with shop.store.transaction(shop.tenant) as tx:
            ledger.move(tx, ledger.read(tx, delivery_id), "reversing")
        shop.limits(per_day=3)  # 2 used today by the delivery
        claimed = shop.claim(["deliver"])

        shop.deliver(claimed)

        assert (shop.task(claimed.id).state, shop.delivery_state(delivery_id)) == ("waiting", "reversing")
        assert shop.api.called[-1] == "POST /stock/1/undo"

    def test_bigger_than_its_window_it_is_cut_to_fit_and_finishes_window_by_window_sending_each_change_once(
        self, shop: Shop
    ):
        """The owner, 23-Dec-2026 (option B): a batch is cut to the calls the smallest window allows, the order kept."""
        shop.limits(per_day=2)
        delivery_id = shop.seal_levels(1, 2, 3, 4, 5)

        for _day in range(3):
            shop.deliver(shop.claim(["deliver"]))
            shop.next_day()

        assert shop.delivery_state(delivery_id) == "applied"
        assert shop.api.called == [f"POST /stock/{each}" for each in (1, 2, 3, 4, 5)]

    def test_cut_to_fit_its_task_log_says_why_and_each_blocks_progress(self, shop: Shop):
        shop.limits(per_day=2)
        shop.seal_levels(1, 2, 3, 4, 5)
        claimed = shop.claim(["deliver"])

        shop.deliver(claimed)

        assert shop.budget_lines(claimed.id) == [
            "split to fit budget shop-api: 2 calls per day; 3 blocks",
            "block 1 of 3 sent",
        ]

    def test_that_fits_its_window_it_is_not_cut(self, shop: Shop):
        shop.limits(per_day=100)
        delivery_id = shop.seal_levels(1, 2, 3)
        claimed = shop.claim(["deliver"])

        shop.deliver(claimed)

        assert (shop.delivery_state(delivery_id), shop.budget_lines(claimed.id)) == ("applied", [])

    def test_its_blocks_cut_at_its_first_start_are_kept_after_the_limit_is_raised(self, shop: Shop):
        """A block's number is part of its changes' idempotency keys, so a started delivery keeps its blocks."""
        shop.limits(per_day=2)
        delivery_id = shop.seal_levels(1, 2, 3, 4, 5)
        shop.deliver(shop.claim(["deliver"]))
        shop.limits(per_day=100)
        claimed = shop.claim(["deliver"])

        shop.deliver(claimed)

        assert shop.delivery_state(delivery_id) == "applied"
        assert shop.budget_lines(claimed.id)[-2:] == ["block 2 of 3 sent", "block 3 of 3 sent"]

    def test_a_block_that_no_longer_fits_after_its_limit_was_lowered_fails_lasting_and_a_retry_works(self, shop: Shop):
        """The owner, 23-Dec-2026: blocks fixed before a limit was lowered never loop; they fail, saying what to do."""
        shop.limits(per_day=100)
        shop.used(100)  # today's window full: the delivery's first start waits before sending anything
        delivery_id = shop.seal_levels(1, 2, 3, 4, 5)
        shop.deliver(shop.claim(["deliver"]))  # its one block of 5 fixed at the limit of 100, then it waits
        shop.limits(per_day=3)  # lowered while the delivery is in progress
        shop.next_day()
        claimed = shop.claim(["deliver"])

        shop.deliver(claimed)

        assert (shop.task(claimed.id).state, shop.delivery_state(delivery_id)) == ("failed", "failed")
        assert shop.task_error(claimed.id) == "never fits budget shop-api (3 calls per day): raise the limit or retry"
        shop.limits(per_day=100)
        shop.next_day()
        with shop.store.transaction(shop.tenant) as tx:
            retry_task(tx, claimed.id, shop.row_version(claimed.id))
        retried = shop.claim(["deliver"])
        shop.deliver(retried)
        assert (shop.task(retried.id).state, shop.delivery_state(delivery_id)) == ("done", "applied")

    def test_a_reverse_bigger_than_its_window_fails_as_never_fitting_instead_of_replaying(self, shop: Shop):
        """Adversarial round 1, L1-3 (convention 19): a reverse resends every block after a wait, so it keeps no progress."""
        shop.limits(per_day=2)
        delivery_id = shop.seal_levels(1, 2, 3, 4)
        for _day in range(2):  # applied in blocks of two, a day each
            shop.deliver(shop.claim(["deliver"]))
            shop.next_day()
        with shop.store.transaction(shop.tenant) as tx:
            ledger.move(tx, ledger.read(tx, delivery_id), "reversing")
        claimed = shop.claim(["deliver"])

        shop.deliver(claimed)

        assert shop.task(claimed.id).state == "failed"
        assert shop.task_error(claimed.id) == "never fits budget shop-api (2 calls per day): raise the limit or retry"

    def test_raising_the_limit_sends_the_block_again_and_the_delivery_is_applied(self, shop: Shop):
        shop.limits(per_day=2)
        delivery_id = shop.seal_levels(1, 2, 3)
        shop.deliver(shop.claim(["deliver"]))
        shop.limits(per_day=100)
        claimed = shop.claim(["deliver"])

        shop.deliver(claimed)

        assert (shop.task(claimed.id).state, shop.delivery_state(delivery_id)) == ("done", "applied")
        assert sorted(set(shop.api.called)) == ["POST /stock/1", "POST /stock/2", "POST /stock/3"]
        assert shop.used_today() == len(shop.api.called)


class TestABudgetedDeliveryThroughTheApprovalGate:
    """The gate's reading of the destination counts too, and a wait in the middle of it ends as a block's does."""

    def test_reaching_its_limit_while_it_reads_it_waits_spending_no_try_and_sends_the_rest_once_woken(self, shop: Shop):
        shop.limits(per_day=100)
        shop.used(99)  # one call left today: the second record's level is not read
        delivery_id = shop.seal("counts", "shelf", [{"id": 1, "count": 12}, {"id": 2, "count": 90}])
        claimed = shop.claim(["deliver"])

        shop.deliver(claimed)

        task = shop.task(claimed.id)
        assert (task.state, task.waits_for_budget, task.tries_spent) == ("waiting", "shop-api", 0)
        assert (shop.delivery_state(delivery_id), shop.api.called) == ("waiting", ["GET /stock/1"])
        shop.next_day()
        shop.deliver(shop.claim(["deliver"]))
        assert shop.delivery_state(delivery_id) == "applied"
        assert [each for each in shop.api.called if each.startswith("POST")] == ["POST /stock/1"]  # 2 waits: 10 to 90

    def test_its_reading_and_its_writes_are_all_counted(self, shop: Shop):
        shop.limits(per_day=100)
        delivery_id = shop.seal("counts", "shelf", [{"id": 1, "count": 12}])

        shop.deliver(shop.claim(["deliver"]))

        assert (shop.delivery_state(delivery_id), shop.used_today()) == ("applied", len(shop.api.called))
