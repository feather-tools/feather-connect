"""Reading: the open version is the read lock, each block renews it, and a dead read is resumed or cleaned up.

Stored-versions design decisions 1 and 5, ADR 0024.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import psycopg
import pytest

from fcon_sdk.core.fingerprints import record_fingerprint
from fcon_sdk.core.partitions import Field, Scheme, Values, values_key
from fcon_server.data.blocks import BlockRecord, decode_records
from fcon_server.data.reading import (
    Read,
    ReadCounts,
    ReadSettings,
    SliceLabels,
    clean_up_in,
    clean_up_read,
    park_read,
    resume_parked,
    start_read,
)
from fcon_server.data.versions import Counts, Dataset, ReadInProgressError, SliceTakenOverError
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store, Transaction

pytestmark = pytest.mark.database

BY_SHOP_AND_DAY = Scheme((Field("shop", "value", "shop"), Field("day", "day", "ordered_at")))
SHOP_12_ON_18_OCT: Values = {"shop": 12, "day": "2026-10-18"}
SETTINGS = ReadSettings(block_size=1, lease_s=60)


def an_order(order_id: int, amount: str = "10.00", day: str = "2026-10-18") -> dict[str, object]:
    return {"order_id": order_id, "shop": 12, "ordered_at": f"{day}T09:30:00+00:00", "amount": Decimal(amount)}


def orders() -> Dataset:
    return Dataset(id=new_id(), key_field="order_id", scheme=BY_SHOP_AND_DAY)


@dataclass(frozen=True)
class OpenVersion:
    id: UUID
    state: str
    lease_expires_at: datetime | None
    read_cursor: object
    records_read: int
    block_count: int


def versions_of_read(store: Store, tenant: Context, read_id: UUID) -> list[OpenVersion]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(
            OpenVersion,
            "SELECT id, state, lease_expires_at, read_cursor, records_read, block_count FROM fcon.version"
            " WHERE tenant_id = %(tenant_id)s AND read_id = %(read_id)s ORDER BY partition_id",
            {"read_id": read_id},
        )


@dataclass(frozen=True)
class Blocks:
    count: int


def blocks_of_read(store: Store, tenant: Context, read_id: UUID) -> int:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Blocks,
            "SELECT count(*) FROM fcon.record_block b WHERE b.tenant_id = %(tenant_id)s AND b.version_id IN"
            " (SELECT v.id FROM fcon.version v WHERE v.tenant_id = %(tenant_id)s AND v.read_id = %(read_id)s)",
            {"read_id": read_id},
        )
    assert row is not None
    return row.count


@dataclass(frozen=True)
class BlockNumber:
    number: int


def block_numbers(store: Store, tenant: Context, read_id: UUID) -> list[int]:
    with store.transaction(tenant) as tx:
        rows = tx.fetch_all(
            BlockNumber,
            "SELECT b.number FROM fcon.record_block b WHERE b.tenant_id = %(tenant_id)s AND b.version_id IN"
            " (SELECT v.id FROM fcon.version v WHERE v.tenant_id = %(tenant_id)s AND v.read_id = %(read_id)s)"
            " ORDER BY b.number",
            {"read_id": read_id},
        )
    return [row.number for row in rows]


@dataclass(frozen=True)
class BlockData:
    data: bytes


def records_of_read(store: Store, tenant: Context, read_id: UUID) -> list[BlockRecord]:
    with store.transaction(tenant) as tx:
        rows = tx.fetch_all(
            BlockData,
            "SELECT b.data FROM fcon.record_block b WHERE b.tenant_id = %(tenant_id)s AND b.kind = 'records'"
            " AND b.version_id IN (SELECT v.id FROM fcon.version v WHERE v.tenant_id = %(tenant_id)s"
            " AND v.read_id = %(read_id)s) ORDER BY b.number",
            {"read_id": read_id},
        )
    return [record for row in rows for record in decode_records(row.data)]


@dataclass(frozen=True)
class Now:
    at: datetime


def database_now(store: Store, tenant: Context) -> datetime:
    """The database's clock now."""
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Now, "SELECT statement_timestamp() AS at")
    assert found is not None
    return found.at


def lease_runs_out(store: Store, tenant: Context, read_id: UUID) -> None:
    """The read's lease runs out, as when its worker has been silent past it."""
    with store.transaction(tenant) as tx:
        tx.execute(
            "UPDATE fcon.version SET lease_expires_at = statement_timestamp() - interval '1 second'"
            " WHERE tenant_id = %(tenant_id)s AND read_id = %(read_id)s AND state = 'open'",
            {"read_id": read_id},
        )


def states_of_read(store: Store, tenant: Context, read_id: UUID) -> list[str]:
    return [version.state for version in versions_of_read(store, tenant, read_id)]


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(datetime.now(UTC).replace(microsecond=0))


@pytest.fixture
def timed_store(store_source: ConnectionSource, clock: FixedClock) -> Store:
    return Store(store_source, clock, new_id)


# -- the read lock ---------------------------------------------------------------------------------


def test_a_complete_read_opens_a_version_of_each_slice_it_covers(store: Store, tenant: Context):
    read = start_read(store, tenant, orders(), [SHOP_12_ON_18_OCT, {"shop": 12, "day": "2026-10-19"}])

    assert [version.state for version in versions_of_read(store, tenant, read.read_id)] == ["open", "open"]


def test_a_read_started_with_an_id_keeps_its_versions_under_it(store: Store, tenant: Context):
    read_id = new_id()  # a read task's own id (engine-tasks, decision 2)

    read = start_read(store, tenant, orders(), [SHOP_12_ON_18_OCT], read_id=read_id)

    assert read.read_id == read_id
    assert [version.state for version in versions_of_read(store, tenant, read_id)] == ["open"]


def test_a_second_read_of_a_slice_is_refused_naming_the_open_version(store: Store, tenant: Context):
    dataset = orders()
    first = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])
    [open_version] = versions_of_read(store, tenant, first.read_id)

    with pytest.raises(ReadInProgressError) as refused:
        start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    assert (refused.value.slice_name, refused.value.version_id) == ("Shop 12 · 18 Oct 2026", open_version.id)


def test_a_changes_only_read_is_refused_a_slice_another_read_holds(store: Store, tenant: Context):
    dataset = orders()
    start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])
    read = start_read(store, tenant, dataset)

    with pytest.raises(ReadInProgressError):
        read.add([an_order(1001)])


def test_a_slice_can_be_read_again_once_its_read_is_sealed(store: Store, tenant: Context):
    dataset = orders()
    first = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])
    first.add([an_order(1001)])
    first.seal()

    second = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    assert [version.state for version in versions_of_read(store, tenant, second.read_id)] == ["open"]


def test_a_record_of_a_slice_the_complete_read_does_not_cover_is_a_change_there(store: Store, tenant: Context):
    read = start_read(store, tenant, orders(), [SHOP_12_ON_18_OCT])
    read.add([an_order(1001), an_order(1002, day="2026-10-19")])

    results = read.seal()

    assert sorted((result.name, result.kind) for result in results) == [
        ("Shop 12 · 18 Oct 2026", "complete"),
        ("Shop 12 · 19 Oct 2026", "changes_only"),
    ]


def test_a_record_without_its_key_is_refused(store: Store, tenant: Context):
    read = start_read(store, tenant, orders())

    with pytest.raises(ValueError, match="order_id"):
        read.add([{"shop": 12, "ordered_at": "2026-10-18T09:30:00+00:00"}])


# -- each block ------------------------------------------------------------------------------------


def test_each_block_renews_the_lease(store: Store, tenant: Context):
    read = start_read(store, tenant, orders(), [SHOP_12_ON_18_OCT], SETTINGS)
    [opened] = versions_of_read(store, tenant, read.read_id)

    read.add_block([an_order(1001)])

    [version] = versions_of_read(store, tenant, read.read_id)
    assert opened.lease_expires_at is not None and version.lease_expires_at is not None
    assert version.lease_expires_at > opened.lease_expires_at


def test_a_lease_is_written_from_the_databases_clock(timed_store: Store, tenant: Context, clock: FixedClock):
    clock.at -= timedelta(hours=1)  # the worker's clock an hour behind

    read = start_read(timed_store, tenant, orders(), [SHOP_12_ON_18_OCT], SETTINGS)

    [version] = versions_of_read(timed_store, tenant, read.read_id)
    assert version.lease_expires_at is not None
    assert abs(version.lease_expires_at - (database_now(timed_store, tenant) + timedelta(seconds=60))) < timedelta(
        seconds=10
    )


def test_each_block_keeps_the_read_cursor(store: Store, tenant: Context):
    read = start_read(store, tenant, orders(), [SHOP_12_ON_18_OCT])

    read.add_block([an_order(1001)], cursor={"line": 1})

    [version] = versions_of_read(store, tenant, read.read_id)
    assert version.read_cursor == {"line": 1}


def test_each_block_counts_its_records_on_the_version(store: Store, tenant: Context):
    read = start_read(store, tenant, orders(), [SHOP_12_ON_18_OCT], SETTINGS)

    read.add([an_order(1001), an_order(1002)])

    [version] = versions_of_read(store, tenant, read.read_id)
    assert (version.records_read, version.block_count) == (2, 4)


def test_a_record_unchanged_at_read_time_is_written_in_no_block(store: Store, tenant: Context):
    dataset = orders()
    first = start_read(store, tenant, dataset)
    first.add([an_order(1001)])
    first.seal()
    read = start_read(store, tenant, dataset)

    read.add([an_order(1001)])

    assert blocks_of_read(store, tenant, read.read_id) == 0


def test_a_candidate_is_written_with_the_fingerprint_it_was_read_with(store: Store, tenant: Context):
    read = start_read(store, tenant, orders())

    read.add([an_order(1001)])

    assert [record.fingerprint for record in records_of_read(store, tenant, read.read_id)] == [
        record_fingerprint(an_order(1001), None)
    ]


def test_a_field_the_dataset_leaves_out_of_its_fingerprint_makes_no_change(store: Store, tenant: Context):
    dataset = replace(orders(), fingerprint_exclude=("read_at",))
    first = start_read(store, tenant, dataset)
    first.add([an_order(1001) | {"read_at": "2026-10-18T09:00:00+00:00"}])
    first.seal()
    read = start_read(store, tenant, dataset)

    read.add([an_order(1001) | {"read_at": "2026-10-18T10:00:00+00:00"}])

    assert blocks_of_read(store, tenant, read.read_id) == 0
    assert [record.fingerprint for record in records_of_read(store, tenant, first.read_id)] == [
        record_fingerprint(an_order(1001), None)
    ]


def test_a_label_given_again_unchanged_writes_nothing(store: Store, tenant: Context):
    read = start_read(store, tenant, orders())
    north = SliceLabels(SHOP_12_ON_18_OCT, {"shop": "North"})

    read.add_block([an_order(1001)], labels=[north])
    read.add_block([an_order(1002)], labels=[north])

    with store.transaction(tenant) as tx:
        found = tx.fetch_all(
            Labelled,
            "SELECT labels, row_version FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s",
            {"id": read.dataset.id},
        )
    assert found == [Labelled({"shop": "North"}, 2)]  # made with no label, then labelled once


def test_labels_given_ahead_of_the_block_that_meets_their_slice_are_kept_on_it(store: Store, tenant: Context):
    read = start_read(store, tenant, orders())

    read.add_block([], labels=[SliceLabels(SHOP_12_ON_18_OCT, {"shop": "North"})])
    read.add_block([an_order(1001)])

    with store.transaction(tenant) as tx:
        found = tx.fetch_all(
            Labelled,
            "SELECT labels, row_version FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s",
            {"id": read.dataset.id},
        )
    assert [each.labels for each in found] == [{"shop": "North"}]


@dataclass(frozen=True)
class Labelled:
    labels: dict[str, str]
    row_version: int


# -- a read resumed after waiting for its budget ---------------------------------------------------


def parked_and_resumed(store: Store, tenant: Context, dataset: Dataset, read_id: UUID) -> Read:
    """The read `read_id` parked for its budget, then resumed, as its task's next claim resumes it."""
    with store.transaction(tenant) as tx:
        park_read(tx, read_id)
        resumed = resume_parked(tx, store, tenant, dataset, read_id, SETTINGS)
    assert resumed is not None
    return resumed


def test_a_resumed_read_goes_on_from_its_cursor(store: Store, tenant: Context):
    dataset = orders()
    parked = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT], SETTINGS)
    parked.add_block([an_order(1001)], cursor={"line": 1})

    resumed = parked_and_resumed(store, tenant, dataset, parked.read_id)

    assert resumed.cursor == {"line": 1}


def test_a_resumed_complete_read_keeps_what_it_read_before(store: Store, tenant: Context):
    dataset = orders()
    first = start_read(store, tenant, dataset)
    first.add([an_order(1001), an_order(1002)])
    first.seal()
    parked = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT], SETTINGS)
    parked.add([an_order(1001), an_order(1002, "12.00")])

    [result] = parked_and_resumed(store, tenant, dataset, parked.read_id).seal()

    assert result.counts == Counts(records_read=2, changed=1, unchanged=1)


def test_a_resumed_read_keeps_its_candidates_from_its_blocks(store: Store, tenant: Context):
    """A key that was a candidate before the read was parked stays one, so its last copy counts."""
    dataset = orders()
    first = start_read(store, tenant, dataset)
    first.add([an_order(1001, "10.00")])
    first.seal()
    parked = start_read(store, tenant, dataset, settings=SETTINGS)
    parked.add([an_order(1001, "12.00")])
    resumed = parked_and_resumed(store, tenant, dataset, parked.read_id)

    resumed.add([an_order(1001, "10.00")])

    assert [result.number for result in resumed.seal()] == [None]


def test_a_resumed_read_numbers_its_blocks_after_the_ones_written(store: Store, tenant: Context):
    dataset = orders()
    parked = start_read(store, tenant, dataset, settings=SETTINGS)
    parked.add([an_order(1001, "10.00")])
    resumed = parked_and_resumed(store, tenant, dataset, parked.read_id)

    resumed.add([an_order(1002)])

    assert block_numbers(store, tenant, parked.read_id) == [1, 2]


def test_a_read_cleaned_up_leaves_its_versions_cleaned_up(store: Store, tenant: Context):
    read = start_read(store, tenant, orders(), [SHOP_12_ON_18_OCT])
    read.add([an_order(1001)])

    read.clean_up()

    assert [version.state for version in versions_of_read(store, tenant, read.read_id)] == ["cleaned_up"]


def test_a_read_cleaned_up_has_its_blocks_removed(store: Store, tenant: Context):
    read = start_read(store, tenant, orders(), [SHOP_12_ON_18_OCT])
    read.add([an_order(1001)])

    read.clean_up()

    assert blocks_of_read(store, tenant, read.read_id) == 0


def test_a_read_cleaned_up_by_its_id_leaves_its_versions_cleaned_up(store: Store, tenant: Context):
    read = start_read(store, tenant, orders(), [SHOP_12_ON_18_OCT])
    read.add([an_order(1001)])

    clean_up_read(store, tenant, read.read_id)

    assert [version.state for version in versions_of_read(store, tenant, read.read_id)] == ["cleaned_up"]
    assert blocks_of_read(store, tenant, read.read_id) == 0


def test_a_slice_whose_read_was_cleaned_up_can_be_read_again(store: Store, tenant: Context):
    dataset = orders()
    start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT]).clean_up()

    read = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    assert [version.state for version in versions_of_read(store, tenant, read.read_id)] == ["open"]


def test_a_block_refused_leaves_no_candidates_behind(store: Store, tenant: Context):
    """A key of a refused block was never written, so a later copy of it matching its state is unchanged."""
    dataset = orders()
    first = start_read(store, tenant, dataset)
    first.add([an_order(1001)])
    first.seal()
    read = start_read(store, tenant, dataset)
    with pytest.raises(ValueError, match="_fcon_"):
        read.add([{**an_order(1001, "12.00"), "_fcon_note": "x"}])

    read.add([an_order(1001)])

    assert blocks_of_read(store, tenant, read.read_id) == 0


class FenceFailed(Exception):
    pass


def test_a_block_whose_fence_refuses_is_not_stored(store: Store, tenant: Context):
    read = start_read(store, tenant, orders(), [SHOP_12_ON_18_OCT], SETTINGS)

    def refuse(_tx: object) -> None:
        raise FenceFailed

    with pytest.raises(FenceFailed):
        read.add_block([an_order(1)], fence=refuse)

    assert (
        blocks_of_read(store, tenant, read.read_id),
        versions_of_read(store, tenant, read.read_id)[0].records_read,
    ) == (0, 0)


def test_a_read_counts_its_records_read_unchanged_and_candidates(store: Store, tenant: Context):
    dataset = orders()
    first = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT], SETTINGS)
    first.add([an_order(1)])
    first.seal()
    read = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT], SETTINGS)

    read.add([an_order(1), an_order(2), an_order(2, amount="11.00")])

    assert read.counts() == ReadCounts(records_read=3, unchanged=1, candidates=1)


# -- tickets (newest-version-wins, design decision 1; ADR 0053) -------------------------------------------


@dataclass(frozen=True)
class BlockTickets:
    asked: int | None
    answered: int | None


def tickets_of_read(store: Store, tenant: Context, read_id: UUID) -> list[BlockTickets]:
    """The tickets of the read's blocks, in the order it wrote them."""
    with store.transaction(tenant) as tx:
        return tx.fetch_all(
            BlockTickets,
            "SELECT b.asked, b.answered FROM fcon.record_block b WHERE b.tenant_id = %(tenant_id)s AND b.version_id IN"
            " (SELECT v.id FROM fcon.version v WHERE v.tenant_id = %(tenant_id)s AND v.read_id = %(read_id)s)"
            " ORDER BY b.number, b.kind",
            {"read_id": read_id},
        )


def test_a_block_keeps_the_ticket_its_read_drew_before_it_asked(store: Store, tenant: Context):
    read = start_read(store, tenant, orders())

    read.add_block([an_order(1001)])

    assert [each.asked for each in tickets_of_read(store, tenant, read.read_id)] == [read.asked]


def test_each_question_draws_a_later_ticket_than_the_last(store: Store, tenant: Context):
    read = start_read(store, tenant, orders())
    first = read.asked

    read.ask()

    assert read.asked is not None and first is not None and read.asked > first


def test_a_block_written_after_another_question_keeps_that_questions_ticket(store: Store, tenant: Context):
    read = start_read(store, tenant, orders())
    read.add_block([an_order(1001)])
    read.ask()

    read.add_block([an_order(1002)])

    assert tickets_of_read(store, tenant, read.read_id)[-1].asked == read.asked


def test_a_blocks_answer_draws_its_ticket_after_its_question(store: Store, tenant: Context):
    read = start_read(store, tenant, orders())

    read.add_block([an_order(1001)])

    [block] = tickets_of_read(store, tenant, read.read_id)
    assert block.answered is not None and block.asked is not None and block.answered > block.asked


def test_each_block_draws_an_answer_ticket_of_its_own(store: Store, tenant: Context):
    read = start_read(store, tenant, orders(), settings=SETTINGS)  # a block for each record

    read.add([an_order(1001), an_order(1002)])

    first, second = tickets_of_read(store, tenant, read.read_id)
    assert first.answered is not None and second.answered is not None and second.answered > first.answered


def test_a_block_of_deletes_keeps_its_tickets(store: Store, tenant: Context):
    dataset = orders()
    first = start_read(store, tenant, dataset)
    first.add([an_order(1001)])
    first.seal()
    read = start_read(store, tenant, dataset)

    read.add_deletes(["1001"])

    [block] = tickets_of_read(store, tenant, read.read_id)
    assert (block.asked, block.answered is not None) == (read.asked, True)


def test_a_read_resumed_after_waiting_for_its_budget_asks_anew(store: Store, tenant: Context):
    dataset = orders()
    parked = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT], SETTINGS)
    with store.transaction(tenant) as tx:
        park_read(tx, parked.read_id)
        resumed = resume_parked(tx, store, tenant, dataset, parked.read_id, SETTINGS)

    assert resumed is not None and resumed.asked is not None and parked.asked is not None
    assert resumed.asked > parked.asked


# -- one open read per slice and way (newest-version-wins, design decision 5; ADR 0054) ---------------


def test_a_slice_of_a_dataset_taking_events_by_key_holds_an_open_read_of_each_way(store: Store, tenant: Context):
    dataset = replace(orders(), is_pushed=True)
    start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT], way="comparison")
    start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT], way="fetch")

    read = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    assert states_of_read(store, tenant, read.read_id) == ["open"]


def test_a_second_read_of_a_slice_in_the_same_way_is_refused(store: Store, tenant: Context):
    dataset = orders()
    start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT], way="fetch")
    read = start_read(store, tenant, dataset, way="fetch")

    with pytest.raises(ReadInProgressError):
        read.open_changes(SHOP_12_ON_18_OCT)


def test_a_read_meeting_a_commands_read_whose_lease_ran_out_cleans_it_up(store: Store, tenant: Context):
    dataset = orders()
    killed = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])
    lease_runs_out(store, tenant, killed.read_id)

    start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    assert states_of_read(store, tenant, killed.read_id) == ["cleaned_up"]


def test_a_read_meeting_a_commands_read_whose_lease_ran_out_goes_on(store: Store, tenant: Context):
    dataset = orders()
    lease_runs_out(store, tenant, start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT]).read_id)

    read = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    assert states_of_read(store, tenant, read.read_id) == ["open"]


def test_a_tasks_read_whose_lease_ran_out_still_holds_its_slice(
    store: Store, tenant: Context, flow_id: UUID, new_partition: Callable[[Context], UUID]
):
    """A task's read is freed by what happens to its task, never by its lease alone."""
    dataset = orders()
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id, "backfill"))
        task_id = add_task(tx, NewTask("read", flow_id, "1.0", run_id, new_partition(tenant)))
    lease_runs_out(store, tenant, start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT], read_id=task_id).read_id)

    with pytest.raises(ReadInProgressError):
        start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])


def test_a_command_with_a_slice_whose_lease_still_runs_is_not_taken_over(store: Store, tenant: Context):
    """Its versions are looked at again once locked: one renewed meanwhile keeps the whole read."""
    dataset = orders()
    other_day: Values = {"shop": 12, "day": "2026-10-19"}
    command = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT, other_day])
    lease_runs_out(store, tenant, command.read_id)
    with store.transaction(tenant) as tx:  # renewed on one slice since
        tx.execute(
            "UPDATE fcon.version SET lease_expires_at = statement_timestamp() + interval '1 minute'"
            " WHERE tenant_id = %(tenant_id)s AND read_id = %(read_id)s AND id = ("
            "SELECT id FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(read_id)s ORDER BY id DESC LIMIT 1)",
            {"read_id": command.read_id},
        )

    with pytest.raises(ReadInProgressError):
        start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT, other_day])


def test_a_read_cleans_up_no_expired_read_of_another_way(store: Store, tenant: Context):
    dataset = replace(orders(), is_pushed=True)  # only a dataset taking events by key is read in other ways
    other = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT], way="comparison")
    lease_runs_out(store, tenant, other.read_id)

    start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    assert states_of_read(store, tenant, other.read_id) == ["open"]


def test_a_command_that_lost_its_slice_stops_at_its_next_block(store: Store, tenant: Context):
    dataset = orders()
    slow = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])
    lease_runs_out(store, tenant, slow.read_id)
    start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    with pytest.raises(SliceTakenOverError, match="another read took the slice over: read again"):
        slow.add_block([an_order(1001)])


def test_a_command_that_lost_its_slice_stops_at_its_deletes(store: Store, tenant: Context):
    dataset = orders()
    slow = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])
    lease_runs_out(store, tenant, slow.read_id)
    start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    with pytest.raises(SliceTakenOverError):
        slow.add_deletes(["1001"])


def test_a_command_that_lost_its_slice_stops_at_its_seal(store: Store, tenant: Context):
    dataset = orders()
    slow = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])
    slow.add([an_order(1001)])
    lease_runs_out(store, tenant, slow.read_id)
    start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    with pytest.raises(SliceTakenOverError):
        slow.seal()


def test_a_command_whose_slice_is_taken_over_while_it_seals_stops(store: Store, tenant: Context, database_url: str):
    dataset = orders()
    slow = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])
    slow.add([an_order(1001)])
    lease_runs_out(store, tenant, slow.read_id)
    raised: list[BaseException] = []

    def sealing() -> None:
        try:
            slow.seal()
        except SliceTakenOverError as err:
            raised.append(err)

    with store.transaction(tenant) as tx:  # another read taking the slice over, not committed yet
        clean_up_in(tx, slow.read_id)
        seal = threading.Thread(target=sealing)
        seal.start()
        wait_for_waiters(database_url, backend_pid(tx), 1)  # the seal waits for this take-over's lock
    seal.join(20)

    assert (seal.is_alive(), [type(each) for each in raised]) == (False, [SliceTakenOverError])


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


def waits_on(database_url: str, blocker: int, waiting: int = 1) -> bool:
    """Whether this many transactions, or more, wait for a lock of the backend `blocker`, directly or behind another waiter."""
    with psycopg.connect(database_url) as connection:
        row = connection.execute(BLOCKED_BY, {"blocker": blocker}).fetchone()
    return row is not None and row[0] >= waiting


@dataclass(frozen=True)
class BackendPid:
    pid: int


def backend_pid(tx: Transaction) -> int:
    """The backend the transaction runs in, which other transactions' lock waits name."""
    found = tx.fetch_one(BackendPid, "SELECT pg_backend_pid() AS pid", {})
    assert found is not None
    return found.pid


def wait_for_waiters(database_url: str, blocker: int, waiting: int) -> None:
    """Waits, at most 20 seconds, until this many transactions wait for a lock of the backend `blocker`."""
    deadline = time.monotonic() + 20
    while not waits_on(database_url, blocker, waiting):
        assert time.monotonic() < deadline, f"{waiting} transactions never waited for the lock"
        time.sleep(0.01)


@dataclass(frozen=True)
class HeldSlice:
    id: UUID
    values: dict[str, object]


def test_two_reads_meeting_different_slices_of_one_abandoned_command_both_take_it_over(
    store: Store, tenant: Context, database_url: str
):
    """Each would lock the slice it met, then the other's, cleaning the command up: they lock them in one order."""
    dataset = orders()
    abandoned = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT, {"shop": 12, "day": "2026-10-19"}])
    lease_runs_out(store, tenant, abandoned.read_id)
    with store.transaction(tenant) as tx:
        first, second = tx.fetch_all(
            HeldSlice,
            "SELECT version.id, partition.values FROM fcon.version AS version"
            " JOIN fcon.partition AS partition ON partition.tenant_id = version.tenant_id"
            " AND partition.id = version.partition_id"
            " WHERE version.tenant_id = %(tenant_id)s AND partition.tenant_id = %(tenant_id)s"
            " AND version.read_id = %(read_id)s ORDER BY version.partition_id",
            {"read_id": abandoned.read_id},
        )
    raised: list[BaseException] = []

    def reading(values: dict[str, object]) -> threading.Thread:
        def run() -> None:
            try:
                start_read(store, tenant, dataset, [values])
            except BaseException as err:  # noqa: BLE001  # handed to the test's thread
                raised.append(err)

        started = threading.Thread(target=run)
        started.start()
        return started

    with psycopg.connect(database_url) as holder:  # holds the first slice's version, so both wait for it in turn
        holder.execute("SELECT id FROM fcon.version WHERE id = %(id)s FOR UPDATE", {"id": first.id})
        meets_first = reading(first.values)
        wait_for_waiters(database_url, holder.info.backend_pid, 1)
        meets_second = reading(second.values)
        wait_for_waiters(database_url, holder.info.backend_pid, 2)
    meets_first.join(20)
    meets_second.join(20)

    assert (meets_first.is_alive(), meets_second.is_alive(), raised) == (False, False, [])
    assert sorted(map(str, open_slices_of(store, tenant))) == sorted(map(str, [first.values, second.values]))


@dataclass(frozen=True)
class OpenSlice:
    values: dict[str, object]


def open_slices_of(store: Store, tenant: Context) -> list[dict[str, object]]:
    """The values of each slice of the tenant an open version holds, one a version."""
    with store.transaction(tenant) as tx:
        found = tx.fetch_all(
            OpenSlice,
            "SELECT partition.values FROM fcon.version AS version"
            " JOIN fcon.partition AS partition ON partition.tenant_id = version.tenant_id"
            " AND partition.id = version.partition_id"
            " WHERE version.tenant_id = %(tenant_id)s AND partition.tenant_id = %(tenant_id)s AND version.state = 'open'",
            {},
        )
    return [each.values for each in found]


def read_in_full(store: Store, tenant: Context, dataset: Dataset, slices: list[Values]) -> None:
    """A complete read of the slices, opening them all at once."""
    start_read(store, tenant, dataset, slices)


def read_changes(store: Store, tenant: Context, dataset: Dataset, slices: list[Values]) -> None:
    """A changes-only read of a block of an order on each slice, in their order."""
    days = [str(values["day"]) for values in slices]
    start_read(store, tenant, dataset).add_block([an_order(1001 + at, day=day) for at, day in enumerate(days)])


@dataclass(frozen=True)
class OpenOfRead:
    read_id: UUID
    values: dict[str, object]


def open_slices_by_read(store: Store, tenant: Context) -> dict[UUID, list[str]]:
    """The slices each read of the tenant holds an open version of, by read, their values in their one spelling."""
    with store.transaction(tenant) as tx:
        found = tx.fetch_all(
            OpenOfRead,
            "SELECT version.read_id, partition.values FROM fcon.version AS version"
            " JOIN fcon.partition AS partition ON partition.tenant_id = version.tenant_id"
            " AND partition.id = version.partition_id"
            " WHERE version.tenant_id = %(tenant_id)s AND partition.tenant_id = %(tenant_id)s AND version.state = 'open'",
            {},
        )
    held: dict[UUID, list[str]] = {}
    for each in found:
        held.setdefault(each.read_id, []).append(values_key(each.values))
    return {read_id: sorted(values) for read_id, values in held.items()}


@pytest.mark.parametrize("read", [read_in_full, read_changes], ids=["complete", "changes-only"])
def test_two_reads_meeting_two_abandoned_commands_in_opposite_orders_lock_them_in_one_order(
    store: Store,
    tenant: Context,
    database_url: str,
    read: Callable[[Store, Context, Dataset, list[Values]], None],
):
    """Review 2, level 2.1: each would clean up the command it met first, then wait for the other's; they never deadlock.

    Both commands' versions are held locked until both reads wait for them, so both reach the
    take-over at once (review 3, test weakness 2); one read then holds both slices, the other finds
    them read.
    """
    dataset, monday = orders(), {"shop": 12, "day": "2026-10-19"}
    commands = [start_read(store, tenant, dataset, [values]).read_id for values in (SHOP_12_ON_18_OCT, monday)]
    for read_id in commands:  # two commands, a slice each, both gone silent
        lease_runs_out(store, tenant, read_id)
    raised: list[BaseException] = []

    def reading_slices(slices: list[Values]) -> threading.Thread:
        def run() -> None:
            try:
                read(store, tenant, dataset, slices)
            except BaseException as err:  # noqa: BLE001  # handed to the test's thread
                raised.append(err)

        started = threading.Thread(target=run)
        started.start()
        return started

    with psycopg.connect(database_url) as holder:
        holder.execute("SELECT id FROM fcon.version WHERE read_id = ANY(%(ids)s) FOR UPDATE", {"ids": commands})
        readers = [reading_slices([SHOP_12_ON_18_OCT, monday]), reading_slices([monday, SHOP_12_ON_18_OCT])]
        wait_for_waiters(database_url, holder.info.backend_pid, 2)
    for each in readers:
        each.join(20)

    assert ([each.is_alive() for each in readers], [type(each) for each in raised]) == (
        [False, False],
        [ReadInProgressError],
    )
    assert list(open_slices_by_read(store, tenant).values()) == [sorted(map(values_key, [SHOP_12_ON_18_OCT, monday]))]


def test_a_read_sealed_in_parts_holds_its_slice_between_its_parts(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, settings=ReadSettings(seal_every=1))
    read.home = SHOP_12_ON_18_OCT  # a task's read, of its own slice
    read.open_changes(SHOP_12_ON_18_OCT)

    read.add_block([an_order(1001)])  # sealed there, as its first part

    with pytest.raises(ReadInProgressError):
        start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])


def test_a_read_sealed_in_parts_writes_its_next_part_into_its_held_slice(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, settings=ReadSettings(seal_every=1))
    read.home = SHOP_12_ON_18_OCT
    read.open_changes(SHOP_12_ON_18_OCT)
    read.add_block([an_order(1001)])

    read.add_block([an_order(1002)])

    assert [result.counts.added for result in read.seal()] == [1, 1, 0]


def test_a_read_of_the_whole_source_says_the_delete_of_a_record_it_lacks(store: Store, tenant: Context):
    """Newest-version-wins, design decision 7: `fcon data read` in full reads a file that is the whole source."""
    dataset = orders()
    first = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])
    first.add([an_order(1001), an_order(1002)])
    first.seal()
    read = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])
    read.add([an_order(1001)])

    read.delete_missing()

    (sealed,) = read.seal()
    assert (sealed.counts.records_read, sealed.counts.deleted) == (1, 1)  # the delete is the reader's, not read
