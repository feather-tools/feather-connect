"""Reading: the open version is the read lock, each block renews it, and a dead read is resumed or cleaned up.

Stored-versions design decisions 1 and 5, ADR 0024.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from fcon_sdk.core.fingerprints import record_fingerprint
from fcon_sdk.core.partitions import Field, Scheme, Values
from fcon_server.data.blocks import BlockRecord, decode_records
from fcon_server.data.reading import (
    ReadCounts,
    ReadSettings,
    clean_up_read,
    park_read,
    resume_parked,
    resume_read,
    start_read,
)
from fcon_server.data.versions import Counts, Dataset, ReadInProgressError
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store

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


def test_each_block_renews_the_lease(timed_store: Store, tenant: Context, clock: FixedClock):
    read = start_read(timed_store, tenant, orders(), [SHOP_12_ON_18_OCT], SETTINGS)
    clock.at += timedelta(seconds=30)

    read.add_block([an_order(1001)])

    [version] = versions_of_read(timed_store, tenant, read.read_id)
    assert version.lease_expires_at == clock.at + timedelta(seconds=60)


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


# -- a read whose worker died ----------------------------------------------------------------------


def test_a_read_whose_lease_has_not_expired_is_not_resumed(timed_store: Store, tenant: Context):
    dataset = orders()
    start_read(timed_store, tenant, dataset, [SHOP_12_ON_18_OCT], SETTINGS)

    assert resume_read(timed_store, tenant, dataset, SETTINGS) is None


def test_a_read_whose_lease_expired_is_resumed_from_its_cursor(timed_store: Store, tenant: Context, clock: FixedClock):
    dataset = orders()
    dead = start_read(timed_store, tenant, dataset, [SHOP_12_ON_18_OCT], SETTINGS)
    dead.add_block([an_order(1001)], cursor={"line": 1})
    clock.at += timedelta(seconds=61)

    resumed = resume_read(timed_store, tenant, dataset, SETTINGS)

    assert resumed is not None
    assert (resumed.read_id, resumed.cursor) == (dead.read_id, {"line": 1})


def test_a_resumed_read_renews_its_lease(timed_store: Store, tenant: Context, clock: FixedClock):
    dataset = orders()
    dead = start_read(timed_store, tenant, dataset, [SHOP_12_ON_18_OCT], SETTINGS)
    clock.at += timedelta(seconds=61)

    resume_read(timed_store, tenant, dataset, SETTINGS)

    [version] = versions_of_read(timed_store, tenant, dead.read_id)
    assert version.lease_expires_at == clock.at + timedelta(seconds=60)


def test_a_read_resumed_once_is_not_resumed_again(timed_store: Store, tenant: Context, clock: FixedClock):
    dataset = orders()
    start_read(timed_store, tenant, dataset, [SHOP_12_ON_18_OCT], SETTINGS)
    clock.at += timedelta(seconds=61)
    resume_read(timed_store, tenant, dataset, SETTINGS)

    assert resume_read(timed_store, tenant, dataset, SETTINGS) is None


def test_a_resumed_complete_read_still_finds_deletes(timed_store: Store, tenant: Context, clock: FixedClock):
    dataset = orders()
    first = start_read(timed_store, tenant, dataset)
    first.add([an_order(1001), an_order(1002)])
    first.seal()
    start_read(timed_store, tenant, dataset, [SHOP_12_ON_18_OCT], SETTINGS).add([an_order(1001)])
    clock.at += timedelta(seconds=61)

    resumed = resume_read(timed_store, tenant, dataset, SETTINGS)
    assert resumed is not None
    [result] = resumed.seal()

    assert result.counts == Counts(records_read=1, deleted=1, unchanged=1)


def test_a_resumed_read_keeps_its_candidates_from_its_blocks(timed_store: Store, tenant: Context, clock: FixedClock):
    """A key that was a candidate before the worker died stays one, so its last copy counts."""
    dataset = orders()
    first = start_read(timed_store, tenant, dataset)
    first.add([an_order(1001, "10.00")])
    first.seal()
    start_read(timed_store, tenant, dataset, settings=SETTINGS).add([an_order(1001, "12.00")])
    clock.at += timedelta(seconds=61)
    resumed = resume_read(timed_store, tenant, dataset, SETTINGS)
    assert resumed is not None

    resumed.add([an_order(1001, "10.00")])

    assert [result.number for result in resumed.seal()] == [None]


def test_a_resumed_read_numbers_its_blocks_after_the_ones_written(
    timed_store: Store, tenant: Context, clock: FixedClock
):
    dataset = orders()
    dead = start_read(timed_store, tenant, dataset, settings=SETTINGS)
    dead.add([an_order(1001, "10.00")])
    clock.at += timedelta(seconds=61)
    resumed = resume_read(timed_store, tenant, dataset, SETTINGS)
    assert resumed is not None

    resumed.add([an_order(1002)])

    assert block_numbers(timed_store, tenant, dead.read_id) == [1, 2]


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
