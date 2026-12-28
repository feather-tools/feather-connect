"""A key alone of a dataset split by a field's value goes to the dataset's whole slice (several-triggers, decision 4).

A polled dataset that takes events by key notes the tickets of every answer. A key whose record is
not there to say its slice, a "not there" answer or a key listed with no record kept, is noted in
the whole slice, its values empty; a record found goes to its own value's slice.
"""

from dataclasses import dataclass
from uuid import UUID

import pytest

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.data import snapshot
from fcon_server.data.listing import record_now
from fcon_server.data.missing import missing_keys
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

BY_SHOP = Scheme((Field("shop", "value", "shop"),))


def orders() -> Dataset:
    """A dataset split by shop whose reads may overlap: it takes events by key beside its cursor."""
    return Dataset(id=new_id(), key_field="order_id", scheme=BY_SHOP, is_pushed=True)


@dataclass(frozen=True)
class Noted:
    is_present: bool
    values: dict[str, object]


def noted(store: Store, tenant: Context, dataset: Dataset, key: str = "1001") -> Noted | None:
    """Whether the hub holds the key, and the values of the slice its state is kept in."""
    with store.transaction(tenant) as tx:
        return tx.fetch_one(
            Noted,
            'SELECT s.is_present, p."values" FROM fcon.record_state s'
            " JOIN fcon.partition p ON p.tenant_id = s.tenant_id AND p.id = s.partition_id"
            " WHERE s.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s"
            " AND s.dataset_id = %(dataset_id)s AND s.key = %(key)s",
            {"dataset_id": dataset.id, "key": key},
        )


def test_a_key_never_held_found_not_there_is_noted_in_the_whole_slice(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, way="fetch")
    read.add_deletes(["1001"])

    read.seal()

    assert noted(store, tenant, dataset) == Noted(is_present=False, values={})


def test_a_record_found_with_its_key_listed_goes_to_its_values_slice(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, way="fetch")
    read.add_block([{"order_id": 1001, "shop": "A"}], read_keys=["1001"])

    read.seal()

    found = record_now(store, tenant, dataset, "1001")
    assert found is not None and found.slice_name == "Shop A"


def test_a_key_listed_with_no_record_kept_is_noted_in_the_whole_slice(store: Store, tenant: Context):
    dataset = orders()
    read = start_read(store, tenant, dataset, way="fetch")
    read.add_block([], read_keys=["1001"])

    [result] = read.seal()

    assert result.name == "All"


# -- the newest answer wins across the whole slice and a value's slice (ADR 0053, ADR 0061) --------------


def shop_a(status: str) -> dict[str, object]:
    return {"order_id": 1001, "shop": "A", "status": status}


def test_a_not_there_answered_before_a_poll_asked_loses_sealed_first(store: Store, tenant: Context):
    dataset = orders()
    gone = start_read(store, tenant, dataset, way="fetch")
    gone.add_deletes(["1001"])
    poll = start_read(store, tenant, dataset)
    poll.add_block([shop_a("paid")])
    gone.seal()

    poll.seal()

    assert noted(store, tenant, dataset) == Noted(is_present=True, values={"shop": "A"})


def test_a_not_there_answered_before_a_poll_asked_loses_sealed_last(store: Store, tenant: Context):
    dataset = orders()
    gone = start_read(store, tenant, dataset, way="fetch")
    gone.add_deletes(["1001"])
    poll = start_read(store, tenant, dataset)
    poll.add_block([shop_a("paid")])
    poll.seal()

    gone.seal()

    assert noted(store, tenant, dataset) == Noted(is_present=True, values={"shop": "A"})


def test_a_not_there_asked_after_a_polls_answer_wins_sealed_first(store: Store, tenant: Context):
    dataset = orders()
    poll = start_read(store, tenant, dataset)
    poll.add_block([shop_a("paid")])
    gone = start_read(store, tenant, dataset, way="fetch")
    gone.add_deletes(["1001"])
    gone.seal()

    poll.seal()

    found = noted(store, tenant, dataset)
    assert found is not None and not found.is_present


def test_a_not_there_asked_after_a_polls_answer_wins_sealed_last(store: Store, tenant: Context):  # the race of ADR 0061
    dataset = orders()
    poll = start_read(store, tenant, dataset)
    poll.add_block([shop_a("paid")])
    gone = start_read(store, tenant, dataset, way="fetch")
    gone.add_deletes(["1001"])
    poll.seal()

    gone.seal()

    found = noted(store, tenant, dataset)
    assert found is not None and not found.is_present


def test_a_record_held_in_a_values_slice_and_found_not_there_is_deleted_from_that_slice(store: Store, tenant: Context):
    dataset = orders()
    poll = start_read(store, tenant, dataset)
    poll.add_block([shop_a("paid")])
    poll.seal()
    gone = start_read(store, tenant, dataset, way="fetch")
    gone.add_deletes(["1001"])

    gone.seal()

    assert noted(store, tenant, dataset) == Noted(is_present=False, values={"shop": "A"})


# -- a key's answers in two slices are delivered in order (ADR 0061 point 4) ----------------------------
#
# A "not there" noted in the whole slice while the poll's record was in flight to shop A is sealed in a
# version of the whole slice: its delivery must wait behind shop A's, as a moved record's does, else the
# delete may land before the record it deletes and the older answer win at the destination.


@dataclass(frozen=True)
class Version:
    values: dict[str, object]
    moved_from: list[dict[str, object]]


_VERSIONS = """
    SELECT p."values",
        coalesce((SELECT array_agg(o."values" ORDER BY o."values"::text) FROM fcon.partition o
            WHERE o.tenant_id = %(tenant_id)s AND o.id = ANY(v.moved_from_partition_ids)), '{}') AS moved_from
    FROM fcon.version v JOIN fcon.partition p ON p.tenant_id = v.tenant_id AND p.id = v.partition_id
    WHERE v.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s AND v.dataset_id = %(dataset_id)s
        AND v.state = 'sealed'
    ORDER BY v.commit_number
"""


def sealed_versions(store: Store, tenant: Context, dataset: Dataset) -> list[Version]:
    """Each sealed version of the dataset in commit order: its slice's values, and those of the slices it moved from."""
    with store.transaction(tenant) as tx:
        return tx.fetch_all(Version, _VERSIONS, {"dataset_id": dataset.id})


def test_a_delete_in_the_whole_slice_of_a_record_held_in_a_values_slice_is_moved_from_it(store: Store, tenant: Context):
    dataset = orders()
    poll = start_read(store, tenant, dataset)
    poll.add_block([shop_a("paid")])
    gone = start_read(store, tenant, dataset, way="fetch")
    gone.add_deletes(["1001"])
    poll.seal()

    gone.seal()

    assert sealed_versions(store, tenant, dataset)[-1] == Version(values={}, moved_from=[{"shop": "A"}])


def test_a_delete_in_the_whole_slice_moves_its_record_there(store: Store, tenant: Context):
    """So the record found again in shop A waits behind the delete the whole slice sent."""
    dataset = orders()
    poll = start_read(store, tenant, dataset)
    poll.add_block([shop_a("paid")])
    gone = start_read(store, tenant, dataset, way="fetch")
    gone.add_deletes(["1001"])
    poll.seal()

    gone.seal()

    assert noted(store, tenant, dataset) == Noted(is_present=False, values={})


def test_a_record_found_again_in_a_values_slice_after_a_delete_in_the_whole_slice_is_moved_from_it(
    store: Store, tenant: Context
):
    dataset = orders()
    poll = start_read(store, tenant, dataset)
    poll.add_block([shop_a("paid")])
    gone = start_read(store, tenant, dataset, way="fetch")
    gone.add_deletes(["1001"])
    poll.seal()
    gone.seal()
    again = start_read(store, tenant, dataset)
    again.add_block([shop_a("shipped")])

    again.seal()

    assert sealed_versions(store, tenant, dataset)[-1] == Version(values={"shop": "A"}, moved_from=[{}])


# -- a slice's snapshot follows the seal's own word on where a record moved from (ADR 0061) --------------------


@dataclass(frozen=True)
class Slice:
    id: UUID
    values: dict[str, object]


def slice_ids(store: Store, tenant: Context, dataset: Dataset) -> dict[str, UUID]:
    """Each slice of the dataset by its shop, the whole slice as "All"."""
    with store.transaction(tenant) as tx:
        found = tx.fetch_all(
            Slice,
            'SELECT id, "values" FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s',
            {"dataset_id": dataset.id},
        )
    return {str(each.values.get("shop", "All")): each.id for each in found}


def held_now(store: Store, tenant: Context, dataset: Dataset, shop: str) -> list[str]:
    """The keys the shop's slice holds as of the dataset's last commit."""
    with store.transaction(tenant) as tx:
        last = tx.fetch_one(
            Commit,
            "SELECT last_commit_number FROM fcon.dataset_progress WHERE tenant_id = %(tenant_id)s"
            " AND dataset_id = %(dataset_id)s",
            {"dataset_id": dataset.id},
        )
    assert last is not None
    return sorted(
        snapshot.slice_as_of(store, tenant, dataset, slice_ids(store, tenant, dataset)[shop], last.last_commit_number)
    )


@dataclass(frozen=True)
class Commit:
    last_commit_number: int


def in_shop(shop_name: str) -> dict[str, object]:
    return {"order_id": 1001, "shop": shop_name, "status": "paid"}


def test_a_record_moved_twice_while_two_reads_were_open_leaves_the_middle_slice(store: Store, tenant: Context):
    """The later read found it held in A when it read; by its seal the earlier one had moved it to B."""
    dataset = orders()
    first = start_read(store, tenant, dataset)
    first.add_block([in_shop("A")])
    first.seal()
    to_b = start_read(store, tenant, dataset)
    to_b.add_block([in_shop("B")])
    to_c = start_read(store, tenant, dataset, way="fetch")
    to_c.add_block([in_shop("C")])
    to_b.seal()

    to_c.seal()

    assert held_now(store, tenant, dataset, "B") == []


def test_a_delete_noted_in_the_whole_slice_while_a_poll_added_the_record_leaves_its_shops_slice(
    store: Store, tenant: Context
):
    dataset = orders()
    poll = start_read(store, tenant, dataset)
    poll.add_block([shop_a("paid")])
    gone = start_read(store, tenant, dataset, way="fetch")
    gone.add_deletes(["1001"])
    poll.seal()

    gone.seal()

    assert held_now(store, tenant, dataset, "A") == []


# -- a comparison through the whole slice checks every slice, one found since it began too (ADR 0061 point 1) --


def test_a_record_sealed_in_a_new_slice_before_a_comparisons_list_is_checked_when_the_list_lacks_it(
    store: Store, tenant: Context
):
    """The slices were counted before a fetch sealed order 1002 in shop B; the comparison's list came after."""
    dataset = orders()
    held = start_read(store, tenant, dataset)
    held.add_block([shop_a("paid")])
    held.seal()
    counted: list[dict[str, object]] = [{}, {"shop": "A"}]
    fetch = start_read(store, tenant, dataset, way="fetch")
    fetch.add_block([{"order_id": 1002, "shop": "B", "status": "paid"}], read_keys=["1002"])
    fetch.seal()
    comparison = start_read(store, tenant, dataset, counted, way="comparison")
    comparison.add_block([shop_a("paid")])

    with store.transaction(tenant) as tx:
        missing = missing_keys(tx, dataset, comparison.read_id, comparison.asked or 0)

    assert missing == ["1002"]
