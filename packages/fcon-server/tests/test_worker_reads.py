"""A read task run by a worker (running-work, "Running a read"; design decision 7).

The task's partition gives the dataset and its slice; the read is started on it, the host's
blocks are written each in a transaction fenced by the task's token, and the task ends done with
the read's counts, or as its error says. The package's code runs in a real host; every test
starts with no other tenant's task queued (`empty_queue`).
"""

import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from fcon_server.catalog import operator_settings
from fcon_server.data.blocks import decode_records
from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.data.reading import Read, ReadSettings, clean_up_in, park_read, start_read
from fcon_server.data.sealing import seal_in
from fcon_server.data.versions import Dataset, ReadInProgressError
from fcon_server.data.versions import Way as ReadWay
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.engine.triggers import Trigger
from fcon_server.hosting.session import ReadEnding
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CATALOG_DEFINITION, OPERATOR_SETTING, PACKAGE_VERSION
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.definitions import partition_of
from fcon_server.worker.hosts import Host, HostedCode, start_host
from fcon_server.worker.reads import INCOMPLETE, READ_GOES_ON, READ_OVER_TIME, RunningTask, partition_of_task, run_read

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

DATASETS = """
from datetime import timedelta

import fcon_sdk as fc
from fcon_sdk.testing import FetchingMemorySource, MemoryDestination, MemorySource

orders = fc.Dataset(
    "orders",
    source=MemorySource([{"id": 1}, {"id": 2}, {"id": 3}], key="id", block_size=1),
    key="id",
    change=fc.Full(),
)
flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])


class Raising(MemorySource):
    # A source whose read raises the error it was given, after one block.

    def __init__(self, error):
        super().__init__([{"id": 1}], key="id")
        self.error = error

    def read(self, ctx, pos, partition=None):
        yield fc.Block([{"id": 1}], cursor={"offset": 1})
        raise self.error


busy = fc.Dataset("busy", source=Raising(fc.Retry(reason="the shop is busy")), key="id", change=fc.Full())
busy_flow = fc.Flow("busy-copy", busy, to=[MemoryDestination("busy-copy-destination")])
refused = fc.Dataset("refused", source=Raising(fc.Fail("the sign-in was refused")), key="id", change=fc.Full())
refused_flow = fc.Flow("refused-copy", refused, to=[MemoryDestination("refused-copy-destination")])


class Chatty(MemorySource):
    # A source that logs a line as it reads.

    def read(self, ctx, pos, partition=None):
        ctx.log.info("reading %d records", len(self.records))
        yield from super().read(ctx, pos, partition)


chatty = fc.Dataset("chatty", source=Chatty([{"id": 1}], key="id"), key="id", change=fc.Full())
chatty_flow = fc.Flow("chatty-copy", chatty, to=[MemoryDestination("chatty-copy-destination")])


class Crashing(MemorySource):
    # A source that ends its whole process after one block.

    def read(self, ctx, pos, partition=None):
        import os

        yield fc.Block([{"id": 1}], cursor={"offset": 1})
        os._exit(70)


crashing = fc.Dataset("crashing", source=Crashing([{"id": 1}, {"id": 2}], key="id", block_size=1), key="id", change=fc.Full())
crashing_flow = fc.Flow("crashing-copy", crashing, to=[MemoryDestination("crashing-copy-destination")])


class Hanging(MemorySource):
    # A source that gives its blocks, then hangs before its last.

    def read(self, ctx, pos, partition=None):
        import time

        for block in super().read(ctx, pos, partition):
            if block.last:
                while True:
                    time.sleep(1)
            yield block


hanging = fc.Dataset("hanging", source=Hanging([], key="id"), key="id", change=fc.Full())
hanging_flow = fc.Flow("hanging-copy", hanging, to=[MemoryDestination("hanging-copy-destination")])
moving = fc.Dataset("moving", source=Hanging([{"id": 1}, {"id": 2}], key="id", block_size=1), key="id", change=fc.Full())
moving_flow = fc.Flow("moving-copy", moving, to=[MemoryDestination("moving-copy-destination")])
long = fc.Dataset(
    "long", source=Hanging([{"id": 1, "at": 1}, {"id": 2, "at": 2}], key="id", block_size=1), key="id", change=fc.Cursor("at")
)
long_flow = fc.Flow("long-copy", long, to=[MemoryDestination("long-copy-destination")])
changes = fc.Dataset(
    "changes", source=MemorySource([{"id": 1, "at": 1}, {"id": 2, "at": 2}], key="id"), key="id", change=fc.Cursor("at")
)
changes_flow = fc.Flow("changes-copy", changes, to=[MemoryDestination("changes-copy-destination")])
notes = fc.Dataset("notes", source=MemorySource([], key="id"), key="id", change=fc.Full())  # no route: sealing it adds no task
named = fc.Dataset("named", source=MemorySource([{"id": 1}], key="id"), key="id", change=fc.Full())
named_flow = fc.Flow("named-copy", named, to=[MemoryDestination("named-copy-destination")])


@named.transform
def with_its_orders_note(change, ctx):
    # Each record gets its note, looked up in the package's dataset "notes".
    note = ctx.lookup("notes").get(change.key)
    return fc.SourceChange(change.key, {**change.record, "note": note["note"]})


class Listing(MemorySource):
    # Pushed records whose source can also list them all; it is never read.

    def read(self, ctx, pos, partition=None):
        raise AssertionError("a listing read never reads")

    def list_all(self, ctx):
        yield fc.Block(list(self.records.values()), last=True)


class Stamped(MemorySource):
    # A source of one record saying where its read was handed to start, which it leaves at 10:00.

    def read(self, ctx, pos, partition=None):
        yield fc.Block([{"id": 1, "read_from": pos}], cursor="2026-12-22T10:00:00+00:00", last=True)


stamped = fc.Dataset(
    "stamped", source=Stamped([], key="id"), key="id", change=fc.Cursor("read_from", overlap=timedelta(hours=1))
)
stamped_flow = fc.Flow("stamped-copy", stamped, to=[MemoryDestination("stamped-copy-destination")])


class Quiet(MemorySource):
    # A source read up to 10:00 once, with nothing new since: it gives back the position it was handed.

    def read(self, ctx, pos, partition=None):
        yield fc.Block(cursor=pos or "2026-12-22T10:00:00+00:00", last=True)


quiet = fc.Dataset("quiet", source=Quiet([], key="id"), key="id", change=fc.Cursor("at", overlap=timedelta(hours=1)))
quiet_flow = fc.Flow("quiet-copy", quiet, to=[MemoryDestination("quiet-copy-destination")])


class Closing(MemorySource):
    # A source with nothing new that says the day of 18 Oct 2026 is closed.

    def read(self, ctx, pos, partition=None):
        from datetime import UTC, datetime

        yield fc.Block(last=True, closed_through=datetime(2026, 10, 19, tzinfo=UTC))


closing = fc.Dataset("closing", source=Closing([], key="id"), key="id", change=fc.Cursor("at"))
closing_flow = fc.Flow("closing-copy", closing, to=[MemoryDestination("closing-copy-destination")])

listed = fc.Dataset(
    "listed", source=Listing([{"id": 1}, {"id": 2}], key="id"), key="id", change=fc.Events(), partition=fc.ByKeyHash(1)
)
listed_flow = fc.Flow("listed-copy", listed, to=[MemoryDestination("listed-copy-destination")], schedule="0 2 * * *")


class Fetching(Listing):
    # Pushed records whose source can list them all and fetch them by key.

    def fetch(self, ctx, keys):
        yield fc.Block(last=True)


fetched = fc.Dataset(
    "fetched", source=Fetching([{"id": 1}], key="id"), key="id", change=fc.Events(), partition=fc.ByKeyHash(1)
)
fetched_flow = fc.Flow("fetched-copy", fetched, to=[MemoryDestination("fetched-copy-destination")], schedule="0 2 * * *")


class Shops(FetchingMemorySource):
    # Orders of two shops, read from a cursor, listed whole (its list's own page cursor) and fetched by key.

    def list_all(self, ctx):
        yield fc.Block(list(self.records.values()), cursor="page-2", last=True)


shops = fc.Dataset(
    "shops",
    source=Shops([{"id": 1, "shop": 1, "at": 1}, {"id": 2, "shop": 2, "at": 2}], key="id"),
    key="id",
    change=fc.Cursor("at"),
    partition=fc.ByKeyHash(4),
    compare=fc.Compare("0 2 * * *"),
)
shops_flow = fc.Flow("shops-copy", shops, to=[MemoryDestination("shops-copy-destination")])


class Stale(FetchingMemorySource):
    # Orders listed or polled with a stale word that order 1, which it still has, was deleted; fetched by key.

    def read(self, ctx, pos, partition=None):
        yield fc.Block([self.records["2"]], cursor={"offset": 2}, deletes=[fc.Deleted("1")], last=True)

    def list_all(self, ctx):
        yield fc.Block([self.records["2"]], deletes=[fc.Deleted("1")], last=True)


STALE = [{"id": 1, "shop": 1, "at": 1}, {"id": 2, "shop": 1, "at": 2}]
stale = fc.Dataset("stale", source=Stale(STALE, key="id"), key="id", change=fc.Cursor("at"), compare=fc.Compare("0 2 * * *"))
stale_flow = fc.Flow("stale-copy", stale, to=[MemoryDestination("stale-copy-destination")])
parted = fc.Dataset(
    "parted",
    source=Stale(STALE, key="id"),
    key="id",
    change=fc.Cursor("at"),
    partition=fc.ByKeyHash(4),
    compare=fc.Compare("0 2 * * *"),
)
parted_flow = fc.Flow("parted-copy", parted, to=[MemoryDestination("parted-copy-destination")])


class Dropping(MemorySource):
    # A poll whose block says order 2 was deleted, and brings nothing else.

    def read(self, ctx, pos, partition=None):
        yield fc.Block([], cursor={"offset": 1}, deletes=[fc.Deleted("2")], last=True)


dropping = fc.Dataset("dropping", source=Dropping([], key="id"), key="id", change=fc.Cursor("at"), partition=fc.ByKeyHash(4))
dropping_flow = fc.Flow("dropping-copy", dropping, to=[MemoryDestination("dropping-copy-destination")])
"""


@dataclass(frozen=True)
class Ended:
    state: str
    records_read: int | None


@dataclass(frozen=True)
class Data:
    data: bytes


@pytest.fixture
def recorded(record_package: Callable[[str], HostedCode]) -> HostedCode:
    """A package of a name of its own, its code written from `DATASETS`, recorded at version 1.0."""
    return record_package(DATASETS)


def claimed_read(
    store: Store,
    tenant: Context,
    package: str,
    dataset: str = "orders",
    *,
    with_seal: bool = False,
    scheme: str = "",
    values: dict[str, object] | None = None,
    trigger: Trigger = "poll",
) -> ClaimedTask:
    """A run of the dataset's flow with a read of the whole dataset, or its slice of `values`, on version 1.0, claimed.

    `with_seal` adds the run's seal task too, so the run stays open once its read is done; `trigger`
    is what started the read, a comparison's lists every record.
    """
    with store.transaction(tenant) as tx:
        flow_id = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{dataset}-copy"})
        dataset_id = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{dataset}"})
        assert flow_id is not None and dataset_id is not None
        partition = ensure_partition(tx, dataset_id.id, parse_scheme(scheme), values or {})
        run_id = add_run(tx, NewRun(flow_id=flow_id.id, started_by="backfill"))
        assert run_id is not None
        start_run(tx, run_id)
        add_task(tx, NewTask("read", flow_id.id, "1.0", run_id=run_id, partition_id=partition.id, trigger=trigger))
        if with_seal:
            add_task(tx, NewTask("seal", flow_id.id, "1.0", run_id=run_id, partition_id=partition.id))
        claimed = claim(tx, default_settings())
    assert claimed is not None
    return claimed


def claim_again(store: Store, tenant: Context, claimed: ClaimedTask) -> ClaimedTask:
    """The task, tried again later, claimed again now."""
    with store.transaction(tenant) as tx:
        tx.execute(
            "UPDATE fcon.task SET not_before = statement_timestamp() WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": claimed.id},
        )
        again = claim(tx, default_settings())
    assert again is not None and again.id == claimed.id
    return again


@dataclass(frozen=True)
class Id:
    id: UUID


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_ENDED = "SELECT state, records_read FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
_OPEN_RECORDS = """
    SELECT block.data FROM fcon.record_block AS block
    JOIN fcon.version AS version ON version.tenant_id = block.tenant_id AND version.id = block.version_id
    WHERE block.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s AND version.dataset_id = %(dataset_id)s
        AND version.state = 'open' AND block.kind = 'records'
"""


@pytest.fixture
def host(recorded: HostedCode) -> Iterator[Host]:
    """A host of the recorded package's code, stopped after the test."""
    started = start_host(recorded)
    yield started
    started.close()


def stored_ids(store: Store, tenant: Context, package: str, dataset: str = "orders") -> list[object]:
    """The ids of the records in the open versions of the package's dataset, read and not yet sealed."""
    with store.transaction(tenant) as tx:
        dataset_id = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{dataset}"})
        assert dataset_id is not None
        blocks = tx.fetch_all(Data, _OPEN_RECORDS, {"dataset_id": dataset_id.id})
    return sorted(record.fields["id"] for block in blocks for record in decode_records(block.data))


def test_a_read_writes_the_hosts_blocks_and_ends_done_with_its_count(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    claimed = claimed_read(store, tenant, recorded.hosted.package)

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
    assert ended == Ended("done", 3)
    assert stored_ids(store, tenant, recorded.hosted.package) == [1, 2, 3]


def test_once_sealed_the_next_changes_read_is_handed_where_the_last_one_stopped(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    claimed = claimed_read(store, tenant, recorded.hosted.package, "changes")
    assert partition_of_task(store, tenant, claimed).position is None
    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{recorded.hosted.package}.changes"})
        assert dataset is not None
        seal_in(tx, Dataset(dataset.id, "id"), claimed.id)

    assert partition_of_task(store, tenant, claimed).position == {"offset": 2}


def read_and_seal(store: Store, tenant: Context, recorded: HostedCode, host: Host, dataset: str) -> list[object]:
    """Reads the dataset once by a task and seals it: where its records say the read was handed to start."""
    package = recorded.hosted.package
    claimed = claimed_read(store, tenant, package, dataset)
    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{dataset}"})
        assert found is not None
        blocks = tx.fetch_all(Data, _OPEN_RECORDS, {"dataset_id": found.id})
        seal_in(tx, Dataset(found.id, "id"), claimed.id)
        tx.execute("DELETE FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'deliver'", {})  # none runs here
    return [record.fields["read_from"] for block in blocks for record in decode_records(block.data)]


def test_a_changes_read_starts_the_look_back_in_force_before_where_the_last_one_stopped(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    assert read_and_seal(store, tenant, recorded, host, "stamped") == [None]
    assert read_and_seal(store, tenant, recorded, host, "stamped") == ["2026-12-22T09:00:00+00:00"]  # the code's 1 h

    operator = Caller(tenant, Role.OPERATOR)
    name = f"{recorded.hosted.package}.stamped"
    operator_settings.set_setting(store, operator, name, "look-back", "3h", protected=False)

    assert read_and_seal(store, tenant, recorded, host, "stamped") == ["2026-12-22T07:00:00+00:00"]


def test_reads_that_find_nothing_never_move_the_position_back_by_the_look_back(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    for _ in range(3):
        read_and_seal(store, tenant, recorded, host, "quiet")

    claimed = claimed_read(store, tenant, recorded.hosted.package, "quiet")
    assert partition_of_task(store, tenant, claimed).position == "2026-12-22T10:00:00+00:00"


@dataclass(frozen=True)
class Closure:
    closed_through: datetime


def test_an_empty_changes_read_closing_a_day_closes_its_dataset_when_its_seal_task_seals_it(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    package = recorded.hosted.package
    claimed = claimed_read(store, tenant, package, "closing")
    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.closing"})
        assert dataset is not None
        seal_in(tx, Dataset(dataset.id, "id"), claimed.id)
        found = tx.fetch_one(
            Closure,
            "SELECT closed_through FROM fcon.dataset_closure WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s",
            {"id": dataset.id},
        )
    assert found == Closure(datetime(2026, 10, 19, tzinfo=UTC))


@dataclass(frozen=True)
class VersionKind:
    kind: str


def test_a_comparison_read_cleans_up_a_read_left_open_by_a_failed_event_seal_and_reads(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    package = recorded.hosted.package
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.listed-copy"})
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.listed"})
        assert flow is not None and dataset is not None
        bucket = ensure_partition(tx, dataset.id, parse_scheme("bucket:1"), {"bucket": 0})
        run_id = add_run(tx, NewRun(flow_id=flow.id, started_by="backfill"))
        seal = NewTask("seal", flow.id, "1.0", run_id=run_id, partition_id=bucket.id, is_hosted=True)
        seal_id = add_task(tx, seal)
    assert seal_id is not None
    force_task(tenant, seal_id, state="failed")  # its worker crashed for the third time, its read open
    start_read(store, tenant, Dataset(dataset.id, "id"), read_id=seal_id).open_changes({"bucket": 0})
    claimed = claimed_read(
        store, tenant, package, "listed", scheme="bucket:1", values={"bucket": 0}, trigger="comparison"
    )

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
    assert ended == Ended("done", 2)


def fetch_of_an_event_seal_then_no_events(
    store: Store,
    tenant: Context,
    force_task: Callable[..., None],
    package: str,
    name: str = "stale",
    values: dict[str, object] | None = None,
    *,
    is_running: bool = False,
    way: ReadWay = "fetch",
) -> None:
    """An event seal's fetch open on the slice of `values` of the dataset `name`; then a deployment took its compare= away.

    The seal was cancelled, its worker dead, for a later seal; or, `is_running`, a fetch that goes on. With
    `way` "read", the seal of a dataset fed by events that can't fetch, a deployment since made a poll.
    """
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{name}-copy"})
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{name}"})
        assert flow is not None and dataset is not None
        scheme = parse_scheme("bucket:4" if values else "")  # the dataset "parted" is split by its key's hash
        held = ensure_partition(tx, dataset.id, scheme, values or {})
        run_id = add_run(tx, NewRun(flow_id=flow.id, started_by="backfill"))
        seal_id = add_task(tx, NewTask("seal", flow.id, "1.0", run_id=run_id, partition_id=held.id, is_hosted=True))
    assert seal_id is not None
    force_task(tenant, seal_id, state="cancelled")
    read_id = new_id() if is_running else seal_id  # a read of no task is never taken as left open
    fetch = start_read(store, tenant, Dataset(dataset.id, "id", scheme, is_pushed=True), read_id=read_id, way=way)
    fetch.open_changes(values or {})
    with store.transaction(tenant) as tx:
        tx.execute(
            "UPDATE fcon.catalog_definition SET definition = definition - 'event_kind' - 'compare'"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s",
            {"id": dataset.id},
        )


@dataclass(frozen=True)
class Tried:
    state: str
    tries_spent: int


_TRIED = "SELECT state, tries_spent FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def tried(store: Store, tenant: Context, task_id: UUID) -> Tried | None:
    with store.transaction(tenant) as tx:
        return tx.fetch_one(Tried, _TRIED, {"id": task_id})


def test_a_poll_cleans_up_a_fetch_left_open_by_a_cancelled_event_seal_once_the_dataset_takes_no_events(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    """Else, with no fetch to come, every poll would wait for that read for good (#207, convention 19)."""
    package = recorded.hosted.package
    fetch_of_an_event_seal_then_no_events(store, tenant, force_task, package)
    claimed = claimed_read(store, tenant, package, "stale")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    assert tried(store, tenant, claimed.id) == Tried("done", 0)


def test_a_poll_through_the_whole_slice_cleans_up_a_fetch_left_open_in_a_slice_it_meets(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    """The slice it opens as its records come is cleaned up as the slices it opened first (#207 round 5)."""
    package = recorded.hosted.package
    fetch_of_an_event_seal_then_no_events(store, tenant, force_task, package, "parted", {"bucket": 2})
    claimed = claimed_read(store, tenant, package, "parted", scheme="bucket:4")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    assert tried(store, tenant, claimed.id) == Tried("done", 0)


def test_a_poll_through_the_whole_slice_cleans_up_a_read_of_its_own_way_left_open_in_a_slice_it_meets(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    """Met mid-read, the orphan is cleaned up and the next try reads: else every try would meet it (convention 19)."""
    package = recorded.hosted.package
    fetch_of_an_event_seal_then_no_events(store, tenant, force_task, package, "parted", {"bucket": 2}, way="read")
    claimed = claimed_read(store, tenant, package, "parted", scheme="bucket:4")
    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)  # meets it, cleans it up
    again = claim_again(store, tenant, claimed)

    run_read(store, tenant, RunningTask(again, default_settings()), host, recorded)

    assert tried(store, tenant, claimed.id) == Tried("done", 0)


def order_2_kept_in_bucket_2(store: Store, tenant: Context, package: str) -> None:
    """The hub holds order 2 of the dataset "dropping", present, in bucket 2, its delivery no part of the test."""
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.dropping"})
    assert found is not None
    kept = start_read(store, tenant, Dataset(found.id, "id", parse_scheme("bucket:4")))
    kept.add([{"id": 2, "at": 1}])
    kept.seal()
    with store.transaction(tenant) as tx:
        tx.execute("DELETE FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'deliver'", {})


def test_a_poll_whose_block_deletes_a_record_cleans_up_a_read_of_its_own_way_left_open_in_the_records_slice(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    """A delete opens the slice its record is in, as a record does: the orphan there is cleaned up the same way."""
    package = recorded.hosted.package
    order_2_kept_in_bucket_2(store, tenant, package)
    fetch_of_an_event_seal_then_no_events(store, tenant, force_task, package, "dropping", {"bucket": 2}, way="read")
    claimed = claimed_read(store, tenant, package, "dropping", scheme="bucket:4")
    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)  # meets it, cleans it up
    again = claim_again(store, tenant, claimed)

    run_read(store, tenant, RunningTask(again, default_settings()), host, recorded)

    assert tried(store, tenant, claimed.id) == Tried("done", 0)


def test_a_poll_whose_block_deletes_a_record_cleans_up_a_fetch_left_open_in_the_records_slice(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    """A delete's slice is checked for a read of another way as a record's is: an orphan there is cleaned up, once."""
    package = recorded.hosted.package
    order_2_kept_in_bucket_2(store, tenant, package)
    fetch_of_an_event_seal_then_no_events(store, tenant, force_task, package, "dropping", {"bucket": 2})
    claimed = claimed_read(store, tenant, package, "dropping", scheme="bucket:4")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    assert (tried(store, tenant, claimed.id), open_ways(store, tenant, claimed.id)) == (Tried("done", 0), [])


def test_a_poll_whose_block_deletes_a_record_in_a_slice_a_fetch_holds_spends_a_try(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    """The two take turns around a deployment, as for a record; one that never clears ends in a lasting failure."""
    package = recorded.hosted.package
    order_2_kept_in_bucket_2(store, tenant, package)
    fetch_of_an_event_seal_then_no_events(
        store, tenant, force_task, package, "dropping", {"bucket": 2}, is_running=True
    )
    claimed = claimed_read(store, tenant, package, "dropping", scheme="bucket:4")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    assert tried(store, tenant, claimed.id) == Tried("queued", 1)


@dataclass(frozen=True)
class OpenWay:
    way: str


def open_ways(store: Store, tenant: Context, read_id: UUID) -> list[OpenWay]:
    """The ways of the versions still open beside the read's own, in the dataset it read."""
    with store.transaction(tenant) as tx:
        return tx.fetch_all(
            OpenWay,
            "SELECT o.way FROM fcon.version o WHERE o.tenant_id = %(tenant_id)s AND o.state = 'open'"
            " AND o.read_id <> %(id)s AND o.dataset_id IN (SELECT v.dataset_id FROM fcon.version v"
            " WHERE v.tenant_id = %(tenant_id)s AND v.read_id = %(id)s)",
            {"id": read_id},
        )


def test_a_poll_resumed_after_waiting_for_its_budget_still_cleans_up_a_fetch_left_open_in_a_slice_it_meets(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    """The resumed read frees an orphan as a new one does, or it would spend a try on it each time it resumes."""
    package = recorded.hosted.package
    fetch_of_an_event_seal_then_no_events(store, tenant, force_task, package, "parted", {"bucket": 2})
    claimed = claimed_read(store, tenant, package, "parted", scheme="bucket:4")
    with store.transaction(tenant) as tx:
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.parted"})
    assert dataset is not None
    start_read(store, tenant, Dataset(dataset.id, "id", parse_scheme("bucket:4")), read_id=claimed.id).open_changes({})
    with store.transaction(tenant) as tx:
        park_read(tx, claimed.id)  # it waited for its budget before meeting the slice

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    assert tried(store, tenant, claimed.id) == Tried("done", 0)


def test_a_poll_meeting_a_read_of_another_way_spends_a_try_so_it_fails_at_last_if_that_one_never_ends(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    """Around a deployment only, two ways take turns; one that never clears ends in a lasting failure (convention 19)."""
    package = recorded.hosted.package
    fetch_of_an_event_seal_then_no_events(store, tenant, force_task, package, "parted", {"bucket": 2}, is_running=True)
    claimed = claimed_read(store, tenant, package, "parted", scheme="bucket:4")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    assert tried(store, tenant, claimed.id) == Tried("queued", 1)


@dataclass(frozen=True)
class OpenVersion:
    id: UUID


def test_a_worker_that_lost_its_lease_steps_back_cleaning_up_only_the_versions_it_opened(
    store: Store, tenant: Context, recorded: HostedCode, force_task: Callable[..., None]
):
    """Its task's replacement holds the read now: its versions, under the same read id, are left (#207 round 9)."""
    package = recorded.hosted.package
    fetch_of_an_event_seal_then_no_events(store, tenant, force_task, package, "parted", {"bucket": 1}, is_running=True)
    with store.transaction(tenant) as tx:
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.parted"})
    assert dataset is not None
    parted = Dataset(dataset.id, "id", parse_scheme("bucket:4"))
    read_id = new_id()
    stale = start_read(store, tenant, parted, read_id=read_id)
    stale.open_changes({"bucket": 2})
    with store.transaction(tenant) as tx:  # its lease ran out: the replacement cleans up and opens its own
        clean_up_in(tx, read_id)
    replacement = start_read(store, tenant, parted, read_id=read_id)
    replacement.open_changes({"bucket": 2})
    with store.transaction(tenant) as tx:
        kept = tx.fetch_all(
            OpenVersion,
            "SELECT id FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(id)s AND state = 'open'",
            {"id": read_id},
        )

    with pytest.raises(ReadInProgressError):  # the stale worker meets the other way, and steps back
        stale.open_changes({"bucket": 1})

    with store.transaction(tenant) as tx:
        still = tx.fetch_all(
            OpenVersion,
            "SELECT id FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(id)s AND state = 'open'",
            {"id": read_id},
        )
    assert (len(kept), still) == (1, kept)


def test_a_read_of_a_pushed_dataset_lists_every_record_as_a_complete_read(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    package = recorded.hosted.package
    claimed = claimed_read(
        store, tenant, package, "listed", scheme="bucket:1", values={"bucket": 0}, trigger="comparison"
    )

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
        kinds = tx.fetch_all(
            VersionKind,
            "SELECT kind FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(id)s",
            {"id": claimed.id},
        )
    assert (ended, kinds) == (Ended("done", 2), [VersionKind("complete")])
    assert stored_ids(store, tenant, package, "listed") == [1, 2]


@dataclass(frozen=True)
class SliceVersion:
    values: dict[str, object]
    kind: str
    records_read: int
    position: object


_SLICE_VERSIONS = """
    SELECT partition."values", version.kind, version.records_read, version.position FROM fcon.version AS version
    JOIN fcon.partition AS partition ON partition.tenant_id = version.tenant_id AND partition.id = version.partition_id
    WHERE version.tenant_id = %(tenant_id)s AND partition.tenant_id = %(tenant_id)s AND version.read_id = %(id)s
    ORDER BY partition."values" ->> 'shop' NULLS FIRST, partition."values" ->> 'bucket' NULLS FIRST
"""


def slice_versions(store: Store, tenant: Context, claimed: ClaimedTask) -> list[SliceVersion]:
    """The read's versions, each with its slice's values, the whole slice first."""
    with store.transaction(tenant) as tx:
        return tx.fetch_all(SliceVersion, _SLICE_VERSIONS, {"id": claimed.id})


def test_a_comparison_of_a_pushed_dataset_through_its_whole_slice_lists_once_complete_over_every_bucket(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    """One read, not one per bucket (several-triggers, design decision 3)."""
    package = recorded.hosted.package
    claimed = claimed_read(store, tenant, package, "listed", scheme="bucket:1", trigger="comparison")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    assert [(each.values, each.kind, each.records_read) for each in slice_versions(store, tenant, claimed)] == [
        ({}, "complete", 0),
        ({"bucket": 0}, "complete", 2),
    ]


def seal_shops(store: Store, tenant: Context, package: str, claimed: ClaimedTask) -> None:
    """Seals the read of the dataset "shops" in every slice it opened."""
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.shops"})
        assert found is not None
        seal_in(tx, Dataset(found.id, "id", parse_scheme("bucket:4"), is_pushed=True), claimed.id)


@dataclass(frozen=True)
class Kept:
    key: str
    is_present: bool
    values: dict[str, object]


_KEPT = """
    SELECT state.key, state.is_present, partition."values" FROM fcon.record_state AS state
    JOIN fcon.partition AS partition ON partition.tenant_id = state.tenant_id AND partition.id = state.partition_id
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = state.tenant_id AND dataset.id = state.dataset_id
    WHERE state.tenant_id = %(tenant_id)s AND partition.tenant_id = %(tenant_id)s AND dataset.tenant_id = %(tenant_id)s
        AND dataset.name = %(name)s
    ORDER BY state.key
"""


def kept_shops(store: Store, tenant: Context, package: str) -> list[Kept]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(Kept, _KEPT, {"name": f"{package}.shops"})


def test_a_poll_of_a_dataset_split_by_its_keys_hash_reads_once_into_each_bucket_keeping_its_position_whole(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    package = recorded.hosted.package
    claimed = claimed_read(store, tenant, package, "shops", scheme="bucket:4")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)
    seal_shops(store, tenant, package, claimed)

    assert kept_shops(store, tenant, package) == [Kept("1", True, {"bucket": 1}), Kept("2", True, {"bucket": 2})]
    assert partition_of_task(store, tenant, claimed).position == {"offset": 2}


def test_a_comparison_sealed_after_a_poll_keeps_the_polls_position(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    """A comparison's list cursor is its own: the whole slice keeps the poll's position (ADR 0061 point 1)."""
    package = recorded.hosted.package
    poll = claimed_read(store, tenant, package, "shops", scheme="bucket:4")
    run_read(store, tenant, RunningTask(poll, default_settings()), host, recorded)
    seal_shops(store, tenant, package, poll)
    with store.transaction(tenant) as tx:  # no delivery runs here
        tx.execute("DELETE FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'deliver'", {})
    comparison = claimed_read(store, tenant, package, "shops", scheme="bucket:4", trigger="comparison")

    run_read(store, tenant, RunningTask(comparison, default_settings()), host, recorded)
    seal_shops(store, tenant, package, comparison)

    assert partition_of_task(store, tenant, comparison).position == {"offset": 2}


def test_a_comparison_over_every_slice_deletes_a_key_the_source_says_is_gone_and_fills_a_new_bucket(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    package = recorded.hosted.package
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.shops"})
    assert found is not None
    held = start_read(store, tenant, Dataset(found.id, "id", parse_scheme("bucket:4")), [{"bucket": 1}, {"bucket": 0}])
    held.add([{"id": 1, "shop": 1, "at": 1}, {"id": 9, "shop": 1, "at": 1}])  # 9: gone from the source since
    held.seal()
    with store.transaction(tenant) as tx:  # no delivery runs here
        tx.execute("DELETE FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'deliver'", {})
    claimed = claimed_read(store, tenant, package, "shops", scheme="bucket:4", trigger="comparison")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)
    seal_shops(store, tenant, package, claimed)

    assert kept_shops(store, tenant, package) == [
        Kept("1", True, {"bucket": 1}),
        Kept("2", True, {"bucket": 2}),
        Kept("9", False, {"bucket": 0}),
    ]


def poll_overtaken_by_a_fetch(
    store: Store, tenant: Context, package: str, monkeypatch: pytest.MonkeyPatch, *, then_plain: bool = False
) -> ClaimedTask:
    """A poll of "shops", its flow on, sealed partway at each block, overtaken by a fetch of order 1 answered after it asked.

    The fetch asked before the poll and answered after it, with other content: the poll's seal
    can't tell which copy is newer (newest-version-wins, decision 4). `then_plain`: a deployment
    then took the dataset's comparison away, so the definition in force takes no events.
    """
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.shops"})
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.shops-copy"})
        assert flow is not None
        tx.insert(OPERATOR_SETTING, {"entry_id": flow.id, "setting": "on", "value": "on"})
    assert found is not None
    fetch = start_read(store, tenant, Dataset(found.id, "id", parse_scheme("bucket:4"), is_pushed=True), way="fetch")

    def started(*args: Any, **kwargs: Any) -> Read:
        read = start_read(*args, **kwargs, settings=ReadSettings(seal_every=1))
        fetch.add([{"id": 1, "shop": 1, "at": 0}])
        fetch.seal()
        if then_plain:
            with store.transaction(tenant) as tx:
                tx.execute(
                    "UPDATE fcon.catalog_definition SET definition = definition - 'event_kind' - 'compare'"
                    " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s",
                    {"id": found.id},
                )
        return read

    monkeypatch.setattr("fcon_server.worker.reads.start_read", started)
    with store.transaction(tenant) as tx:  # the fetch's delivery runs not here
        tx.execute("DELETE FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'deliver'", {})
    return claimed_read(store, tenant, package, "shops", scheme="bucket:4")


def test_a_poll_sealed_partway_that_can_no_longer_ask_again_fails_keeping_its_position(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, monkeypatch: pytest.MonkeyPatch
):
    """Its next poll reads the record again; sealed, the update it left out would be passed for good (#207)."""
    package = recorded.hosted.package
    claimed = poll_overtaken_by_a_fetch(store, tenant, package, monkeypatch, then_plain=True)

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
    assert (ended is not None and ended.state, partition_of_task(store, tenant, claimed).position) == ("failed", None)


_ASKED_AGAIN = """
    SELECT key FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s AND kind = 'trigger'
"""


@dataclass(frozen=True)
class Key:
    key: str


def test_a_poll_sealed_partway_asks_again_for_a_record_it_was_not_sure_of(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, monkeypatch: pytest.MonkeyPatch
):
    """Else the poll's position moves past an update it left out, and nothing asks for it again."""
    package = recorded.hosted.package
    claimed = poll_overtaken_by_a_fetch(store, tenant, package, monkeypatch)

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        asked = tx.fetch_all(Key, _ASKED_AGAIN, {"id": partition_of(tx, claimed).dataset_id})
    assert asked == [Key("1")]


def test_a_poll_sealed_partway_that_asks_again_adds_the_slices_event_seal(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, monkeypatch: pytest.MonkeyPatch
):
    package = recorded.hosted.package
    claimed = poll_overtaken_by_a_fetch(store, tenant, package, monkeypatch)

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        seals = tx.fetch_all(Key, _EVENT_SEALS, {"id": partition_of(tx, claimed).dataset_id})
    assert seals == [Key('{"bucket": 1}')]  # order 1's own bucket, which its key decides


_EVENT_SEALS = """
    SELECT p."values"::text AS key FROM fcon.task t
    JOIN fcon.partition p ON p.tenant_id = t.tenant_id AND p.id = t.partition_id
    WHERE t.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s AND t.kind = 'seal' AND t.is_hosted
        AND p.dataset_id = %(id)s AND t.state = 'queued'
"""


@dataclass(frozen=True)
class Way:
    way: str


@pytest.mark.parametrize(("dataset", "way"), [("fetched", "comparison"), ("listed", "read")], ids=["fetch", "no-fetch"])
def test_a_comparison_takes_its_slice_by_its_own_way_only_where_its_dataset_fetches(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, dataset: str, way: str
):
    package = recorded.hosted.package
    claimed = claimed_read(
        store, tenant, package, dataset, scheme="bucket:1", values={"bucket": 0}, trigger="comparison"
    )

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        found = tx.fetch_all(
            Way, "SELECT way FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(id)s", {"id": claimed.id}
        )
    assert found == [Way(way)]


def test_a_comparison_whose_dataset_no_longer_takes_events_in_force_takes_turns_with_the_polls(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    """As a pushed dataset whose fetch was taken away: a deployment since took compare= out (convention 19)."""
    package = recorded.hosted.package
    with store.transaction(tenant) as tx:  # the definition in force no longer takes events by key
        tx.execute(
            "UPDATE fcon.catalog_definition SET definition = definition - 'event_kind' WHERE tenant_id = %(tenant_id)s"
            " AND entry_id = (SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s)",
            {"name": f"{package}.shops"},
        )
    claimed = claimed_read(store, tenant, package, "shops", scheme="bucket:4", trigger="comparison")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        found = tx.fetch_all(
            Way, "SELECT way FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(id)s", {"id": claimed.id}
        )
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
    assert (sorted({each.way for each in found}), ended is not None and ended.state) == (["read"], "done")


STALE_DATASETS = pytest.mark.parametrize(
    ("name", "scheme"), [("stale", ""), ("parted", "bucket:4")], ids=["unsplit", "split-read-whole"]
)


def stale_held(store: Store, tenant: Context, package: str, name: str = "stale", scheme: str = "") -> Dataset:
    """Order 1 of the dataset `name` split by `scheme`, held by the hub."""
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{name}"})
    assert found is not None
    dataset = Dataset(found.id, "id", parse_scheme(scheme), is_pushed=True)
    held = start_read(store, tenant, dataset)
    held.add([{"id": 1, "shop": 1, "at": 1}])
    held.seal()
    with store.transaction(tenant) as tx:  # no delivery runs here
        tx.execute("DELETE FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'deliver'", {})
    return dataset


def is_held(store: Store, tenant: Context, dataset: Dataset, key: str) -> bool:
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            Present,
            "SELECT is_present FROM fcon.record_state WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s"
            " AND key = %(key)s",
            {"id": dataset.id, "key": key},
        )
    return found is not None and found.is_present


@dataclass(frozen=True)
class Present:
    is_present: bool


@STALE_DATASETS
def test_a_comparison_whose_list_says_a_record_was_deleted_asks_the_source_for_it_first(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, name: str, scheme: str
):
    """Its source fetches, so only its fetch's clear "not there" deletes (convention 21); a split one reads it whole."""
    package = recorded.hosted.package
    dataset = stale_held(store, tenant, package, name, scheme)
    claimed = claimed_read(store, tenant, package, name, scheme=scheme, trigger="comparison")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)
    with store.transaction(tenant) as tx:
        seal_in(tx, dataset, claimed.id)
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})

    assert (is_held(store, tenant, dataset, "1"), ended is not None and ended.state) == (True, "done")


@STALE_DATASETS
def test_a_poll_whose_block_says_a_record_was_deleted_asks_the_source_for_it_again(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, name: str, scheme: str
):
    package = recorded.hosted.package
    dataset = stale_held(store, tenant, package, name, scheme)
    claimed = claimed_read(store, tenant, package, name, scheme=scheme)

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)
    with store.transaction(tenant) as tx:
        seal_in(tx, dataset, claimed.id)
        asked = tx.fetch_all(Key, _ASKED_AGAIN, {"id": dataset.id})

    assert (is_held(store, tenant, dataset, "1"), asked) == (True, [Key("1")])


def plain_version_before(store: Store, tenant: Context, package: str) -> UUID:
    """Version 0.9 of the package, recorded as if before 1.0: its datasets take no events by key (no pushes=, compare=).

    So a read of it reads as one planned before a deployment gave its dataset webhooks or a comparison.
    """
    with store.transaction(tenant) as tx:
        version_id = tx.insert(PACKAGE_VERSION, {"package": package, "version": "0.9", "checksum": "test"})["id"]
        for each in tx.fetch_all(Definition, _DEFINITIONS, {"package": package}):
            plain = {
                key: value for key, value in each.definition.items() if key not in ("event_kind", "pushes", "compare")
            }
            tx.insert(
                CATALOG_DEFINITION,
                {
                    "package_version_id": version_id,
                    "entry_id": each.entry_id,
                    "name": each.name,
                    "definition": Jsonb(plain),
                },
            )
    return cast(UUID, version_id)


@dataclass(frozen=True)
class Definition:
    entry_id: UUID
    name: str
    definition: dict[str, Any]
    package_version_id: UUID


_DEFINITIONS = """
    SELECT d.entry_id, d.name, d.definition, d.package_version_id FROM fcon.catalog_definition d
    JOIN fcon.package_version v ON v.tenant_id = d.tenant_id AND v.id = d.package_version_id
    WHERE d.tenant_id = %(tenant_id)s AND v.tenant_id = %(tenant_id)s AND v.package = %(package)s AND v.version = '1.0'
"""


def before_and_after(
    store: Store, tenant: Context, package: str, name: str = "stale", scheme: str = ""
) -> tuple[Dataset, Dataset]:
    """The dataset `name`, split by `scheme`, as version 0.9 defines it, taking no events by key, and as 1.0 does."""
    plain_id = plain_version_before(store, tenant, package)
    with store.transaction(tenant) as tx:
        found = next(
            each
            for each in tx.fetch_all(Definition, _DEFINITIONS, {"package": package})
            if each.name.endswith(f".{name}")
        )
    after = Dataset(
        found.entry_id, "id", parse_scheme(scheme), package_version_id=found.package_version_id, is_pushed=True
    )
    return replace(after, package_version_id=plain_id, is_pushed=False), after


def test_a_fetch_waits_for_a_read_open_of_a_version_whose_dataset_took_no_events_by_key(
    store: Store, tenant: Context, recorded: HostedCode
):
    """That read notes no tickets of what it found unchanged: an older fetched copy beside it could win (#207)."""
    before, after = before_and_after(store, tenant, recorded.hosted.package)
    start_read(store, tenant, before).open_changes({})
    fetch = start_read(store, tenant, after, way="fetch")

    with pytest.raises(ReadInProgressError):
        fetch.open_changes({})
    assert states_of(store, tenant, fetch.read_id) == ["cleaned_up"]


def test_a_read_of_a_version_whose_dataset_takes_no_events_by_key_waits_for_a_fetch_open(
    store: Store, tenant: Context, recorded: HostedCode
):
    before, after = before_and_after(store, tenant, recorded.hosted.package)
    start_read(store, tenant, after, way="fetch").open_changes({})
    poll = start_read(store, tenant, before)

    with pytest.raises(ReadInProgressError):
        poll.open_changes({})
    assert states_of(store, tenant, poll.read_id) == ["cleaned_up"]


def test_a_read_through_the_whole_slice_steps_back_from_a_slice_it_meets_a_fetch_in_once_its_version_takes_no_events(
    store: Store, tenant: Context, recorded: HostedCode
):
    """The slice it opens as its records come is checked as those it opened first (#207)."""
    before, after = before_and_after(store, tenant, recorded.hosted.package, "parted", "bucket:4")
    poll = start_read(store, tenant, before)
    poll.open_changes({})
    start_read(store, tenant, after, way="fetch").open_changes({"bucket": 1})

    with pytest.raises(ReadInProgressError):
        poll.add_block([{"id": 1, "shop": 1, "at": 1}])
    assert states_of(store, tenant, poll.read_id) == ["cleaned_up", "cleaned_up"]


def states_of(store: Store, tenant: Context, read_id: UUID) -> list[str]:
    with store.transaction(tenant) as tx:
        return [
            row.state
            for row in tx.fetch_all(
                VersionState,
                "SELECT state FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(id)s",
                {"id": read_id},
            )
        ]


@dataclass(frozen=True)
class VersionState:
    state: str


@dataclass(frozen=True)
class ReadVersion:
    read_id: UUID
    state: str


_VERSIONS_OF_DATASET = """
    SELECT version.read_id, version.state FROM fcon.version AS version
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = version.tenant_id AND dataset.id = version.dataset_id
    WHERE version.tenant_id = %(tenant_id)s AND dataset.tenant_id = %(tenant_id)s AND dataset.name = %(name)s
    ORDER BY version.created_at, version.id
"""


def test_a_read_cleans_up_what_its_tasks_earlier_attempt_left_open_and_reads_under_the_tasks_id(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    package = recorded.hosted.package
    claimed = claimed_read(store, tenant, package)
    with store.transaction(tenant) as tx:
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.orders"})
    assert dataset is not None
    start_read(store, tenant, Dataset(dataset.id, "id"), [{}], read_id=claimed.id)  # its attempt whose lease was lost

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
        versions = tx.fetch_all(ReadVersion, _VERSIONS_OF_DATASET, {"name": f"{package}.orders"})
    assert ended == Ended("done", 3)
    assert versions == [ReadVersion(claimed.id, "cleaned_up"), ReadVersion(claimed.id, "open")]


@pytest.mark.parametrize(("dataset", "state"), [("busy", "queued"), ("refused", "failed")])
def test_a_read_whose_source_fails_is_cleaned_up_and_tried_again_or_failed_as_classed(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, dataset: str, state: str
):
    claimed = claimed_read(store, tenant, recorded.hosted.package, dataset)

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
    assert ended == Ended(state, None)
    assert stored_ids(store, tenant, recorded.hosted.package, dataset) == []


def test_a_worker_that_lost_its_claim_writes_no_block(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    claimed = claimed_read(store, tenant, recorded.hosted.package)
    force_task(tenant, claimed.id, claim_token=new_id())  # another worker claimed it since

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
    assert ended == Ended("claimed", None)  # left for the sweeper
    assert stored_ids(store, tenant, recorded.hosted.package) == []


def test_what_the_connector_logs_goes_to_the_workers_log(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, caplog: pytest.LogCaptureFixture
):
    claimed = claimed_read(store, tenant, recorded.hosted.package, "chatty")
    caplog.set_level(logging.INFO, logger="fcon.hosting")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    assert "reading 1 records" in caplog.text


@dataclass(frozen=True)
class Attempt:
    outcome: str
    error_message: str | None


_ATTEMPTS = """
    SELECT outcome, error_message FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s
"""


def test_a_read_whose_host_crashes_is_cleaned_up_and_tried_again(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    dataset = "crashing"  # its source ends its process after one block
    claimed = claimed_read(store, tenant, recorded.hosted.package, dataset)

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
        attempts = tx.fetch_all(Attempt, _ATTEMPTS, {"id": claimed.id})
    assert ended == Ended("queued", None)
    assert attempts == [Attempt("retried", "its package crashed")]
    assert stored_ids(store, tenant, recorded.hosted.package, dataset) == []


def test_a_read_given_up_writes_nothing_when_its_host_is_killed(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    claimed = claimed_read(store, tenant, recorded.hosted.package, "crashing")
    given_up = threading.Event()
    given_up.set()  # the lease's renewals failed for 20 s, and the host was stopped

    run_read(store, tenant, RunningTask(claimed, default_settings(), given_up), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
        attempts = tx.fetch_all(Attempt, _ATTEMPTS, {"id": claimed.id})
    assert (ended, attempts) == (Ended("claimed", None), [])


def test_a_read_of_a_slice_being_read_already_is_tried_again_later(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    first = claimed_read(store, tenant, recorded.hosted.package, with_seal=True)
    run_read(
        store, tenant, RunningTask(first, default_settings()), host, recorded
    )  # done, its versions open until its run's seal
    second = claimed_read(store, tenant, recorded.hosted.package)

    run_read(store, tenant, RunningTask(second, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": second.id})
        [attempt] = tx.fetch_all(Attempt, _ATTEMPTS, {"id": second.id})
    assert ended == Ended("queued", None)
    assert attempt.outcome == "retried"
    assert attempt.error_message is not None and "is being read already" in attempt.error_message
    with store.transaction(tenant) as tx:
        tries = tx.fetch_one(
            Tries,
            "SELECT state, tries_spent FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": second.id},
        )
    assert tries == Tries("queued", 0)  # waiting for the other read spends no try


def test_a_read_waiting_for_a_read_open_past_its_time_limit_spends_a_try_naming_it(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    first = claimed_read(store, tenant, recorded.hosted.package, with_seal=True)
    run_read(store, tenant, RunningTask(first, default_settings()), host, recorded)  # its versions open
    second = claimed_read(store, tenant, recorded.hosted.package)

    # a time limit of nothing: the open read has held the slice longer than a read may run (#264)
    run_read(store, tenant, RunningTask(second, default_settings(), read_time_limit_s=0.0), host, recorded)

    with store.transaction(tenant) as tx:
        [attempt] = tx.fetch_all(Attempt, _ATTEMPTS, {"id": second.id})
        tries = tx.fetch_one(
            Tries,
            "SELECT state, tries_spent FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": second.id},
        )
    assert tries == Tries("queued", 1)
    assert attempt.error_message is not None and "cancel it if it is stuck" in attempt.error_message


def test_a_read_waiting_for_a_read_parked_for_its_budget_spends_no_try_however_long(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    first = claimed_read(store, tenant, recorded.hosted.package, with_seal=True)
    run_read(store, tenant, RunningTask(first, default_settings()), host, recorded)  # its versions open
    force_task(tenant, first.id, state="waiting", waiting_reason="budget")  # parked for its budget, its version kept
    second = claimed_read(store, tenant, recorded.hosted.package)

    run_read(store, tenant, RunningTask(second, default_settings(), read_time_limit_s=0.0), host, recorded)

    with store.transaction(tenant) as tx:
        tries = tx.fetch_one(
            Tries,
            "SELECT state, tries_spent FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": second.id},
        )
    assert tries == Tries("queued", 0)


def test_a_read_waiting_for_a_read_resumed_after_a_long_budget_wait_spends_no_try(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, database_url: str
):
    first = claimed_read(store, tenant, recorded.hosted.package, with_seal=True)
    run_read(store, tenant, RunningTask(first, default_settings()), host, recorded)  # its versions open
    with psycopg.connect(database_url) as connection:  # begun a day ago; its task claimed again just now
        connection.execute(
            "UPDATE fcon.version SET read_started_at = read_started_at - interval '1 day'"
            " WHERE tenant_id = %s AND read_id = %s",
            [tenant.tenant_id, first.id],
        )
        connection.execute(
            "UPDATE fcon.task SET updated_at = statement_timestamp() WHERE tenant_id = %s AND id = %s",
            [tenant.tenant_id, first.id],
        )
    second = claimed_read(store, tenant, recorded.hosted.package)

    run_read(store, tenant, RunningTask(second, default_settings(), read_time_limit_s=60.0), host, recorded)

    with store.transaction(tenant) as tx:
        tries = tx.fetch_one(
            Tries,
            "SELECT state, tries_spent FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": second.id},
        )
    assert tries == Tries("queued", 0)


def test_a_read_meeting_partway_a_slice_held_by_a_read_open_too_long_spends_a_try(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, monkeypatch: pytest.MonkeyPatch
):
    other = Dataset(id=new_id(), key_field="order_id")
    start_read(store, tenant, other, slices=[{}])  # another read, of no task, holds the slice it meets
    with store.transaction(tenant) as tx:
        held = tx.fetch_one(
            OpenVersion,
            "SELECT id FROM fcon.version WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s",
            {"id": other.id},
        )
    assert held is not None
    met = ReadInProgressError("All", held.id)
    said = f"another read holds a slice of the dataset: {met}"

    def meets_it(*args: object, **kwargs: object) -> ReadEnding:
        """The session's read, which met the held slice partway."""
        return ReadEnding("passing", reason=said, spends_try=False, held_by=met)

    monkeypatch.setattr("fcon_server.hosting.session.run_read", meets_it)
    claimed = claimed_read(store, tenant, recorded.hosted.package)

    run_read(store, tenant, RunningTask(claimed, default_settings(), read_time_limit_s=0.0), host, recorded)

    with store.transaction(tenant) as tx:
        tries = tx.fetch_one(
            Tries,
            "SELECT state, tries_spent FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": claimed.id},
        )
        [attempt] = tx.fetch_all(Attempt, _ATTEMPTS, {"id": claimed.id})
    assert tries == Tries("queued", 1)
    assert attempt.error_message is not None and "cancel it if it is stuck" in attempt.error_message


@pytest.mark.parametrize("ended", ["failed", "cancelled"], ids=["seal-failed", "run-cancelled"])
def test_a_slice_held_by_the_read_of_an_ended_run_is_cleaned_up_and_read(  # its fixtures
    store: Store,
    tenant: Context,
    recorded: HostedCode,
    host: Host,
    force_run: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
    ended: str,
):
    first = claimed_read(store, tenant, recorded.hosted.package)
    run_read(store, tenant, RunningTask(first, default_settings()), host, recorded)  # done, never to be sealed:
    force_run(tenant, first.run_id, state=ended)  # its seal failed on its last try, or its run was cancelled
    second = claimed_read(store, tenant, recorded.hosted.package)

    with caplog.at_level(logging.INFO, logger="fcon.worker"):
        run_read(store, tenant, RunningTask(second, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Ended, _ENDED, {"id": second.id})
        versions = tx.fetch_all(ReadVersion, _VERSIONS_OF_DATASET, {"name": f"{recorded.hosted.package}.orders"})
    assert found == Ended("done", 3)
    assert versions == [ReadVersion(first.id, "cleaned_up"), ReadVersion(second.id, "open")]
    assert f"read task {first.id} of run {first.run_id}, which has ended" in caplog.text


def test_a_changes_read_whose_slice_an_ended_runs_read_holds_cleans_it_up_and_reads(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_run: Callable[..., None]
):
    first = claimed_read(store, tenant, recorded.hosted.package, "changes")
    run_read(store, tenant, RunningTask(first, default_settings()), host, recorded)  # done, never to be sealed:
    force_run(tenant, first.run_id, state="failed")  # its seal failed on its last try
    second = claimed_read(store, tenant, recorded.hosted.package, "changes")

    run_read(store, tenant, RunningTask(second, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        assert tx.fetch_one(Ended, _ENDED, {"id": second.id}) == Ended("done", 2)


def test_a_changes_read_meeting_a_slice_held_mid_read_waits_spending_no_try(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    first = claimed_read(store, tenant, recorded.hosted.package, "changes", with_seal=True)
    run_read(store, tenant, RunningTask(first, default_settings()), host, recorded)  # open until its run's seal
    second = claimed_read(store, tenant, recorded.hosted.package, "changes")

    run_read(store, tenant, RunningTask(second, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            Tries,
            "SELECT state, tries_spent FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": second.id},
        )
    assert found == Tries("queued", 0)


def test_a_slice_held_by_a_read_made_outside_a_task_is_left_to_it(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    with store.transaction(tenant) as tx:
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{recorded.hosted.package}.orders"})
    assert dataset is not None
    start_read(store, tenant, Dataset(dataset.id, "id"), [{}])  # as `fcon data read` would, under an id of its own
    claimed = claimed_read(store, tenant, recorded.hosted.package)

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        assert tx.fetch_one(Ended, _ENDED, {"id": claimed.id}) == Ended("queued", None)


def test_a_read_whose_host_crashes_a_third_time_fails(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    claimed = claimed_read(store, tenant, recorded.hosted.package, "crashing")
    force_task(tenant, claimed.id, host_crash_count=2)

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
        attempts = tx.fetch_all(Attempt, _ATTEMPTS, {"id": claimed.id})
    assert ended == Ended("failed", None)
    assert attempts == [Attempt("failed", "its package crashed three times")]


@dataclass(frozen=True)
class Tries:
    state: str
    tries_spent: int


def read_moved(store: Store, tenant: Context, claimed: ClaimedTask) -> bool:
    """Whether the task's read has written a block: an open version of its dataset has a read cursor."""
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            Moved,
            "SELECT count(*) > 0 AS moved FROM fcon.version AS version JOIN fcon.partition AS partition"
            " ON partition.tenant_id = version.tenant_id AND partition.dataset_id = version.dataset_id"
            " WHERE version.tenant_id = %(tenant_id)s AND partition.tenant_id = %(tenant_id)s"
            " AND partition.id = %(partition_id)s AND version.state = 'open' AND version.read_cursor IS NOT NULL",
            {"partition_id": claimed.partition_id},
        )
    return found is not None and found.moved


@dataclass(frozen=True)
class Moved:
    moved: bool


def stopped_over_time(
    store: Store, tenant: Context, recorded: HostedCode, claimed: ClaimedTask, once: Callable[[], bool]
) -> None:
    """Runs the claimed read in a host of its own, stopped for its time limit 1 s after `once` holds."""
    host = start_host(recorded)

    def stop_over_time() -> None:
        """Waits for `once`, 30 s at most, then a second more, and stops the host as the supervisor does."""
        deadline = time.monotonic() + 30
        while not once() and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(1.0)
        host.stop("time_limit")

    timer = threading.Thread(target=stop_over_time)
    timer.start()
    try:
        run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)
    finally:
        timer.join()
        host.close()


def tries_and_attempts(store: Store, tenant: Context, claimed: ClaimedTask) -> tuple[Tries | None, list[Attempt]]:
    """The task's state and tries spent, and how its attempts ended."""
    with store.transaction(tenant) as tx:
        tries = tx.fetch_one(
            Tries,
            "SELECT state, tries_spent FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": claimed.id},
        )
        return tries, tx.fetch_all(Attempt, _ATTEMPTS, {"id": claimed.id})


@pytest.mark.parametrize("dataset", ["hanging", "moving"])
def test_a_read_stopped_over_its_time_limit_spends_a_try_whether_or_not_it_wrote_a_block(
    store: Store, tenant: Context, recorded: HostedCode, dataset: str
):
    """What it wrote is thrown away, so its next try starts over: a block written is no progress (issue 179)."""
    claimed = claimed_read(store, tenant, recorded.hosted.package, dataset)

    stopped_over_time(
        store, tenant, recorded, claimed, lambda: dataset == "hanging" or read_moved(store, tenant, claimed)
    )

    assert tries_and_attempts(store, tenant, claimed) == (Tries("queued", 1), [Attempt("retried", READ_OVER_TIME)])
    assert stored_ids(store, tenant, recorded.hosted.package, dataset) == []


def test_a_read_over_its_time_limit_at_its_last_try_fails_saying_what_to_do(
    store: Store, tenant: Context, recorded: HostedCode, force_task: Callable[..., None]
):
    claimed = claimed_read(store, tenant, recorded.hosted.package, "moving")
    last = default_settings().tries - 1
    force_task(tenant, claimed.id, tries_spent=last)

    stopped_over_time(
        store, tenant, recorded, replace(claimed, tries_spent=last), lambda: read_moved(store, tenant, claimed)
    )

    assert tries_and_attempts(store, tenant, claimed) == (
        Tries("failed", last + 1),
        [Attempt("failed", READ_OVER_TIME)],
    )
    assert "FCON_WORKER_READ_TIME_LIMIT" in READ_OVER_TIME


def test_a_long_read_that_sealed_part_of_the_way_spends_no_try(
    store: Store, tenant: Context, recorded: HostedCode, monkeypatch: pytest.MonkeyPatch
):
    """A read of changes seals as it goes, moving its slice's position: its next try starts from there, so it gets on."""
    small = partial(start_read, settings=ReadSettings(seal_every=1))
    monkeypatch.setattr("fcon_server.worker.reads.start_read", small)
    claimed = claimed_read(store, tenant, recorded.hosted.package, "long")

    def has_sealed() -> bool:
        """Whether the read's first seal moved the slice's position."""
        return partition_of_task(store, tenant, claimed).position == {"offset": 1}

    stopped_over_time(store, tenant, recorded, claimed, has_sealed)

    assert has_sealed()
    assert tries_and_attempts(store, tenant, claimed) == (
        Tries("queued", 0),
        [Attempt("retried", READ_GOES_ON)],
    )


def test_a_stalled_read_gets_no_credit_for_another_reads_progress(store: Store, tenant: Context, recorded: HostedCode):
    claimed = claimed_read(store, tenant, recorded.hosted.package, "long")  # it writes a block, seals none, then hangs

    def another_sealed() -> bool:
        """Another read of the slice moves its position, once this one has written its block."""
        if not read_moved(store, tenant, claimed):
            return False
        with store.transaction(tenant) as tx:
            tx.execute(
                "UPDATE fcon.partition SET position = '{\"offset\": 9}' WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
                {"id": claimed.partition_id},
            )
        return True

    stopped_over_time(store, tenant, recorded, claimed, another_sealed)

    assert tries_and_attempts(store, tenant, claimed) == (Tries("queued", 1), [Attempt("retried", READ_OVER_TIME)])


def test_a_read_whose_cancel_is_asked_for_ends_cancelled_after_its_current_block(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, force_task: Callable[..., None]
):
    claimed = claimed_read(store, tenant, recorded.hosted.package, "moving")  # it hangs after its first block
    force_task(tenant, claimed.id, is_cancel_requested=True)

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
        attempts = tx.fetch_all(Attempt, _ATTEMPTS, {"id": claimed.id})
    assert ended == Ended("cancelled", None)
    assert attempts == [Attempt("cancelled", None)]
    assert stored_ids(store, tenant, recorded.hosted.package, "moving") == []


def test_a_reads_transform_looks_up_the_packages_other_dataset_as_it_was_stored(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    package = recorded.hosted.package
    with store.transaction(tenant) as tx:
        notes = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.notes"})
    assert notes is not None
    stored = start_read(store, tenant, Dataset(notes.id, "id"), [{}])
    stored.add([{"id": 1, "note": "gift"}])
    stored.seal()
    claimed = claimed_read(store, tenant, package, "named")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        named = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.named"})
        assert named is not None
        blocks = tx.fetch_all(Data, _OPEN_RECORDS, {"dataset_id": named.id})
    assert [record.fields["note"] for block in blocks for record in decode_records(block.data)] == ["gift"]


def test_a_read_whose_write_raises_stops_its_host_and_cleans_up(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, monkeypatch: pytest.MonkeyPatch
):
    claimed = claimed_read(store, tenant, recorded.hosted.package)

    def raising(*_args: object) -> None:
        raise StoreError("the database went away")

    monkeypatch.setattr("fcon_server.hosting.session.run_read", raising)
    with pytest.raises(StoreError):
        run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    assert host.is_spent
    assert stored_ids(store, tenant, recorded.hosted.package) == []


def test_a_read_whose_write_raises_after_its_lease_was_lost_cleans_up_nothing(
    store: Store,
    tenant: Context,
    recorded: HostedCode,
    host: Host,
    monkeypatch: pytest.MonkeyPatch,
    force_task: Callable[..., None],
):
    package = recorded.hosted.package
    claimed = claimed_read(store, tenant, package)

    def lost_then_raising(*args: object) -> None:
        args[3].add([{"id": 1, "note": "half"}])  # type: ignore[attr-defined]  # the read
        force_task(tenant, claimed.id, claim_token=new_id())  # another worker claimed it, and reads under its id
        raise StoreError("the database went away")

    monkeypatch.setattr("fcon_server.hosting.session.run_read", lost_then_raising)
    with pytest.raises(StoreError):
        run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        versions = tx.fetch_all(ReadVersion, _VERSIONS_OF_DATASET, {"name": f"{package}.orders"})
    assert [each.state for each in versions] == ["open"]


def test_a_complete_read_said_done_before_its_last_block_fails_and_writes_nothing(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, monkeypatch: pytest.MonkeyPatch
):
    claimed = claimed_read(store, tenant, recorded.hosted.package)  # orders is read `Full()`

    def done_early(*_args: object) -> ReadEnding:
        return ReadEnding("done", complete=False)

    monkeypatch.setattr("fcon_server.hosting.session.run_read", done_early)

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    with store.transaction(tenant) as tx:
        ended = tx.fetch_one(Ended, _ENDED, {"id": claimed.id})
        attempts = tx.fetch_all(Attempt, _ATTEMPTS, {"id": claimed.id})
    assert ended == Ended("failed", None)
    assert attempts == [Attempt("failed", INCOMPLETE)]
