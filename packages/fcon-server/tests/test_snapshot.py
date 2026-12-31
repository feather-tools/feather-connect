"""The current-state snapshot (stored-versions, design decisions 8 and 9): a slice as of commit N.

A slice is read as of N from its newest base at or below N plus the tail of sealed versions above
it, and the moves out of it; compaction builds a new base and swaps it in whole; a pin keeps a
replaced base that reading as of the pinned commit needs.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

import pytest
from whole_reads import seal_whole

from fcon_sdk.core.partitions import Field, Scheme, Values
from fcon_server.data import snapshot
from fcon_server.data.reading import ReadSettings, start_read
from fcon_server.data.sealing import SliceResult, lock_partitions
from fcon_server.data.versions import VERSION_COLUMNS, Dataset, VersionRow, VersionState, move_state
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError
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
) -> list[SliceResult]:
    return seal_whole(store, tenant, start_read(store, tenant, dataset, slices), records)


def first_read_of_three(store: Store, tenant: Context, dataset: Dataset) -> UUID:
    [result] = read_once(store, tenant, dataset, [an_order(1001), an_order(1002), an_order(1003)])
    return result.partition_id


def amounts(content: dict[str, dict[str, object]]) -> dict[str, object]:
    return {key: fields["amount"] for key, fields in content.items()}


# -- reading a slice as of a commit ----------------------------------------------------------------


def test_a_slice_as_of_a_commit_holds_its_content_then(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])

    content = snapshot.slice_as_of(store, tenant, dataset, slice_id, 1)

    assert amounts(content) == {"1001": Decimal("10.00"), "1002": Decimal("10.00"), "1003": Decimal("10.00")}


def test_a_slice_as_of_a_later_commit_holds_the_later_content(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])

    content = snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)

    assert amounts(content)["1002"] == Decimal("12.00")


def test_a_slice_as_of_commit_0_is_empty(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)

    assert snapshot.slice_as_of(store, tenant, dataset, slice_id, 0) == {}


def test_a_deleted_record_is_not_in_the_slice_from_its_delete_on(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1001), an_order(1003)], slices=[SHOP_12_ON_18_OCT])

    content = snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)

    assert sorted(content) == ["1001", "1003"]


def test_a_field_a_record_lacks_is_not_in_its_content(store: Store, tenant: Context):
    dataset = orders()
    without_amount = {key: value for key, value in an_order(1002).items() if key != "amount"}
    [result] = read_once(store, tenant, dataset, [an_order(1001), without_amount])

    content = snapshot.slice_as_of(store, tenant, dataset, result.partition_id, 1)

    assert "amount" not in content["1002"]


def test_an_earlier_copy_left_out_of_a_slice_is_not_in_it(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    read = start_read(store, tenant, dataset, settings=ReadSettings(block_size=1))
    read.add([an_order(1001, amount="11.00"), an_order(1004), an_order(1004, day="2026-10-19")])  # a block each
    read.seal()

    content = snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)

    assert "1004" not in content


# -- moves (decision 8) ----------------------------------------------------------------------------


def test_the_old_slice_drops_a_moved_record_from_its_commit_on(store: Store, tenant: Context):
    dataset = orders()
    old_slice = first_read_of_three(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    content = snapshot.slice_as_of(store, tenant, dataset, old_slice, 2)

    assert sorted(content) == ["1001", "1003"]


def test_the_old_slice_as_of_the_commit_before_a_move_still_has_the_record(store: Store, tenant: Context):
    dataset = orders()
    old_slice = first_read_of_three(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    content = snapshot.slice_as_of(store, tenant, dataset, old_slice, 1)

    assert sorted(content) == ["1001", "1002", "1003"]


def test_the_new_slice_has_a_moved_record_from_its_commit_on(store: Store, tenant: Context):
    dataset = orders()
    first_read_of_three(store, tenant, dataset)
    [moved] = read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    content = snapshot.slice_as_of(store, tenant, dataset, moved.partition_id, 2)

    assert sorted(content) == ["1002"]


def test_a_record_moved_back_is_in_its_old_slice_again(store: Store, tenant: Context):
    dataset = orders()
    old_slice = first_read_of_three(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])
    read_once(store, tenant, dataset, [an_order(1002, amount="14.00")])

    content = snapshot.slice_as_of(store, tenant, dataset, old_slice, 3)

    assert amounts(content) == {"1001": Decimal("10.00"), "1002": Decimal("14.00"), "1003": Decimal("10.00")}


def test_the_other_records_of_a_version_that_moved_one_stay_out_of_the_old_slice(store: Store, tenant: Context):
    dataset = orders()
    old_slice = first_read_of_three(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19"), an_order(1005, day="2026-10-19")])

    content = snapshot.slice_as_of(store, tenant, dataset, old_slice, 2)

    assert sorted(content) == ["1001", "1003"]


# -- what fails the read ---------------------------------------------------------------------------


def mark(store: Store, tenant: Context, version_id: UUID | None, state: VersionState) -> None:
    with store.transaction(tenant) as tx:
        version = tx.fetch_one(
            VersionRow,
            "SELECT" + VERSION_COLUMNS + "FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": version_id},
        )
        assert version is not None
        move_state(tx, version, state, {})


def remove_record_blocks(store: Store, tenant: Context, version_id: UUID | None) -> None:
    with store.transaction(tenant) as tx:
        tx.execute(
            "DELETE FROM fcon.record_block WHERE tenant_id = %(tenant_id)s AND version_id = %(id)s", {"id": version_id}
        )


def test_a_commit_above_the_datasets_last_is_refused(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)

    with pytest.raises(snapshot.SnapshotError, match="commit 2 is above the dataset's last commit, 1"):
        snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)


def test_a_commit_below_0_is_refused(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)

    with pytest.raises(snapshot.SnapshotError, match="commit -1 is below 0"):
        snapshot.slice_as_of(store, tenant, dataset, slice_id, -1)


@pytest.mark.parametrize("state", ["lost", "expired"])
def test_a_version_no_longer_kept_fails_the_read_naming_it(store: Store, tenant: Context, state: VersionState):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    [second] = read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])
    mark(store, tenant, second.version_id, state)

    with pytest.raises(snapshot.SnapshotError, match=rf'version 2 of "Shop 12 · 18 Oct 2026" \(commit 2\) is {state}'):
        snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)


def test_a_version_no_longer_kept_after_the_commit_does_not_fail_the_read(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    [second] = read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])
    mark(store, tenant, second.version_id, "lost")

    assert sorted(snapshot.slice_as_of(store, tenant, dataset, slice_id, 1)) == ["1001", "1002", "1003"]


def test_a_move_out_of_a_version_no_longer_kept_fails_the_old_slices_read(store: Store, tenant: Context):
    dataset = orders()
    old_slice = first_read_of_three(store, tenant, dataset)
    [moved] = read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])
    mark(store, tenant, moved.version_id, "expired")

    with pytest.raises(snapshot.SnapshotError, match=r'version 1 of "Shop 12 · 19 Oct 2026" \(commit 2\) is expired'):
        snapshot.slice_as_of(store, tenant, dataset, old_slice, 2)


def version_state(store: Store, tenant: Context, version_id: UUID | None) -> str:
    with store.transaction(tenant) as tx:
        version = tx.fetch_one(
            VersionRow,
            "SELECT" + VERSION_COLUMNS + "FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": version_id},
        )
    assert version is not None
    return version.state


def test_a_version_missing_a_block_is_marked_lost_and_the_read_fails_saying_what_to_do(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    [second] = read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])
    remove_record_blocks(store, tenant, second.version_id)

    with pytest.raises(
        snapshot.VersionLostError, match="version 2 of .* is lost: its stored records are gone; the slice's state can't"
    ):
        snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)

    assert version_state(store, tenant, second.version_id) == "lost"  # marked again once the read rolled back


def test_a_read_that_shows_the_refusal_keeps_the_mark_it_made(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    [second] = read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])
    remove_record_blocks(store, tenant, second.version_id)

    # As a page does, which shows the slice as not kept: the refusal is caught inside the transaction, which commits.
    with store.transaction(tenant) as tx, pytest.raises(snapshot.VersionLostError):
        snapshot.content_as_of(tx, dataset, slice_id, 2)

    assert version_state(store, tenant, second.version_id) == "lost"


def test_a_record_as_of_a_version_missing_a_block_marks_it_lost(store: Store, tenant: Context):
    dataset = orders()
    first_read_of_three(store, tenant, dataset)
    [second] = read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])
    remove_record_blocks(store, tenant, second.version_id)

    with pytest.raises(snapshot.VersionLostError):
        snapshot.record_as_of(store, tenant, dataset, "1002", 2)

    assert version_state(store, tenant, second.version_id) == "lost"


def test_a_lost_version_fails_the_read_saying_what_to_do(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    [second] = read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])
    mark(store, tenant, second.version_id, "lost")

    with pytest.raises(
        snapshot.SnapshotError, match=r"is lost; cannot read as of commit 2; the slice's state can't be read past it"
    ):
        snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)


def test_a_version_already_lost_is_refused_by_the_check_before_a_use(store: Store, tenant: Context):
    dataset = orders()
    first_read_of_three(store, tenant, dataset)
    [second] = read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])
    remove_record_blocks(store, tenant, second.version_id)
    mark(store, tenant, second.version_id, "lost")
    assert second.version_id is not None

    with store.transaction(tenant) as tx, pytest.raises(snapshot.VersionLostError, match="version 2 .* is lost"):
        snapshot.whole_or_lost(tx, second.version_id)


def test_compaction_through_a_version_missing_blocks_marks_it_lost(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    [second] = read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])
    remove_record_blocks(store, tenant, second.version_id)

    with pytest.raises(snapshot.VersionLostError):
        snapshot.build_base(store, tenant, dataset, slice_id)

    assert version_state(store, tenant, second.version_id) == "lost"


def test_a_version_not_sealed_or_not_there_is_left_by_the_check_before_a_use(store: Store, tenant: Context):
    dataset = orders()
    first_read_of_three(store, tenant, dataset)
    [second] = read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])
    mark(store, tenant, second.version_id, "expired")
    remove_record_blocks(store, tenant, second.version_id)
    assert second.version_id is not None

    with store.transaction(tenant) as tx:
        snapshot.whole_or_lost(tx, second.version_id)
        snapshot.whole_or_lost(tx, new_id())

    assert version_state(store, tenant, second.version_id) == "expired"


def test_a_slice_of_another_dataset_is_not_found(store: Store, tenant: Context):
    slice_id = first_read_of_three(store, tenant, orders())
    dataset = orders()
    first_read_of_three(store, tenant, dataset)

    with pytest.raises(LookupError):
        snapshot.slice_as_of(store, tenant, dataset, slice_id, 1)


# -- one record as of a commit ---------------------------------------------------------------------


def test_a_record_as_of_a_commit_has_its_content_then(store: Store, tenant: Context):
    dataset = orders()
    first_read_of_three(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])

    found = snapshot.record_as_of(store, tenant, dataset, "1002", 1)

    assert found is not None
    assert (found.key, found.slice_name, found.fields["amount"]) == ("1002", "Shop 12 · 18 Oct 2026", Decimal("10.00"))


def test_a_moved_record_as_of_its_move_is_in_its_new_slice(store: Store, tenant: Context):
    dataset = orders()
    first_read_of_three(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1002, day="2026-10-19")])

    found = snapshot.record_as_of(store, tenant, dataset, "1002", 2)

    assert found is not None
    assert found.slice_name == "Shop 12 · 19 Oct 2026"


def test_a_record_not_yet_read_at_a_commit_is_not_found(store: Store, tenant: Context):
    dataset = orders()
    first_read_of_three(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1004)])

    assert snapshot.record_as_of(store, tenant, dataset, "1004", 1) is None


def test_a_record_as_of_a_commit_above_the_last_is_refused(store: Store, tenant: Context):
    dataset = orders()
    first_read_of_three(store, tenant, dataset)

    with pytest.raises(snapshot.SnapshotError, match="above the dataset's last commit"):
        snapshot.record_as_of(store, tenant, dataset, "1002", 5)


def test_another_tenants_record_is_not_found(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    dataset = orders()
    first_read_of_three(store, tenant, dataset)
    other = new_tenant()

    with pytest.raises(snapshot.SnapshotError, match="above the dataset's last commit, 0"):
        snapshot.record_as_of(store, other, dataset, "1002", 1)


# -- compaction ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BaseRow:
    commit_number: int
    state: str
    block_count: int


def bases_of(store: Store, tenant: Context, slice_id: UUID) -> list[BaseRow]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(
            BaseRow,
            "SELECT commit_number, state, block_count FROM fcon.snapshot_base"
            " WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s ORDER BY commit_number, state",
            {"partition_id": slice_id},
        )


def two_commits(store: Store, tenant: Context, dataset: Dataset) -> tuple[UUID, UUID | None]:
    """Orders 1001 to 1003 at commit 1, 1002 changed to 12.00 at commit 2; the slice and version 2."""
    slice_id = first_read_of_three(store, tenant, dataset)
    [second] = read_once(store, tenant, dataset, [an_order(1002, amount="12.00")])
    return slice_id, second.version_id


def test_compaction_makes_a_current_base_as_of_the_datasets_last_commit(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)

    snapshot.compact(store, tenant, dataset, slice_id)

    assert bases_of(store, tenant, slice_id) == [BaseRow(2, "current", 1)]


def test_a_slice_read_from_its_base_needs_no_version_below_it(store: Store, tenant: Context):
    dataset = orders()
    slice_id, second = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id)
    mark(store, tenant, second, "expired")

    content = snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)

    assert amounts(content) == {"1001": Decimal("10.00"), "1002": Decimal("12.00"), "1003": Decimal("10.00")}


def test_a_slice_read_from_its_base_applies_the_versions_above_it(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)

    content = snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)

    assert amounts(content)["1002"] == Decimal("12.00")


def test_a_slices_records_as_of_a_commit_hold_only_the_keys_asked(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)

    with store.transaction(tenant) as tx:
        content = snapshot.slice_records_as_of(tx, dataset, slice_id, ["1002", "9999"], 2)

    assert amounts(content) == {"1002": Decimal("12.00")}


def test_the_blocks_a_slice_is_read_from_are_counted_a_bases_as_ten(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)

    def counted() -> list[int]:
        with store.transaction(tenant) as tx:
            return [snapshot.blocks_as_of(tx, dataset, slice_id, commit) for commit in (0, 1, 2)]

    before = counted()
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)
    after = counted()

    first, both = before[1], before[2]
    assert (before[0], first > 0, both > first) == (0, True, True)
    assert after == [0, snapshot.BASE_BLOCK_READS, snapshot.BASE_BLOCK_READS + both - first]


def test_a_slice_read_below_its_first_base_starts_empty(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id)

    content = snapshot.slice_as_of(store, tenant, dataset, slice_id, 1)

    assert amounts(content)["1002"] == Decimal("10.00")


def test_a_base_keeps_a_deleted_record_out(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    read_once(store, tenant, dataset, [an_order(1001), an_order(1003)], slices=[SHOP_12_ON_18_OCT])
    snapshot.compact(store, tenant, dataset, slice_id)

    assert sorted(snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)) == ["1001", "1003"]


def test_a_base_is_written_in_blocks_of_the_size_asked(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)

    built = snapshot.build_base(store, tenant, dataset, slice_id, rows_per_block=2)
    snapshot.swap_base(store, tenant, built)

    assert bases_of(store, tenant, slice_id) == [BaseRow(2, "current", 2)]
    assert sorted(snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)) == ["1001", "1002", "1003"]


def test_a_base_of_an_empty_slice_has_no_blocks(store: Store, tenant: Context):
    dataset = orders()
    slice_id = first_read_of_three(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=0)

    assert bases_of(store, tenant, slice_id) == [BaseRow(0, "current", 0)]


def test_a_new_base_replaces_the_current_one(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.add_pin(store, tenant, dataset, 1, "kept for the test")
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)

    snapshot.compact(store, tenant, dataset, slice_id)

    assert bases_of(store, tenant, slice_id) == [BaseRow(1, "replaced", 1), BaseRow(2, "current", 1)]


def test_a_base_being_built_is_not_read(store: Store, tenant: Context):
    dataset = orders()
    slice_id, second = two_commits(store, tenant, dataset)
    snapshot.build_base(store, tenant, dataset, slice_id)
    mark(store, tenant, second, "expired")

    with pytest.raises(snapshot.SnapshotError, match="is expired"):
        snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)


def test_a_base_no_newer_than_the_current_one_is_refused(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id)

    with pytest.raises(snapshot.SnapshotError, match="as of commit 2 already"):
        snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)


def test_a_base_above_the_datasets_last_commit_is_refused(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)

    with pytest.raises(snapshot.SnapshotError, match="above the dataset's last commit"):
        snapshot.compact(store, tenant, dataset, slice_id, commit_number=3)


def test_of_two_compactions_racing_the_second_to_swap_loses(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)
    first = snapshot.build_base(store, tenant, dataset, slice_id)
    second = snapshot.build_base(store, tenant, dataset, slice_id)
    snapshot.swap_base(store, tenant, first)

    with pytest.raises(ChangedBySomeoneElseError):
        snapshot.swap_base(store, tenant, second)


def test_of_two_first_compactions_racing_the_second_to_swap_loses(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    first = snapshot.build_base(store, tenant, dataset, slice_id)
    second = snapshot.build_base(store, tenant, dataset, slice_id)
    snapshot.swap_base(store, tenant, first)

    with pytest.raises(ChangedBySomeoneElseError):
        snapshot.swap_base(store, tenant, second)


def test_the_base_that_lost_a_race_is_removed(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    first = snapshot.build_base(store, tenant, dataset, slice_id)
    second = snapshot.build_base(store, tenant, dataset, slice_id)
    snapshot.swap_base(store, tenant, first)

    with pytest.raises(ChangedBySomeoneElseError):
        snapshot.swap_base(store, tenant, second)

    assert bases_of(store, tenant, slice_id) == [BaseRow(2, "current", 1)]


def test_compaction_never_waits_for_the_sealing_lock(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    done = threading.Event()

    def compact_in_another_thread() -> None:
        snapshot.compact(store, tenant, dataset, slice_id)
        done.set()

    with store.transaction(tenant) as tx:
        lock_partitions(tx, [slice_id])
        worker = threading.Thread(target=compact_in_another_thread)
        worker.start()
        is_done = done.wait(timeout=20)
    worker.join()
    assert is_done


def test_a_base_missing_blocks_fails_the_read_naming_it(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id)
    with store.transaction(tenant) as tx:
        tx.execute("DELETE FROM fcon.snapshot_block WHERE tenant_id = %(tenant_id)s")

    with pytest.raises(snapshot.SnapshotError, match='the base of "Shop 12 · 18 Oct 2026" as of commit 2 is missing'):
        snapshot.slice_as_of(store, tenant, dataset, slice_id, 2)


def test_a_commit_whose_base_expired_fails_naming_it(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)
    snapshot.compact(store, tenant, dataset, slice_id)

    with pytest.raises(snapshot.SnapshotError, match='the base of "Shop 12 · 18 Oct 2026" as of commit 1 is expired'):
        snapshot.slice_as_of(store, tenant, dataset, slice_id, 1)


# -- pins ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PinRow:
    commit_number: int
    reason: str
    created_by: str


def test_a_replaced_base_no_pin_needs_is_removed(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)

    snapshot.compact(store, tenant, dataset, slice_id)

    assert bases_of(store, tenant, slice_id) == [BaseRow(1, "expired", 1), BaseRow(2, "current", 1)]


def test_a_replaced_base_is_kept_while_a_pin_needs_it(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)
    snapshot.add_pin(store, tenant, dataset, 1, "a delivery replays commit 1")

    snapshot.compact(store, tenant, dataset, slice_id)

    assert BaseRow(1, "replaced", 1) in bases_of(store, tenant, slice_id)


def test_a_pinned_commit_is_read_from_its_kept_base(store: Store, tenant: Context):
    dataset = orders()
    slice_id, second = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id)
    snapshot.add_pin(store, tenant, dataset, 2, "a delivery replays commit 2")
    read_once(store, tenant, dataset, [an_order(1002, amount="14.00")])
    snapshot.compact(store, tenant, dataset, slice_id)
    mark(store, tenant, second, "expired")

    assert amounts(snapshot.slice_as_of(store, tenant, dataset, slice_id, 2))["1002"] == Decimal("12.00")


def test_a_pin_above_the_newer_base_does_not_keep_the_older(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)
    snapshot.add_pin(store, tenant, dataset, 2, "a delivery replays commit 2")

    snapshot.compact(store, tenant, dataset, slice_id)

    assert bases_of(store, tenant, slice_id) == [BaseRow(1, "expired", 1), BaseRow(2, "current", 1)]


def test_removing_the_last_pin_on_a_base_removes_it(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)
    pin = snapshot.add_pin(store, tenant, dataset, 1, "a delivery replays commit 1")
    snapshot.compact(store, tenant, dataset, slice_id)

    snapshot.remove_pin(store, tenant, dataset, pin)

    assert bases_of(store, tenant, slice_id) == [BaseRow(1, "expired", 1), BaseRow(2, "current", 1)]


def test_a_pin_says_who_made_it_and_why(store: Store, tenant: Context):
    dataset = orders()
    two_commits(store, tenant, dataset)

    pin = snapshot.add_pin(store, tenant, dataset, 1, "a delivery replays commit 1")

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            PinRow,
            "SELECT commit_number, reason, created_by FROM fcon.snapshot_pin WHERE tenant_id = %(tenant_id)s"
            " AND id = %(id)s",
            {"id": pin},
        )
    assert row == PinRow(1, "a delivery replays commit 1", tenant.actor)


def test_a_pin_above_the_datasets_last_commit_is_refused(store: Store, tenant: Context):
    dataset = orders()
    two_commits(store, tenant, dataset)

    with pytest.raises(snapshot.SnapshotError, match="above the dataset's last commit"):
        snapshot.add_pin(store, tenant, dataset, 3, "too far")


def test_an_expired_base_has_no_blocks_left(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)

    snapshot.compact(store, tenant, dataset, slice_id)

    with store.transaction(tenant) as tx:
        blocks = tx.fetch_all(
            BaseRow,
            "SELECT b.commit_number, b.state, count(k.id)::int AS block_count FROM fcon.snapshot_base b"
            " LEFT JOIN fcon.snapshot_block k ON k.tenant_id = %(tenant_id)s AND k.base_id = b.id"
            " WHERE b.tenant_id = %(tenant_id)s AND b.partition_id = %(partition_id)s"
            " GROUP BY b.commit_number, b.state ORDER BY b.commit_number",
            {"partition_id": slice_id},
        )
    assert blocks == [BaseRow(1, "expired", 0), BaseRow(2, "current", 1)]


@dataclass(frozen=True)
class Replacement:
    replaced_by_base_id: UUID | None
    replaced_at_commit: int | None


def test_a_replaced_base_names_the_base_and_commit_that_replaced_it(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    old = snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)
    snapshot.add_pin(store, tenant, dataset, 1, "a delivery replays commit 1")

    new = snapshot.compact(store, tenant, dataset, slice_id)

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Replacement,
            "SELECT replaced_by_base_id, replaced_at_commit FROM fcon.snapshot_base"
            " WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": old},
        )
    assert row is not None
    assert (row.replaced_by_base_id, row.replaced_at_commit) == (new, 2)


def test_a_commit_read_from_a_base_reads_the_same_once_a_newer_base_replaced_it(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)
    snapshot.add_pin(store, tenant, dataset, 1, "a delivery replays commit 1")
    before = snapshot.slice_as_of(store, tenant, dataset, slice_id, 1)

    snapshot.compact(store, tenant, dataset, slice_id)

    assert snapshot.slice_as_of(store, tenant, dataset, slice_id, 1) == before


def test_two_pins_let_go_at_once_both_end_well(store: Store, tenant: Context):
    dataset = orders()
    slice_id, _ = two_commits(store, tenant, dataset)
    snapshot.compact(store, tenant, dataset, slice_id, commit_number=1)
    kept = snapshot.add_pin(store, tenant, dataset, 1, "keeps the first base")
    snapshot.compact(store, tenant, dataset, slice_id)
    with store.transaction(tenant) as tx:  # the first base is unneeded now, not yet expired
        tx.execute("DELETE FROM fcon.snapshot_pin WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": kept})
    pins = [snapshot.add_pin(store, tenant, dataset, 2, f"delivery {number}") for number in (1, 2)]
    errors: list[BaseException] = []

    def let_go_second() -> None:
        try:
            with store.transaction(tenant) as tx:
                snapshot.unpin(tx, dataset.id, pins[1])
        except BaseException as err:  # noqa: BLE001 - the test reports what the racing release raised
            errors.append(err)

    with store.transaction(tenant) as tx:
        snapshot.unpin(tx, dataset.id, pins[0])
        racing = threading.Thread(target=let_go_second)
        racing.start()
        racing.join(timeout=1)
    racing.join()

    assert errors == []
    assert bases_of(store, tenant, slice_id) == [BaseRow(1, "expired", 1), BaseRow(2, "current", 1)]
