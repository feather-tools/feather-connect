"""Two versions of a slice compared, record by record and field by field (dashboard-pages, design decision 3; R7.6)."""

from uuid import uuid4

import pytest
from data_kit import DAY_18, define_also, mark, name_of, slice_id_of, viewer_of
from server_kit import Ledger, an_order

from fcon_server.data import comparing, snapshot
from fcon_server.data.comparing import Asked, Comparison, FieldDiff, NoSuchVersionError, RecordDiff, compare
from fcon_server.data.snapshot import compact
from fcon_server.store.errors import NotFoundError

pytestmark = pytest.mark.database


def compared(ledger: Ledger, asked: Asked, day: str = "2026-10-18") -> Comparison:
    return compare(ledger.store, viewer_of(ledger), name_of(ledger), slice_id_of(ledger, day), asked)


def test_a_changed_record_shows_each_field_that_differs(warehouse: Ledger):
    warehouse.read_in(an_order(1001), an_order(1002))
    warehouse.read_in(an_order(1002, amount="12.00"))

    shown = compared(warehouse, Asked(1, 2))

    assert shown.records == (RecordDiff("1002", "changed", (FieldDiff("amount", "10.00", "12.00"),)),)
    assert (dict(shown.counts), shown.next, shown.problem, shown.slice_name) == (
        {"changed": 1},
        None,
        None,
        "18 Oct 2026",
    )


def test_from_version_0_every_record_is_added(warehouse: Ledger):
    warehouse.read_in(an_order(1001))

    [record] = compared(warehouse, Asked(0, 1)).records

    assert (record.key, record.change) == ("1001", "added")
    assert FieldDiff("amount", None, "10.00") in record.fields


def test_a_deleted_record_shows_what_it_was(warehouse: Ledger):
    warehouse.read_in(an_order(1001), an_order(1002), slices=[DAY_18])
    warehouse.read_in(an_order(1001), slices=[DAY_18])

    [record] = compared(warehouse, Asked(1, 2)).records

    assert (record.key, record.change) == ("1002", "deleted")
    assert FieldDiff("amount", "10.00", None) in record.fields


def test_a_record_that_ends_as_it_began_is_left_out(warehouse: Ledger):
    warehouse.read_in(an_order(1001))
    warehouse.read_in(an_order(1001, amount="12.00"))
    warehouse.read_in(an_order(1001))

    assert compared(warehouse, Asked(1, 3)).records == ()


def test_a_record_that_moved_to_another_slice_is_deleted_from_the_one_it_left(warehouse: Ledger):
    warehouse.read_in(an_order(1001), an_order(1002), an_order(1003, day="2026-10-19"))
    warehouse.read_in(an_order(1002, day="2026-10-19"), an_order(1004, day="2026-10-19"))
    warehouse.read_in(an_order(1001, amount="12.00"))

    left = compared(warehouse, Asked(1, 2))
    came = compared(warehouse, Asked(1, 2), day="2026-10-19")

    assert [(each.key, each.change) for each in left.records] == [("1001", "changed"), ("1002", "deleted")]
    assert [(each.key, each.change) for each in came.records] == [("1002", "added"), ("1004", "added")]


def test_a_personal_field_is_hidden_and_still_said_to_differ(warehouse: Ledger):
    define_also(warehouse, personal=["customer"])
    warehouse.read_in(an_order(1002) | {"customer": "Asha Rao"})
    warehouse.read_in(an_order(1002) | {"customer": "Ravi Menon"})

    shown = compared(warehouse, Asked(1, 2))

    assert shown.records == (RecordDiff("1002", "changed", (FieldDiff("customer", "****", "****"),)),)
    assert shown.hidden == ("customer",)


def test_the_records_are_shown_a_page_at_a_time_and_counted_whole(warehouse: Ledger, monkeypatch: pytest.MonkeyPatch):
    warehouse.read_in(*(an_order(1001 + each) for each in range(3)))
    monkeypatch.setattr(comparing, "PAGE", 2)

    first = compared(warehouse, Asked(0, 1))
    second = compared(warehouse, Asked(0, 1, after=first.next))

    assert ([each.key for each in first.records], first.next) == (["1001", "1002"], "1002")
    assert ([each.key for each in second.records], second.next) == (["1003"], None)
    assert dict(second.counts) == {"added": 3}


def test_only_the_kind_of_change_asked_for_is_shown(warehouse: Ledger):
    warehouse.read_in(an_order(1001), slices=[DAY_18])
    warehouse.read_in(an_order(1002), slices=[DAY_18])

    shown = compared(warehouse, Asked(1, 2, only="deleted"))

    assert [each.key for each in shown.records] == ["1001"]
    assert dict(shown.counts) == {"added": 1, "deleted": 1}


@pytest.mark.parametrize("limit", ["MOST_VERSIONS", "MOST_CHANGES"])
def test_versions_too_far_apart_are_not_compared(warehouse: Ledger, monkeypatch: pytest.MonkeyPatch, limit: str):
    warehouse.read_in(an_order(1001))
    warehouse.read_in(an_order(1001, amount="12.00"))
    monkeypatch.setattr(comparing, limit, 1)

    shown = compared(warehouse, Asked(0, 2))

    assert (shown.records, shown.problem) == (
        (),
        "there are more than 200 versions or 20,000 changes between them: choose two versions nearer to each other",
    )


def test_more_blocks_than_a_page_reads_are_not_compared_and_none_is_read(
    warehouse: Ledger, monkeypatch: pytest.MonkeyPatch
):
    warehouse.read_in(*(an_order(1001 + each) for each in range(6)), block_size=1)
    warehouse.read_in(an_order(1001, amount="12.00"))
    monkeypatch.setattr(comparing, "MOST_BLOCKS", 13)  # what the two versions between them hold, and more than once

    def read(*_: object) -> None:
        raise AssertionError("a block was read")

    monkeypatch.setattr(comparing, "decode_records", read)
    monkeypatch.setattr(snapshot, "decode_records", read)

    shown = compared(warehouse, Asked(1, 2))

    assert (shown.records, shown.problem) == (
        (),
        "more than 200 blocks of stored records would have to be read for it",
    )


def test_a_version_between_them_no_longer_kept_refuses_although_both_ends_can_be_read(warehouse: Ledger):
    for each in (1001, 1002, 1003):
        warehouse.read_in(an_order(each))
    compact(warehouse.store, warehouse.tenant, warehouse.dataset, slice_id_of(warehouse), 2)
    mark(warehouse, 1, "expired")
    mark(warehouse, 2, "expired")

    shown = compared(warehouse, Asked(0, 3))

    assert (shown.records, shown.problem) == (
        (),
        "some of their records are no longer kept: a version between them has gone",
    )


def test_versions_no_longer_kept_are_said_to_be(warehouse: Ledger):
    warehouse.read_in(an_order(1001))
    warehouse.read_in(an_order(1001, amount="12.00"))
    mark(warehouse, 1, "expired")

    problem = compared(warehouse, Asked(1, 2)).problem

    assert problem is not None
    assert problem.startswith("some of their records are no longer kept: ")


def test_a_version_the_slice_has_not_is_not_found(warehouse: Ledger):
    warehouse.read_in(an_order(1001))

    with pytest.raises(NoSuchVersionError, match="the slice has no version 7"):
        compared(warehouse, Asked(1, 7))


def test_a_slice_the_dataset_has_not_is_not_found(warehouse: Ledger):
    with pytest.raises(NotFoundError):
        compare(warehouse.store, viewer_of(warehouse), name_of(warehouse), uuid4(), Asked(0, 1))


def test_an_earlier_copy_left_out_of_the_version_is_not_compared(warehouse: Ledger):
    warehouse.read_in(an_order(1001), an_order(1001, amount="12.00"))

    [record] = compared(warehouse, Asked(0, 1)).records

    assert FieldDiff("amount", None, "12.00") in record.fields
