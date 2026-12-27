"""Another tenant's stored data is never read or written (stored-versions, design § Threats; convention 11).

Each test uses one dataset id in two tenants: what one tenant reads, seals, cleans up or shows never
reaches the other's partitions, versions or record state.
"""

from collections.abc import Callable
from decimal import Decimal

import pytest

from fcon_sdk.core.partitions import Field, Scheme, Values
from fcon_server.data.listing import record_now, slices_with_versions
from fcon_server.data.reading import ReadSettings, start_read
from fcon_server.data.versions import Counts, Dataset, open_versions
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

BY_DAY = Scheme((Field("day", "day", "ordered_at"),))
ON_18_OCT: Values = {"day": "2026-10-18"}


def an_order(order_id: int) -> dict[str, object]:
    return {"order_id": order_id, "ordered_at": "2026-10-18T09:30:00+00:00", "amount": Decimal("10.00")}


def orders() -> Dataset:
    return Dataset(id=new_id(), key_field="order_id", scheme=BY_DAY)


def read_once(
    store: Store, tenant: Context, dataset: Dataset, order_ids: list[int], slices: list[Values] | None = None
):
    read = start_read(store, tenant, dataset, slices)
    read.add([an_order(order_id) for order_id in order_ids])
    return read.seal()


def test_another_tenants_record_state_is_not_compared_with(store: Store, new_tenant: Callable[[], Context]):
    dataset, one, other = orders(), new_tenant(), new_tenant()
    read_once(store, one, dataset, [1001])

    [result] = read_once(store, other, dataset, [1001])

    assert (result.number, result.counts) == (1, Counts(records_read=1, added=1))


def test_another_tenants_open_read_does_not_lock_the_slice(store: Store, new_tenant: Callable[[], Context]):
    dataset, one, other = orders(), new_tenant(), new_tenant()
    start_read(store, one, dataset, [ON_18_OCT])

    [result] = read_once(store, other, dataset, [1001], [ON_18_OCT])

    assert result.counts == Counts(records_read=1, added=1)


def test_a_complete_read_never_deletes_another_tenants_records(store: Store, new_tenant: Callable[[], Context]):
    dataset, one, other = orders(), new_tenant(), new_tenant()
    read_once(store, one, dataset, [1001, 1002])
    read_once(store, other, dataset, [1001], [ON_18_OCT])

    shown = record_now(store, one, dataset, "1002")

    assert shown is not None
    assert shown.is_present


def test_another_tenants_commit_numbers_are_its_own(store: Store, new_tenant: Callable[[], Context]):
    dataset, one, other = orders(), new_tenant(), new_tenant()
    read_once(store, one, dataset, [1001])

    [result] = read_once(store, other, dataset, [1002])

    assert result.commit_number == 1


def test_another_tenants_command_read_whose_lease_ran_out_is_never_cleaned_up(
    store: Store, new_tenant: Callable[[], Context]
):
    dataset, one, other = orders(), new_tenant(), new_tenant()
    killed = start_read(store, one, dataset, [ON_18_OCT], ReadSettings(lease_s=0))

    start_read(store, other, dataset, [ON_18_OCT])

    with store.transaction(one) as tx:
        assert [version.state for version in open_versions(tx, killed.read_id)] == ["open"]


def test_another_tenants_versions_are_never_shown(store: Store, new_tenant: Callable[[], Context]):
    dataset, one, other = orders(), new_tenant(), new_tenant()
    read_once(store, one, dataset, [1001])

    assert slices_with_versions(store, other, dataset) == []


def test_another_tenants_record_is_never_shown(store: Store, new_tenant: Callable[[], Context]):
    dataset, one, other = orders(), new_tenant(), new_tenant()
    read_once(store, one, dataset, [1001])

    assert record_now(store, other, dataset, "1001") is None
