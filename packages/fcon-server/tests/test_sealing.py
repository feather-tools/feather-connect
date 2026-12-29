"""Reading records into a dataset and sealing the read (stored-versions, design decisions 1, 3, 6, 6a and 7).

A read writes its candidates block by block; sealing compares them again with record state, writes
the changes set-based, numbers the version in its slice and gives the commit number last.
"""

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import LiteralString
from uuid import UUID

import pytest

from fcon_sdk.core.fingerprints import fingerprint
from fcon_sdk.core.partitions import Field, Scheme, Values
from fcon_server.data import sealing
from fcon_server.data.blocks import decode_records
from fcon_server.data.reading import Read, ReadSettings, start_read
from fcon_server.data.sealing import SliceResult
from fcon_server.data.versions import Counts, Dataset, EmptySliceError
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = pytest.mark.database

BY_SHOP_AND_DAY = Scheme((Field("shop", "value", "shop"), Field("day", "day", "ordered_at")))
SHOP_12_ON_18_OCT: Values = {"shop": 12, "day": "2026-10-18"}


def an_order(order_id: int, amount: str = "10.00", day: str = "2026-10-18") -> dict[str, object]:
    return {"order_id": order_id, "shop": 12, "ordered_at": f"{day}T09:30:00+00:00", "amount": Decimal(amount)}


def orders(*, allows_empty: bool = False) -> Dataset:
    return Dataset(id=new_id(), key_field="order_id", scheme=BY_SHOP_AND_DAY, allows_empty=allows_empty)


def read_once(
    store: Store,
    tenant: Context,
    dataset: Dataset,
    records: list[dict[str, object]],
    slices: list[Values] | None = None,
) -> list[SliceResult]:
    read = start_read(store, tenant, dataset, slices)
    read.add(records)
    return read.seal()


def three_orders(store: Store, tenant: Context, dataset: Dataset) -> None:
    read_once(store, tenant, dataset, [an_order(1001), an_order(1002), an_order(1003)])


@dataclass(frozen=True)
class StateRow:
    key: str
    partition_id: UUID
    is_present: bool
    fingerprint: bytes


def record_states(store: Store, tenant: Context, dataset: Dataset) -> list[StateRow]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(
            StateRow,
            "SELECT key, partition_id, is_present, fingerprint FROM fcon.record_state"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s ORDER BY key",
            {"dataset_id": dataset.id},
        )


def state_fingerprint(store: Store, tenant: Context, dataset: Dataset, key: str) -> bytes | None:
    found = [row.fingerprint for row in record_states(store, tenant, dataset) if row.key == key]
    return found[0] if found else None


@dataclass(frozen=True)
class Block:
    kind: str
    row_count: int
    left_out_rows: list[int]
    data: bytes


def blocks_of(store: Store, tenant: Context, version_id: UUID | None) -> list[Block]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(
            Block,
            "SELECT kind, row_count, left_out_rows, data FROM fcon.record_block"
            " WHERE tenant_id = %(tenant_id)s AND version_id = %(version_id)s ORDER BY number, kind",
            {"version_id": version_id},
        )


@dataclass(frozen=True)
class Count:
    count: int


def count(store: Store, tenant: Context, query: LiteralString, params: dict[str, object]) -> int:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(Count, query, params)
    assert row is not None
    return row.count


def versions_of_dataset(store: Store, tenant: Context, dataset: Dataset) -> int:
    return count(
        store,
        tenant,
        "SELECT count(*) FROM fcon.version WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
        {"dataset_id": dataset.id},
    )


def audit_count(store: Store, tenant: Context, table_name: str, row_key: str = "", state: str = "") -> int:
    """Audit records of the table; of one row moved to one state when those are given."""
    return count(
        store,
        tenant,
        "SELECT count(*) FROM fcon.audit WHERE tenant_id = %(tenant_id)s AND table_name = %(table_name)s"
        " AND (%(row_key)s = '' OR row_key = %(row_key)s) AND (%(state)s = '' OR after ->> 'state' = %(state)s)",
        {"table_name": table_name, "row_key": row_key, "state": state},
    )


@dataclass(frozen=True)
class Position:
    position: object
    last_commit_number: int


def progress(store: Store, tenant: Context, dataset: Dataset) -> Position | None:
    with store.transaction(tenant) as tx:
        return tx.fetch_one(
            Position,
            "SELECT position, last_commit_number FROM fcon.dataset_progress"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": dataset.id},
        )


# -- versions and counts ---------------------------------------------------------------------------


def test_the_first_read_of_a_slice_adds_every_record(store: Store, tenant: Context):
    dataset = orders()

    [result] = read_once(store, tenant, dataset, [an_order(1001), an_order(1002), an_order(1003)])

    assert (result.name, result.number, result.counts) == (
        "Shop 12 · 18 Oct 2026",
        1,
        Counts(records_read=3, added=3, changed=0, deleted=0, unchanged=0),
    )


def test_a_read_again_keeps_only_the_changed_record(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [an_order(1001), an_order(1002, "12.00"), an_order(1003)])

    assert (result.number, result.counts) == (2, Counts(records_read=3, added=0, changed=1, deleted=0, unchanged=2))


def test_a_version_holds_its_changed_records_only(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [an_order(1001), an_order(1002, "12.00"), an_order(1003)])

    [block] = blocks_of(store, tenant, result.version_id)
    assert [record.fields["order_id"] for record in decode_records(block.data)] == [1002]


def test_a_read_that_changes_nothing_stores_no_version(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [an_order(1001), an_order(1002), an_order(1003)])

    assert (result.number, result.counts, versions_of_dataset(store, tenant, dataset)) == (
        None,
        Counts(records_read=3, unchanged=3),
        1,
    )


def test_each_seal_with_changes_takes_the_datasets_next_commit_number(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [an_order(1004, day="2026-10-19")])

    assert (result.name, result.number, result.commit_number) == ("Shop 12 · 19 Oct 2026", 1, 2)


def test_a_seal_that_changes_nothing_takes_no_commit_number(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1001)])

    [result] = read_once(store, tenant, dataset, [an_order(1004)])

    assert result.commit_number == 2


# -- the last copy ---------------------------------------------------------------------------------


def test_the_last_copy_of_a_record_in_one_read_counts(store: Store, tenant: Context):
    dataset = orders()

    read_once(store, tenant, dataset, [an_order(1001, "10.00"), an_order(1001, "12.00")])

    assert state_fingerprint(store, tenant, dataset, "1001") == fingerprint(an_order(1001, "12.00"))


def test_the_last_copy_counts_across_blocks(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, settings=ReadSettings(block_size=1))
    read.add([an_order(1001, "10.00"), an_order(1001, "12.00")])
    read.seal()

    assert state_fingerprint(store, tenant, dataset, "1001") == fingerprint(an_order(1001, "12.00"))


def test_an_earlier_copy_is_left_out_of_its_block(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, settings=ReadSettings(block_size=1))
    read.add([an_order(1001, "10.00"), an_order(1001, "12.00")])
    [result] = read.seal()

    assert [block.left_out_rows for block in blocks_of(store, tenant, result.version_id)] == [[0], []]


def test_a_key_once_a_candidate_stays_one_when_a_later_copy_matches_its_state(store: Store, tenant: Context):
    dataset = orders()
    read_once(store, tenant, dataset, [an_order(1001, "10.00")])
    read = start_read(store, tenant, dataset, settings=ReadSettings(block_size=1))
    read.add([an_order(1001, "12.00"), an_order(1001, "10.00")])

    read.seal()

    assert state_fingerprint(store, tenant, dataset, "1001") == fingerprint(an_order(1001, "10.00"))


def test_a_last_copy_that_state_matches_at_sealing_counts_unchanged(store: Store, tenant: Context):
    dataset = orders()
    read_once(store, tenant, dataset, [an_order(1001, "10.00")])
    read = start_read(store, tenant, dataset, settings=ReadSettings(block_size=1))
    read.add([an_order(1001, "12.00"), an_order(1001, "10.00")])

    [result] = read.seal()

    assert result.counts == Counts(records_read=2, unchanged=1)


# -- fingerprints ----------------------------------------------------------------------------------


def test_a_field_outside_the_declared_shape_changes_nothing(store: Store, tenant: Context):
    dataset = Dataset(id=new_id(), key_field="order_id", scheme=BY_SHOP_AND_DAY, shape=("order_id", "amount"))
    read_once(store, tenant, dataset, [an_order(1001)])

    [result] = read_once(store, tenant, dataset, [{**an_order(1001), "note": "gift"}])

    assert result.counts == Counts(records_read=1, unchanged=1)


def test_a_record_read_back_beside_one_with_more_fields_keeps_its_fingerprint(store: Store, tenant: Context):
    """Its block has a column for the other's field, so the record reads back with a null there."""
    dataset = orders()
    read_once(store, tenant, dataset, [an_order(1001), {**an_order(1002), "note": "gift"}])

    [result] = read_once(store, tenant, dataset, [an_order(1001)])

    assert result.counts == Counts(records_read=1, unchanged=1)


def test_a_decimal_read_back_from_its_block_keeps_its_fingerprint(store: Store, tenant: Context):
    dataset = orders()
    read_once(store, tenant, dataset, [{**an_order(1001), "amount": Decimal("12.50")}])

    assert state_fingerprint(store, tenant, dataset, "1001") == fingerprint(
        {**an_order(1001), "amount": Decimal("12.50")}
    )


# -- deletes ---------------------------------------------------------------------------------------


def test_a_complete_read_deletes_nothing_it_no_longer_returns(store: Store, tenant: Context):
    """No delete is inferred from what a list left out (newest-version-wins, decision 7): only a "gone" deletes."""
    dataset = orders()
    three_orders(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [an_order(1001), an_order(1002)], [SHOP_12_ON_18_OCT])

    assert (result.kind, result.counts) == ("complete", Counts(records_read=2, unchanged=2))


def test_a_complete_read_keeps_the_list_of_keys_it_read(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [an_order(1001), an_order(1002, "12.00")], [SHOP_12_ON_18_OCT])

    assert [(block.kind, block.row_count) for block in blocks_of(store, tenant, result.version_id)] == [
        ("keys", 2),
        ("records", 1),
    ]


def test_a_changes_only_read_deletes_nothing(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [an_order(1001, "12.00")])

    assert result.counts == Counts(records_read=1, changed=1)


def test_a_removed_record_read_again_is_added(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)
    gone = start_read(store, tenant, dataset)
    gone.add_deletes(["1003"])
    gone.seal()

    [result] = read_once(store, tenant, dataset, [an_order(1003)])

    assert result.counts == Counts(records_read=1, added=1)


def test_an_empty_complete_read_is_refused_naming_the_slice(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)
    read = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    with pytest.raises(EmptySliceError) as refused:
        read.seal()

    assert refused.value.slice_name == "Shop 12 · 18 Oct 2026"


def test_a_refused_empty_read_deletes_nothing(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)
    read = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    with pytest.raises(EmptySliceError):
        read.seal()

    assert all(row.is_present for row in record_states(store, tenant, dataset))


def test_a_dataset_that_allows_an_empty_slice_seals_an_empty_complete_read(store: Store, tenant: Context):
    dataset = orders(allows_empty=True)
    three_orders(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [], [SHOP_12_ON_18_OCT])

    assert result.counts == Counts()


def test_a_complete_read_of_two_slices_that_keeps_records_in_one_is_sealed(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)
    slices = [SHOP_12_ON_18_OCT, {"shop": 12, "day": "2026-10-19"}]

    results = read_once(store, tenant, dataset, [an_order(1004, day="2026-10-19")], slices)

    assert sorted((result.name, result.counts.records_read) for result in results) == [
        ("Shop 12 · 18 Oct 2026", 0),
        ("Shop 12 · 19 Oct 2026", 1),
    ]


def test_a_complete_read_of_two_slices_that_keeps_nothing_in_either_is_refused(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)
    read = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT, {"shop": 12, "day": "2026-10-19"}])

    with pytest.raises(EmptySliceError):
        read.seal()


def test_a_complete_read_that_keeps_records_only_in_a_slice_it_found_for_the_first_time_is_sealed(
    store: Store, tenant: Context
):
    """The found slice gets a changes-only version; the read as a whole kept records (ADR 0061 point 1)."""
    dataset = orders()
    three_orders(store, tenant, dataset)

    results = read_once(store, tenant, dataset, [an_order(1004, day="2026-10-19")], [SHOP_12_ON_18_OCT])

    assert sorted((result.name, result.counts.records_read) for result in results) == [
        ("Shop 12 · 18 Oct 2026", 0),
        ("Shop 12 · 19 Oct 2026", 1),
    ]


def test_a_record_moved_between_two_slices_of_one_complete_read_is_not_deleted(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)
    slices = [SHOP_12_ON_18_OCT, {"shop": 12, "day": "2026-10-19"}]
    records = [an_order(1001), an_order(1002), an_order(1003, day="2026-10-19")]

    results = read_once(store, tenant, dataset, records, slices)

    assert sorted((result.name, result.counts) for result in results) == [
        ("Shop 12 · 18 Oct 2026", Counts(records_read=2, unchanged=2)),
        ("Shop 12 · 19 Oct 2026", Counts(records_read=1, changed=1)),
    ]


@pytest.mark.parametrize("is_pushed", [True, False], ids=["noting-every-answer", "plain"])
def test_a_record_moved_to_a_slice_a_complete_read_found_for_the_first_time_is_not_missing(
    store: Store, tenant: Context, is_pushed: bool
):
    """Its listing is in the found slice's changes-only version: the read listed it (ADR 0061 point 1)."""
    dataset = replace(orders(), is_pushed=is_pushed)
    three_orders(store, tenant, dataset)
    read = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])
    read.add([an_order(1001), an_order(1002), an_order(1003, day="2026-10-19")])

    read.delete_missing()
    read.seal()

    assert [row.is_present for row in record_states(store, tenant, dataset)] == [True, True, True]


# -- positions -------------------------------------------------------------------------------------


def test_a_seal_moves_the_dataset_position(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset)
    read.add([an_order(1001)])

    read.seal(position={"changed_since": "2026-10-18T10:00:00Z"})

    assert progress(store, tenant, dataset) == Position({"changed_since": "2026-10-18T10:00:00Z"}, 1)


def slice_positions(store: Store, tenant: Context, dataset: Dataset) -> list[object]:
    """Where each of the dataset's slices is read up to: what its next changes-only read starts from."""
    with store.transaction(tenant) as tx:
        slices = tx.fetch_all(
            SlicePosition,
            "SELECT position FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s"
            " ORDER BY values_key",
            {"dataset_id": dataset.id},
        )
    return [each.position for each in slices]


@dataclass(frozen=True)
class SlicePosition:
    position: object


def test_a_seal_moves_the_slices_own_position_even_when_nothing_changed(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset)
    read.add_block([an_order(1001)], position="10:00")
    read.seal()
    assert slice_positions(store, tenant, dataset) == ["10:00"]

    again = start_read(store, tenant, dataset)
    again.add_block([an_order(1001)], position="11:00")
    again.seal()

    assert slice_positions(store, tenant, dataset) == ["11:00"]


def test_a_seal_partway_through_a_read_moves_the_slices_position_that_far(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, settings=ReadSettings(seal_every=2))

    read.add_block([an_order(1001), an_order(1002)], position="10:00")

    assert slice_positions(store, tenant, dataset) == ["10:00"]


def test_a_read_of_one_slice_that_found_nothing_moves_the_slices_position(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset)
    read.home = SHOP_12_ON_18_OCT  # a read task's slice

    read.add_block([], position="10:00")
    read.seal()

    assert slice_positions(store, tenant, dataset) == ["10:00"]


def test_a_read_that_brings_no_position_leaves_the_slices_as_it_was(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset)
    read.add_block([an_order(1001)], position="10:00")
    read.seal()

    again = start_read(store, tenant, dataset)
    again.add_block([an_order(1002)])
    again.seal()

    assert slice_positions(store, tenant, dataset) == ["10:00"]


def test_a_seal_that_changes_nothing_still_moves_the_position(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)
    read = start_read(store, tenant, dataset)
    read.add([an_order(1001)])

    read.seal(position={"changed_since": "2026-10-18T11:00:00Z"})

    assert progress(store, tenant, dataset) == Position({"changed_since": "2026-10-18T11:00:00Z"}, 1)


def test_a_seal_without_a_position_takes_the_last_blocks(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset)
    read.add_block([an_order(1001)], position={"changed_since": "2026-10-18T12:00:00Z"})

    read.seal()

    assert progress(store, tenant, dataset) == Position({"changed_since": "2026-10-18T12:00:00Z"}, 1)


def test_a_read_with_nothing_open_seals_nothing(store: Store, tenant: Context):
    assert start_read(store, tenant, orders()).seal() == []


def test_a_seal_in_the_callers_transaction_is_rolled_back_with_it(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset)
    read.add([an_order(1001)])

    with pytest.raises(RuntimeError), store.transaction(tenant) as tx:
        [result] = sealing.seal_in(tx, dataset, read.read_id)
        assert result.number == 1
        raise RuntimeError("the caller's next write failed")  # a seal task's lost lease, say

    assert record_states(store, tenant, dataset) == []
    assert [result.number for result in read.seal()] == [1]


# -- a changes-only read seals as it goes (decision 6a) --------------------------------------------


def test_a_changes_only_read_seals_each_time_its_candidates_reach_the_limit(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, settings=ReadSettings(block_size=1, seal_every=2))
    read.add([an_order(1001), an_order(1002), an_order(1003)])

    results = read.seal()

    assert [(result.number, result.commit_number, result.counts.added) for result in results] == [(1, 1, 2), (2, 2, 1)]


def test_each_seal_of_a_changes_only_read_moves_its_position(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, settings=ReadSettings(seal_every=2))
    read.add_block([an_order(1001), an_order(1002)], position={"changed_since": "2026-10-18T10:00:00Z"})

    assert progress(store, tenant, dataset) == Position({"changed_since": "2026-10-18T10:00:00Z"}, 1)


def test_a_complete_read_is_never_cut(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT], ReadSettings(block_size=1, seal_every=1))
    read.add([an_order(1001), an_order(1002)])

    assert [result.counts.added for result in read.seal()] == [2]


# -- audit and log ---------------------------------------------------------------------------------


def test_a_sealed_version_has_one_audit_record_of_its_seal(store: Store, tenant: Context):
    [result] = read_once(store, tenant, orders(), [an_order(1001), an_order(1002)])

    assert audit_count(store, tenant, "fcon.version", str(result.version_id), "sealed") == 1


def test_record_state_is_written_with_no_audit_record(store: Store, tenant: Context):
    read_once(store, tenant, orders(), [an_order(1001), an_order(1002)])

    assert audit_count(store, tenant, "fcon.record_state") == 0


def test_a_seal_is_logged_with_its_counts(store: Store, tenant: Context, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.INFO, logger="fcon.data"):
        read_once(store, tenant, orders(), [an_order(1001)])

    assert "1 read, 1 added, 0 changed, 0 deleted, 0 unchanged" in caplog.records[-1].getMessage()


def test_a_seal_log_line_never_names_a_record_key(store: Store, tenant: Context, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.INFO, logger="fcon.data"):
        read_once(store, tenant, orders(), [an_order(98765)])

    assert "98765" not in caplog.records[-1].getMessage()


def test_a_seal_over_ten_seconds_is_a_warning(
    store: Store, tenant: Context, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    moments = iter([0.0, 10.5])
    monkeypatch.setattr(sealing, "_timer", lambda: next(moments))
    with caplog.at_level(logging.INFO, logger="fcon.data"):
        read_once(store, tenant, orders(), [an_order(1001)])

    assert caplog.records[-1].levelno == logging.WARNING


# -- moves (decision 8) ----------------------------------------------------------------------------


def first_read_of_three(store: Store, tenant: Context, dataset: Dataset) -> UUID:
    [result] = read_once(store, tenant, dataset, [an_order(1001), an_order(1002), an_order(1003)])
    return result.partition_id


def test_a_record_read_in_another_slice_is_a_change_there(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    assert (result.name, result.number, result.counts) == (
        "Shop 12 · 19 Oct 2026",
        1,
        Counts(records_read=1, changed=1),
    )


def test_the_slice_a_record_left_gets_no_version(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)

    read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    assert versions_of_dataset(store, tenant, dataset) == 2


def test_a_moved_records_state_is_in_its_new_slice(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    assert [row.partition_id for row in record_states(store, tenant, dataset) if row.key == "1002"] == [
        result.partition_id
    ]


def test_a_moved_record_says_the_slice_it_left_in_its_block(store: Store, tenant: Context):
    dataset = orders()
    old_slice = first_read_of_three(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    [block] = blocks_of(store, tenant, result.version_id)
    assert [record.moved_from for record in decode_records(block.data)] == [old_slice]


@dataclass(frozen=True)
class MovedFrom:
    moved_from_partition_ids: list[UUID]


def test_a_version_lists_the_slices_its_records_moved_from(store: Store, tenant: Context):
    dataset = orders()
    old_slice = first_read_of_three(store, tenant, dataset)

    [result] = read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            MovedFrom,
            "SELECT moved_from_partition_ids FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": result.version_id},
        )
    assert row is not None
    assert row.moved_from_partition_ids == [old_slice]


def test_a_record_new_to_the_dataset_moved_from_nowhere(store: Store, tenant: Context):
    dataset = orders()

    [result] = read_once(store, tenant, dataset, [an_order(1002)])

    [block] = blocks_of(store, tenant, result.version_id)
    assert [record.moved_from for record in decode_records(block.data)] == [None]


# -- a dataset read from a table: a key stays its row's (#94, design decision 2) ------------------------

BY_STORE = Scheme((Field("store", "value", "store"),))
HELD = "key 1001 is already store-01's; make keys unique per store, e.g. a key field that includes the store"


def stores(*rows: str) -> Dataset:
    names = rows or ("store-01", "store-02")
    return Dataset(id=new_id(), key_field="order_id", scheme=BY_STORE, row_field="store", row_names=names)


def a_sale(store: str, amount: str = "10.00", order_id: int = 1001) -> dict[str, object]:
    return {"order_id": order_id, "store": store, "amount": Decimal(amount)}


def test_a_key_another_row_holds_is_refused_at_read_time(store: Store, tenant: Context):
    dataset = stores()
    read_once(store, tenant, dataset, [a_sale("store-01")], [{"store": "store-01"}])
    read = start_read(store, tenant, dataset, [{"store": "store-02"}])

    refused = read.add_block([a_sale("store-02", "20.00"), a_sale("store-02", order_id=1002)])

    assert [(each.key, each.reason) for each in refused] == [("1001", HELD)]
    assert read.seal()[0].counts.added == 1  # 1002 only


def test_a_key_another_rows_read_sealed_first_stays_that_rows(store: Store, tenant: Context):
    dataset = stores()
    first = start_read(store, tenant, dataset, [{"store": "store-01"}])
    second = start_read(store, tenant, dataset, [{"store": "store-02"}])
    first.add_block([a_sale("store-01")])
    second.add_block([a_sale("store-02", "20.00")])  # neither is sealed yet: both read 1001 as new

    (sealed_first,) = first.seal()
    (result,) = second.seal()

    assert (result.counts.added, result.counts.changed) == (0, 0)
    assert [(state.key, state.partition_id) for state in record_states(store, tenant, dataset)] == [
        ("1001", sealed_first.partition_id)
    ]


def test_a_key_held_by_a_store_no_longer_in_the_table_moves_at_read_time(store: Store, tenant: Context):
    dataset = stores()
    read_once(store, tenant, dataset, [a_sale("store-01")], [{"store": "store-01"}])
    renamed = replace(dataset, row_names=("store-02",))
    read = start_read(store, tenant, renamed, [{"store": "store-02"}])

    refused = read.add_block([a_sale("store-02", "20.00")])

    assert (refused, read.seal()[0].counts.changed) == ([], 1)


def test_a_key_held_by_a_store_no_longer_in_the_table_moves_at_seal_time(store: Store, tenant: Context):
    dataset = stores()
    first = start_read(store, tenant, dataset, [{"store": "store-01"}])
    first.add_block([a_sale("store-01")])
    second = start_read(store, tenant, replace(dataset, row_names=("store-02",)), [{"store": "store-02"}])
    second.add_block([a_sale("store-02", "20.00")])
    first.seal()

    (result,) = second.seal()

    assert result.counts.changed == 1


def test_a_complete_read_whose_every_record_another_store_holds_says_so_when_refused_as_empty(
    store: Store, tenant: Context
):
    dataset = stores()
    read_once(store, tenant, dataset, [a_sale("store-01")], [{"store": "store-01"}])
    read = start_read(store, tenant, dataset, [{"store": "store-02"}])
    read.add_block([a_sale("store-02", "20.00")])

    with pytest.raises(EmptySliceError) as refused:
        read.seal()

    assert str(refused.value) == (
        'the read kept no records for the slice "Store store-02": every key it read is another '
        "store's,"
        " and it would empty the slice"
    )


def test_a_record_refused_as_another_stores_is_not_counted_as_read(store: Store, tenant: Context):
    dataset = stores()
    read_once(store, tenant, dataset, [a_sale("store-01")], [{"store": "store-01"}])
    read = start_read(store, tenant, dataset, [{"store": "store-02"}])
    read.add_block([a_sale("store-02", "20.00"), a_sale("store-02", order_id=1002)])

    (result,) = read.seal()

    assert (result.counts.records_read, result.counts.added) == (1, 1)


def test_a_key_stored_before_the_dataset_was_read_from_a_table_moves_to_the_store_that_reads_it(
    store: Store, tenant: Context
):
    dataset = stores()
    read_once(store, tenant, replace(dataset, scheme=Scheme(()), row_field=None), [a_sale("store-01")], [{}])
    read = start_read(store, tenant, dataset, [{"store": "store-02"}])

    refused = read.add_block([a_sale("store-02", "20.00")])

    assert (refused, read.seal()[0].counts.changed) == ([], 1)


# -- when a sealed read started (events-and-readiness, design decision 6) ------------------------------


@dataclass(frozen=True)
class LastRead:
    last_read_at: datetime | None


def progress_read_at(store: Store, tenant: Context, dataset: Dataset) -> datetime | None:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            LastRead,
            "SELECT last_read_at FROM fcon.dataset_progress"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": dataset.id},
        )
    assert row is not None
    return row.last_read_at


def slices_read_at(store: Store, tenant: Context, dataset: Dataset) -> list[datetime | None]:
    with store.transaction(tenant) as tx:
        rows = tx.fetch_all(
            LastRead,
            "SELECT last_read_at FROM fcon.partition"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s ORDER BY values_key",
            {"dataset_id": dataset.id},
        )
    return [row.last_read_at for row in rows]


def a_read_started_at(store: Store, tenant: Context, dataset: Dataset, records: list[dict[str, object]]) -> datetime:
    """Starts a read of `records`, seals it, and gives when it started."""
    read = start_read(store, tenant, dataset)
    read.add(records)
    read.seal()
    return read.started_at


def test_a_seal_keeps_when_its_read_started_on_the_datasets_progress(store: Store, tenant: Context):
    dataset = orders()

    started = a_read_started_at(store, tenant, dataset, [an_order(1001)])

    assert progress_read_at(store, tenant, dataset) == started


def test_a_seal_that_stores_nothing_keeps_when_its_read_started_on_its_slices(store: Store, tenant: Context):
    dataset = orders()
    three_orders(store, tenant, dataset)

    started = a_read_started_at(store, tenant, dataset, [an_order(1001), an_order(1002, day="2026-10-19")])

    assert slices_read_at(store, tenant, dataset) == [started, started]


def test_a_slice_the_read_had_no_version_of_keeps_its_last_read(store: Store, tenant: Context):
    dataset = orders()
    first = a_read_started_at(store, tenant, dataset, [an_order(1001)])

    second = a_read_started_at(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    assert slices_read_at(store, tenant, dataset) == [first, second]


def test_a_read_that_started_earlier_never_moves_the_datasets_last_read_back(store: Store, tenant: Context):
    dataset = orders()
    earlier = start_read(store, tenant, dataset)
    earlier.add([an_order(1001)])
    later = a_read_started_at(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    earlier.seal()

    assert progress_read_at(store, tenant, dataset) == later


def test_a_read_that_started_earlier_never_moves_a_slices_last_read_back(store: Store, tenant: Context):
    # The earlier read sealed its first day partway; a later read of that day sealed before it (adversarial A17).
    dataset = orders()
    earlier = a_read_sealed_partway(store, tenant, dataset)
    later = a_read_started_at(store, tenant, dataset, [an_order(1001)])

    earlier.seal()

    assert slices_read_at(store, tenant, dataset) == [later, earlier.started_at]


@pytest.fixture
def clock() -> FixedClock:
    # Tomorrow (UTC): the audit log's partitions are made ahead from today.
    return FixedClock(datetime.combine(datetime.now(UTC).date() + timedelta(days=1), time(6), UTC))


@pytest.fixture
def timed_store(store_source: ConnectionSource, clock: FixedClock) -> Store:
    return Store(store_source, clock, new_id)


def test_a_read_that_found_nothing_keeps_when_it_started_on_the_datasets_progress(
    timed_store: Store, tenant: Context, clock: FixedClock
):
    dataset = orders()
    read = start_read(timed_store, tenant, dataset)
    started = clock.at
    clock.at += timedelta(minutes=5)

    read.seal()

    assert progress_read_at(timed_store, tenant, dataset) == started


def test_a_read_that_found_nothing_and_started_earlier_never_moves_the_datasets_last_read_back(
    timed_store: Store, tenant: Context, clock: FixedClock
):
    dataset = orders()
    earlier = start_read(timed_store, tenant, dataset)
    clock.at += timedelta(minutes=5)
    later = start_read(timed_store, tenant, dataset)
    later.seal()

    earlier.seal()

    assert progress_read_at(timed_store, tenant, dataset) == clock.at


def test_a_seal_of_a_read_nobody_says_the_start_of_keeps_no_last_read(store: Store, tenant: Context):
    dataset = orders()
    start_read(store, tenant, dataset)

    with store.transaction(tenant) as tx:
        sealing.seal_in(tx, dataset, new_id())

    assert progress_read_at(store, tenant, dataset) is None


def test_a_slow_read_is_dated_by_its_start_not_its_first_block(timed_store: Store, tenant: Context, clock: FixedClock):
    dataset = orders()
    read = start_read(timed_store, tenant, dataset)
    started = clock.at
    clock.at += timedelta(minutes=5)
    read.add([an_order(1001)])

    read.seal()

    assert (progress_read_at(timed_store, tenant, dataset), slices_read_at(timed_store, tenant, dataset)) == (
        started,
        [started],
    )


def a_read_sealed_partway(store: Store, tenant: Context, dataset: Dataset) -> Read:
    """A changes-only read that sealed its first slice when its candidates reached the limit, then read another."""
    read = start_read(store, tenant, dataset, settings=ReadSettings(block_size=1, seal_every=2))
    read.add([an_order(1001), an_order(1002), an_order(1003, day="2026-10-19")])
    return read


def test_a_seal_partway_through_a_read_leaves_the_datasets_last_read(store: Store, tenant: Context):
    dataset = orders()

    a_read_sealed_partway(store, tenant, dataset)

    assert progress_read_at(store, tenant, dataset) is None


def test_a_seal_partway_through_a_read_leaves_its_slices_last_read(store: Store, tenant: Context):
    dataset = orders()

    a_read_sealed_partway(store, tenant, dataset)

    assert slices_read_at(store, tenant, dataset) == [None, None]


def test_a_slice_sealed_partway_keeps_when_the_read_started_once_the_read_is_sealed(store: Store, tenant: Context):
    dataset = orders()
    read = a_read_sealed_partway(store, tenant, dataset)

    read.seal()

    assert slices_read_at(store, tenant, dataset) == [read.started_at, read.started_at]


def test_a_sealed_version_keeps_when_its_read_started_not_its_first_record(
    timed_store: Store, tenant: Context, clock: FixedClock
):
    read = start_read(timed_store, tenant, orders())
    started = clock.at
    clock.at += timedelta(minutes=5)
    read.add([an_order(1001)])

    [result] = read.seal()

    with timed_store.transaction(tenant) as tx:
        row = tx.fetch_one(
            LastRead,
            "SELECT read_started_at AS last_read_at FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": result.version_id},
        )
    assert row == LastRead(started)
