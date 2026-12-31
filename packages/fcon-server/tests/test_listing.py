"""What the `fcon data` commands show (stored-versions, design decision 12): versions, their records, a record now.

Content as of an earlier commit is the snapshot's, not shown here.
"""

from decimal import Decimal
from uuid import UUID

import pytest

from fcon_sdk.core.partitions import Field, Scheme, Values
from fcon_server.data.listing import (
    RecordNow,
    VersionRecord,
    record_now,
    slices_with_versions,
    version_records,
)
from fcon_server.data.reading import ReadSettings, start_read
from fcon_server.data.sealing import SliceResult
from fcon_server.data.snapshot import VersionLostError
from fcon_server.data.versions import Counts, Dataset
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

BY_SHOP_AND_DAY = Scheme((Field("shop", "value", "shop"), Field("day", "day", "ordered_at")))
SHOP_12_ON_18_OCT: Values = {"shop": 12, "day": "2026-10-18"}


def an_order(order_id: int, amount: str = "10.00", day: str = "2026-10-18") -> dict[str, object]:
    return {"order_id": order_id, "shop": 12, "ordered_at": f"{day}T09:30:00+00:00", "amount": Decimal(amount)}


def orders() -> Dataset:
    return Dataset(id=new_id(), key_field="order_id", scheme=BY_SHOP_AND_DAY)


def read_once(
    store: Store,
    tenant: Context,
    dataset: Dataset,
    records: list[dict[str, object]],
    slices: list[Values] | None = None,
) -> SliceResult:
    read = start_read(store, tenant, dataset, slices)
    read.add(records)
    [result] = read.seal()
    return result


def stored(result: SliceResult) -> UUID:
    assert result.version_id is not None
    return result.version_id


def remove_blocks(store: Store, tenant: Context, version_id: UUID) -> None:
    with store.transaction(tenant) as tx:
        tx.execute(
            "DELETE FROM fcon.record_block WHERE tenant_id = %(tenant_id)s AND version_id = %(id)s", {"id": version_id}
        )


def is_lost(store: Store, tenant: Context, dataset: Dataset) -> list[bool]:
    return [
        version.state == "lost" for shown in slices_with_versions(store, tenant, dataset) for version in shown.versions
    ]


def test_a_version_whose_records_are_gone_is_marked_lost_when_its_records_are_listed(store: Store, tenant: Context):
    dataset = orders()
    version_id = stored(read_once(store, tenant, dataset, [an_order(1001)]))
    remove_blocks(store, tenant, version_id)

    with pytest.raises(VersionLostError, match="version 1 .* is lost"):
        version_records(store, tenant, dataset, version_id)

    assert is_lost(store, tenant, dataset) == [True]


def test_a_record_whose_last_version_is_lost_is_refused_naming_it(store: Store, tenant: Context):
    dataset = orders()
    version_id = stored(read_once(store, tenant, dataset, [an_order(1001)]))
    remove_blocks(store, tenant, version_id)

    with pytest.raises(VersionLostError, match="is lost: its stored records are gone"):
        record_now(store, tenant, dataset, "1001")


def test_a_dataset_shows_each_slice_with_its_versions(store: Store, tenant: Context):
    dataset = orders()
    read_once(store, tenant, dataset, [an_order(1001), an_order(1002)])
    read_once(store, tenant, dataset, [an_order(1002, "12.00")])

    [shown] = slices_with_versions(store, tenant, dataset)

    assert (shown.name, [(v.number, v.commit_number, v.kind, v.counts) for v in shown.versions]) == (
        "Shop 12 · 18 Oct 2026",
        [
            (1, 1, "changes_only", Counts(records_read=2, added=2)),
            (2, 2, "changes_only", Counts(records_read=1, changed=1)),
        ],
    )


def test_a_slice_whose_reads_changed_nothing_shows_no_versions(store: Store, tenant: Context):
    dataset = orders()
    read_once(store, tenant, dataset, [an_order(1001)])
    read_once(store, tenant, dataset, [an_order(1001, day="2026-10-19")])
    read_once(store, tenant, dataset, [an_order(1001)])

    shown = slices_with_versions(store, tenant, dataset)

    assert [(s.name, len(s.versions)) for s in shown] == [("Shop 12 · 18 Oct 2026", 2), ("Shop 12 · 19 Oct 2026", 1)]


def test_an_open_read_is_not_shown_as_a_version(store: Store, tenant: Context):
    dataset = orders()
    start_read(store, tenant, dataset, [SHOP_12_ON_18_OCT])

    [shown] = slices_with_versions(store, tenant, dataset)

    assert shown.versions == []


def test_a_version_shows_its_records_added(store: Store, tenant: Context):
    dataset = orders()
    result = read_once(store, tenant, dataset, [an_order(1001), an_order(1002)])

    assert version_records(store, tenant, dataset, stored(result)) == [
        VersionRecord("1001", "added"),
        VersionRecord("1002", "added"),
    ]


def test_a_version_shows_its_records_changed_and_deleted(store: Store, tenant: Context):
    dataset = orders()
    read_once(store, tenant, dataset, [an_order(1001), an_order(1002), an_order(1003)])
    read = start_read(store, tenant, dataset)
    read.add([an_order(1002, "12.00")])
    read.add_deletes(["1003"])
    [result] = read.seal()

    assert version_records(store, tenant, dataset, stored(result)) == [
        VersionRecord("1002", "changed"),
        VersionRecord("1003", "deleted"),
    ]


def test_a_record_shows_its_slice_last_change_and_content(store: Store, tenant: Context):
    dataset = orders()
    read_once(store, tenant, dataset, [an_order(1001), an_order(1002)])
    read_once(store, tenant, dataset, [an_order(1002, "12.00")])

    shown = record_now(store, tenant, dataset, "1002")

    assert shown == RecordNow(
        key="1002",
        slice_name="Shop 12 · 18 Oct 2026",
        version_number=2,
        commit_number=2,
        is_present=True,
        fields=an_order(1002, "12.00"),
    )


def test_a_moved_record_shows_its_new_slice(store: Store, tenant: Context):
    dataset = orders()
    read_once(store, tenant, dataset, [an_order(1002)])
    read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    shown = record_now(store, tenant, dataset, "1002")

    assert shown is not None
    assert (shown.slice_name, shown.version_number) == ("Shop 12 · 19 Oct 2026", 1)


def test_a_removed_record_says_so(store: Store, tenant: Context):
    dataset = orders()
    read_once(store, tenant, dataset, [an_order(1001), an_order(1003)])
    gone = start_read(store, tenant, dataset)
    gone.add_deletes(["1003"])
    gone.seal()

    shown = record_now(store, tenant, dataset, "1003")

    assert shown is not None
    assert (shown.is_present, shown.version_number) == (False, 2)


def test_a_record_the_dataset_never_had_is_none(store: Store, tenant: Context):
    assert record_now(store, tenant, orders(), "1001") is None


def test_a_version_shows_a_record_read_twice_once(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, settings=ReadSettings(block_size=1))
    read.add([an_order(1001, "10.00"), an_order(1001, "12.00")])
    [result] = read.seal()

    assert version_records(store, tenant, dataset, stored(result)) == [VersionRecord("1001", "added")]
