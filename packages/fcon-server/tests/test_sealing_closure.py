"""A source closing a period: the time a read's blocks closed through, kept per dataset when the read seals (webhooks decision 7).

A block may say its source closed through a time; the read keeps the latest on its open versions,
and its seal moves the dataset's row in `fcon.dataset_closure` forward to it, never back. A read
that is cleaned up, never sealed, closes nothing.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from fcon_sdk.boundary.blocks import latest
from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.data.reading import ReadSettings, start_read
from fcon_server.data.sealing import seal_in
from fcon_server.data.versions import Dataset
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

MIDNIGHT = datetime(2026, 10, 19, tzinfo=UTC)
NOON = datetime(2026, 10, 18, 12, tzinfo=UTC)
ORDER = {"order_id": 1001, "ordered_at": "2026-10-18T09:30:00+00:00", "amount": Decimal("10.00")}


def orders() -> Dataset:
    return Dataset(id=new_id(), key_field="order_id", scheme=Scheme((Field("day", "day", "ordered_at"),)))


@dataclass(frozen=True)
class _Closure:
    closed_through: datetime
    created_by: str


def closure(store: Store, tenant: Context, dataset: Dataset) -> _Closure | None:
    with store.transaction(tenant) as tx:
        return tx.fetch_one(
            _Closure,
            "SELECT closed_through, created_by FROM fcon.dataset_closure"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": dataset.id},
        )


def read_closing(store: Store, tenant: Context, dataset: Dataset, *closed: datetime | None) -> None:
    """A changes-only read of one order a block, each block closing through the time given, then sealed."""
    read = start_read(store, tenant, dataset)
    for each in closed:
        read.add_block([ORDER], closed_through=each)
    read.seal()


def test_a_sealed_read_closes_its_dataset_through_the_time_its_block_said(store: Store, tenant: Context):
    dataset = orders()

    read_closing(store, tenant, dataset, MIDNIGHT)

    found = closure(store, tenant, dataset)
    assert found is not None and found.closed_through == MIDNIGHT


def test_a_read_keeps_the_latest_time_its_blocks_said(store: Store, tenant: Context):
    dataset = orders()

    read_closing(store, tenant, dataset, MIDNIGHT, NOON, None)

    found = closure(store, tenant, dataset)
    assert found is not None and found.closed_through == MIDNIGHT


def test_a_later_read_closing_an_earlier_time_leaves_the_closure_where_it_was(store: Store, tenant: Context):
    dataset = orders()
    read_closing(store, tenant, dataset, MIDNIGHT)

    read_closing(store, tenant, dataset, NOON)

    found = closure(store, tenant, dataset)
    assert found is not None and found.closed_through == MIDNIGHT


def test_a_later_read_closing_a_later_time_moves_the_closure_forward(store: Store, tenant: Context):
    dataset = orders()
    read_closing(store, tenant, dataset, NOON)

    read_closing(store, tenant, dataset, MIDNIGHT)

    found = closure(store, tenant, dataset)
    assert found is not None and found.closed_through == MIDNIGHT


def test_a_read_whose_blocks_close_nothing_keeps_no_closure(store: Store, tenant: Context):
    dataset = orders()

    read_closing(store, tenant, dataset, None)

    assert closure(store, tenant, dataset) is None


def test_an_empty_read_whose_last_block_closes_a_time_closes_the_dataset(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset)
    read.add_block([], closed_through=MIDNIGHT)

    read.seal()

    found = closure(store, tenant, dataset)
    assert found is not None and found.closed_through == MIDNIGHT


def test_an_empty_closing_block_after_a_seal_partway_closes_the_dataset(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, settings=ReadSettings(seal_every=1))
    read.add_block([ORDER])  # its one candidate seals the read partway
    read.add_block([], closed_through=MIDNIGHT)

    read.seal()

    found = closure(store, tenant, dataset)
    assert found is not None and found.closed_through == MIDNIGHT


def test_an_empty_read_of_its_own_slice_sealed_by_another_task_closes_the_dataset(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset)
    read.home = {"day": "2026-10-18"}  # a read task's slice
    read.add_block([], closed_through=MIDNIGHT)

    with store.transaction(tenant) as tx:  # a seal task seals it, without the read in hand
        seal_in(tx, dataset, read.read_id)

    found = closure(store, tenant, dataset)
    assert found is not None and found.closed_through == MIDNIGHT


def test_a_read_cleaned_up_closes_nothing(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset)
    read.add_block([ORDER], closed_through=MIDNIGHT)

    read.clean_up()

    assert closure(store, tenant, dataset) is None


def test_a_closure_is_written_by_whoever_sealed_it(store: Store, tenant: Context):
    dataset = orders()

    read_closing(store, tenant, dataset, MIDNIGHT)

    found = closure(store, tenant, dataset)
    assert found is not None and found.created_by == tenant.actor


@pytest.mark.parametrize(
    ("known", "said", "kept"),
    [
        (None, NOON, NOON),
        (NOON, None, NOON),
        (NOON, MIDNIGHT, MIDNIGHT),
        (MIDNIGHT, NOON, MIDNIGHT),
        (None, None, None),
    ],
    ids=["first", "none-said", "later", "earlier", "never"],
)
def test_the_latest_of_two_times_is_kept(known: datetime | None, said: datetime | None, kept: datetime | None):
    assert latest(known, said) == kept
