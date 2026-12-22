"""Deletes said by a changes-only read (events-and-readiness, design decision 4): an event seal's deleted records.

A full event saying its record was deleted, and a key a fetch did not find, delete the record:
the read writes a delete of the key into the version of the slice the key is in, and the seal
marks the record gone, counted deleted. A key the dataset does not hold is nothing to delete.
"""

from dataclasses import dataclass

import pytest

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.data.blocks import decode_records
from fcon_server.data.reading import start_read
from fcon_server.data.sealing import SliceResult
from fcon_server.data.versions import Dataset
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

BY_BUCKET = Scheme((Field("bucket", "bucket", buckets=4),))


def orders() -> Dataset:
    return Dataset(id=new_id(), key_field="order_id", scheme=BY_BUCKET)


def read_and_sealed(
    store: Store, tenant: Context, dataset: Dataset, records: list[dict[str, object]], deleted: list[str]
) -> list[SliceResult]:
    read = start_read(store, tenant, dataset)
    if records:
        read.add_block(records)
    read.add_deletes(deleted)
    return read.seal()


@dataclass(frozen=True)
class State:
    key: str
    is_present: bool


def states(store: Store, tenant: Context, dataset: Dataset) -> list[State]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(
            State,
            "SELECT key, is_present FROM fcon.record_state"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s ORDER BY key",
            {"dataset_id": dataset.id},
        )


@dataclass(frozen=True)
class Data:
    data: bytes


def records_of(store: Store, tenant: Context, result: SliceResult) -> list[tuple[object, bool]]:
    with store.transaction(tenant) as tx:
        blocks = tx.fetch_all(
            Data,
            "SELECT data FROM fcon.record_block WHERE tenant_id = %(tenant_id)s AND version_id = %(version_id)s"
            " AND kind = 'records' ORDER BY number",
            {"version_id": result.version_id},
        )
    return [(each.fields["order_id"], each.is_deleted) for block in blocks for each in decode_records(block.data)]


def test_a_delete_marks_the_record_gone(store: Store, tenant: Context):
    dataset = orders()
    read_and_sealed(store, tenant, dataset, [{"order_id": 1001}], [])

    read_and_sealed(store, tenant, dataset, [], ["1001"])

    assert states(store, tenant, dataset) == [State("1001", False)]


def test_a_delete_is_counted_deleted_in_its_version(store: Store, tenant: Context):
    dataset = orders()
    read_and_sealed(store, tenant, dataset, [{"order_id": 1001}], [])

    [result] = read_and_sealed(store, tenant, dataset, [], ["1001"])

    assert (result.counts.deleted, result.version_id is not None) == (1, True)


def test_a_delete_is_kept_as_a_delete_record_of_its_key(store: Store, tenant: Context):
    dataset = orders()
    read_and_sealed(store, tenant, dataset, [{"order_id": 1001}], [])

    [result] = read_and_sealed(store, tenant, dataset, [], ["1001"])

    assert records_of(store, tenant, result) == [("1001", True)]


def test_a_delete_of_a_key_the_dataset_does_not_hold_stores_no_version(store: Store, tenant: Context):
    dataset = orders()

    results = read_and_sealed(store, tenant, dataset, [], ["1001"])

    assert ([result.version_id for result in results], states(store, tenant, dataset)) == ([], [])


def test_a_delete_of_a_record_already_gone_changes_nothing(store: Store, tenant: Context):
    dataset = orders()
    read_and_sealed(store, tenant, dataset, [{"order_id": 1001}], [])
    read_and_sealed(store, tenant, dataset, [], ["1001"])

    results = read_and_sealed(store, tenant, dataset, [{"order_id": 1002}], ["1001"])

    assert sum(result.counts.deleted for result in results) == 0


def test_a_record_and_a_delete_of_another_key_seal_together(store: Store, tenant: Context):
    dataset = orders()
    read_and_sealed(store, tenant, dataset, [{"order_id": 1001}], [])

    read_and_sealed(store, tenant, dataset, [{"order_id": 1002}], ["1001"])

    assert states(store, tenant, dataset) == [State("1001", False), State("1002", True)]
