"""The seal orders each copy against the kept record by its tickets (newest-version-wins, design decisions 2 and 3).

Two reads of one slice in different ways overlap: each draws its asked ticket when it starts and
its answered ticket with each block, so the order in which a test starts, fills and seals them
says which copy is newer, which older, and which the hub can't be sure of.
"""

from dataclasses import dataclass, replace
from typing import LiteralString

import psycopg
import pytest

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.data import sealing
from fcon_server.data.listing import record_now
from fcon_server.data.reading import Read, start_read
from fcon_server.data.versions import Counts, Dataset, Way
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Params, Store, Transaction

pytestmark = pytest.mark.database

BY_BUCKET = Scheme((Field("bucket", "bucket", buckets=1),))
ALL = {"bucket": 0}


def orders(*, is_pushed: bool = True) -> Dataset:
    return Dataset(id=new_id(), key_field="order_id", scheme=BY_BUCKET, is_pushed=is_pushed)


def an_order(status: str, order_id: int = 1001) -> dict[str, object]:
    return {"order_id": order_id, "status": status}


def changes(store: Store, tenant: Context, dataset: Dataset, way: Way = "fetch") -> Read:
    """A changes-only read of the dataset in `way`, its question asked."""
    return start_read(store, tenant, dataset, way=way)


def comparison(store: Store, tenant: Context, dataset: Dataset) -> Read:
    """A complete read of the dataset's one slice in the way `comparison`, its question asked."""
    return start_read(store, tenant, dataset, [ALL], way="comparison")


def kept_as(store: Store, tenant: Context, dataset: Dataset, *records: dict[str, object]) -> None:
    """The hub keeps these records, by a read of the way `read` sealed now."""
    read = changes(store, tenant, dataset, "read")
    read.add_block(list(records))
    read.seal()


@dataclass(frozen=True)
class Kept:
    key: str
    is_present: bool
    asked: int | None
    answered: int | None


def kept(store: Store, tenant: Context, dataset: Dataset, key: str = "1001") -> Kept | None:
    with store.transaction(tenant) as tx:
        return tx.fetch_one(
            Kept,
            "SELECT key, is_present, asked, answered FROM fcon.record_state"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s AND key = %(key)s",
            {"dataset_id": dataset.id, "key": key},
        )


def status(store: Store, tenant: Context, dataset: Dataset) -> object:
    found = record_now(store, tenant, dataset, "1001")
    return None if found is None or not found.is_present else found.fields["status"]


# -- decision 2: newer, older, not sure ---------------------------------------------------------------


def test_a_copy_asked_after_the_kept_answer_is_written(store: Store, tenant: Context):
    dataset = orders()
    kept_as(store, tenant, dataset, an_order("new"))
    read = changes(store, tenant, dataset)
    read.add_block([an_order("paid")])

    read.seal()

    assert status(store, tenant, dataset) == "paid"


def test_a_copy_answered_before_the_kept_one_was_asked_is_left_out(store: Store, tenant: Context):
    dataset = orders()
    kept_as(store, tenant, dataset, an_order("new"))
    older = comparison(store, tenant, dataset)
    older.add_block([an_order("paid")])
    newer = changes(store, tenant, dataset)
    newer.add_block([an_order("shipped")])
    newer.seal()

    older.seal()

    assert status(store, tenant, dataset) == "shipped"


def test_an_older_copy_is_never_asked_for_again(store: Store, tenant: Context):
    dataset = orders()
    older = comparison(store, tenant, dataset)
    older.add_block([an_order("paid")])
    newer = changes(store, tenant, dataset)
    newer.add_block([an_order("shipped")])
    newer.seal()

    [result] = older.seal()

    assert (result.older, result.unsure) == (1, ())


def test_an_overlapped_copy_of_other_content_is_left_out(store: Store, tenant: Context):
    dataset = orders()
    slower = comparison(store, tenant, dataset)
    faster = changes(store, tenant, dataset)
    faster.add_block([an_order("shipped")])
    faster.seal()
    slower.add_block([an_order("paid")])

    slower.seal()

    assert status(store, tenant, dataset) == "shipped"


def test_an_overlapped_copy_of_other_content_is_one_the_seal_is_not_sure_of(store: Store, tenant: Context):
    dataset = orders()
    slower = comparison(store, tenant, dataset)
    faster = changes(store, tenant, dataset)
    faster.add_block([an_order("shipped")])
    faster.seal()
    slower.add_block([an_order("paid")])

    [result] = slower.seal()

    assert result.unsure == ("1001",)


def test_a_newer_copy_written_by_another_slices_seal_meanwhile_is_kept_and_the_older_one_unsure(
    store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch
):
    """A deployment split the dataset by its keys' hash: an old poll seals the whole slice while a sync seals a bucket.

    They lock different slices, so the sync can write the key between the poll's comparison and its write; the
    poll's write then compares the tickets again, keeps the newer copy, and is not sure of its own (convention 20).
    """
    kept_as(store, tenant, dataset := orders(), an_order("new", order_id=1))  # the dataset's progress row is there
    unsplit = replace(dataset, scheme=Scheme(()))
    older = changes(store, tenant, unsplit)
    older.add_block([an_order("paid")])
    newer = changes(store, tenant, dataset)
    newer.add_block([an_order("shipped")])
    execute = Transaction.execute

    def sync_sealed_first(tx: Transaction, query: LiteralString, params: Params | None = None) -> None:
        if query is sealing._WRITE_STATE and newer.results == []:  # the moment the race needs
            monkeypatch.setattr(Transaction, "execute", execute)
            newer.seal()
        execute(tx, query, params)

    monkeypatch.setattr(Transaction, "execute", sync_sealed_first)

    [result] = older.seal()

    assert (status(store, tenant, dataset), result.unsure) == ("shipped", ("1001",))


def test_copies_answering_one_question_let_the_later_win_across_seals(store: Store, tenant: Context):
    dataset = orders()
    kept_as(store, tenant, dataset, an_order("new"))
    read = changes(store, tenant, dataset)
    read.add_block([an_order("paid")])
    read.seal()  # a poll sealed in parts: its next part answers the same question
    read.add_block([an_order("shipped")])

    read.seal()

    assert status(store, tenant, dataset) == "shipped"


def test_a_record_kept_before_the_upgrade_loses_to_any_copy(store: Store, tenant: Context, database_url: str):
    dataset = orders()
    slower = comparison(store, tenant, dataset)
    kept_as(store, tenant, dataset, an_order("new"))
    with psycopg.connect(database_url) as connection:  # as the previous release kept it: no tickets
        connection.execute(
            "UPDATE fcon.record_state SET asked = NULL, answered = NULL WHERE dataset_id = %(id)s", {"id": dataset.id}
        )
    slower.add_block([an_order("paid")])

    slower.seal()

    assert status(store, tenant, dataset) == "paid"


def test_a_block_with_no_tickets_is_not_sure_against_a_record_read_since(
    store: Store, tenant: Context, database_url: str
):
    dataset = orders()
    left = comparison(store, tenant, dataset)
    left.add_block([an_order("paid")])
    with psycopg.connect(database_url) as connection:  # a read the previous release's worker left unsealed
        connection.execute(
            "UPDATE fcon.record_block SET asked = NULL, answered = NULL WHERE version_id IN"
            " (SELECT id FROM fcon.version WHERE read_id = %(id)s)",
            {"id": left.read_id},
        )
    kept_as(store, tenant, dataset, an_order("new"))

    [result] = left.seal()

    assert (status(store, tenant, dataset), result.unsure) == ("new", ("1001",))


def test_a_seal_says_its_older_and_unsure_copies_in_its_log(
    store: Store, tenant: Context, caplog: pytest.LogCaptureFixture
):
    dataset = orders()
    slower = comparison(store, tenant, dataset)
    faster = changes(store, tenant, dataset)
    faster.add_block([an_order("shipped")])
    faster.seal()
    slower.add_block([an_order("paid")])

    with caplog.at_level("INFO", logger="fcon.data"):
        slower.seal()

    assert "0 older, 1 not sure" in caplog.messages[-1]


# -- what a read found unchanged, and the "gone" a source said ------------------------------------------


def test_a_record_found_unchanged_and_changed_since_is_one_the_seal_is_not_sure_of(store: Store, tenant: Context):
    dataset = orders()
    kept_as(store, tenant, dataset, an_order("new"))
    slower = comparison(store, tenant, dataset)
    faster = changes(store, tenant, dataset)
    faster.add_block([an_order("shipped")])
    faster.seal()
    slower.add_block([an_order("new")])  # unchanged as it read it: it keeps the key and fingerprint alone

    [result] = slower.seal()

    assert (status(store, tenant, dataset), result.unsure) == ("shipped", ("1001",))


def test_a_record_found_unchanged_before_the_kept_change_was_asked_is_older(store: Store, tenant: Context):
    dataset = orders()
    kept_as(store, tenant, dataset, an_order("new"))
    slower = comparison(store, tenant, dataset)
    slower.add_block([an_order("new")])
    faster = changes(store, tenant, dataset)
    faster.add_block([an_order("shipped")])
    faster.seal()

    [result] = slower.seal()

    assert (result.older, result.unsure) == (1, ())


def test_a_gone_overlapped_by_a_sealed_copy_deletes_nothing(store: Store, tenant: Context):
    dataset = orders()
    kept_as(store, tenant, dataset, an_order("new"))
    slower = changes(store, tenant, dataset, "comparison")
    faster = changes(store, tenant, dataset)
    faster.add_block([an_order("shipped")])
    faster.seal()
    slower.add_deletes(["1001"])

    slower.seal()

    assert status(store, tenant, dataset) == "shipped"


def test_a_gone_asked_after_the_kept_answer_deletes_the_record(store: Store, tenant: Context):
    dataset = orders()
    kept_as(store, tenant, dataset, an_order("new"))
    read = changes(store, tenant, dataset)
    read.add_deletes(["1001"])

    read.seal()

    assert status(store, tenant, dataset) is None


def test_a_record_set_aside_is_never_taken_as_different(store: Store, tenant: Context):
    dataset = orders()
    kept_as(store, tenant, dataset, an_order("new"))
    slower = comparison(store, tenant, dataset)
    faster = changes(store, tenant, dataset)
    faster.add_block([an_order("shipped")])
    faster.seal()
    slower.add_block([an_order("new", 1002)], read_keys=["1001", "1002"])  # 1001 read, and set aside

    [result] = slower.seal()

    assert (status(store, tenant, dataset), result.unsure) == ("shipped", ())


def test_a_complete_read_deletes_nothing_it_did_not_list(store: Store, tenant: Context):
    dataset = orders(is_pushed=False)
    kept_as(store, tenant, dataset, an_order("new"), an_order("new", 1002))
    read = comparison(store, tenant, dataset)
    read.add_block([an_order("new")])

    [result] = read.seal()

    assert result.counts == Counts(records_read=1, unchanged=1)


# -- decision 3: every answer of a pushed dataset settles its record ---------------------------------


def test_an_unchanged_answer_of_a_pushed_dataset_moves_the_kept_tickets_up(store: Store, tenant: Context):
    dataset = orders()
    kept_as(store, tenant, dataset, an_order("new"))
    read = changes(store, tenant, dataset)
    read.add_block([an_order("new")])

    read.seal()

    found = kept(store, tenant, dataset)
    assert found is not None and found.asked == read.asked


def test_an_unchanged_answer_of_another_dataset_leaves_the_kept_tickets(store: Store, tenant: Context):
    dataset = orders(is_pushed=False)
    kept_as(store, tenant, dataset, an_order("new"))
    before = kept(store, tenant, dataset)
    read = comparison(store, tenant, dataset)
    read.add_block([an_order("new")])

    read.seal()

    assert kept(store, tenant, dataset) == before


def test_an_unusable_answer_of_a_pushed_dataset_moves_the_kept_tickets_up(store: Store, tenant: Context):
    dataset = orders()
    kept_as(store, tenant, dataset, an_order("new"))
    read = changes(store, tenant, dataset)
    read.add_block([], read_keys=["1001"])

    read.seal()

    found = kept(store, tenant, dataset)
    assert found is not None and (found.asked, found.is_present) == (read.asked, True)


def test_a_gone_for_a_record_never_held_is_kept_as_not_there(store: Store, tenant: Context):
    dataset = orders()
    read = changes(store, tenant, dataset)
    read.add_deletes(["1001"])

    read.seal()

    found = kept(store, tenant, dataset)
    assert found is not None and (found.is_present, found.asked) == (False, read.asked)


def test_an_unusable_answer_for_a_record_never_held_is_kept_as_not_there(store: Store, tenant: Context):
    dataset = orders()
    read = changes(store, tenant, dataset)
    read.add_block([], read_keys=["1001"])

    read.seal()

    found = kept(store, tenant, dataset)
    assert found is not None and (found.is_present, found.asked) == (False, read.asked)


def test_a_record_never_held_stores_no_version(store: Store, tenant: Context):
    dataset = orders()
    read = changes(store, tenant, dataset)
    read.add_deletes(["1001"])

    [result] = read.seal()

    assert result.version_id is None


def test_a_record_never_held_is_shown_nowhere(store: Store, tenant: Context):
    dataset = orders()
    read = changes(store, tenant, dataset)
    read.add_deletes(["1001"])
    read.seal()

    assert record_now(store, tenant, dataset, "1001") is None


def test_a_record_never_held_found_later_is_added(store: Store, tenant: Context):
    dataset = orders()
    gone = changes(store, tenant, dataset)
    gone.add_deletes(["1001"])
    gone.seal()
    read = changes(store, tenant, dataset)
    read.add_block([an_order("new")])

    [result] = read.seal()

    assert result.counts.added == 1


def test_a_gone_for_a_record_never_held_of_another_dataset_keeps_nothing(store: Store, tenant: Context):
    dataset = orders(is_pushed=False)
    read = changes(store, tenant, dataset)
    read.add_deletes(["1001"])

    read.seal()

    assert kept(store, tenant, dataset) is None


def test_a_first_load_writes_each_record_once(store: Store, tenant: Context):
    """A slice that keeps no record has no ticket to move up: no record state row is written twice."""
    dataset = orders()
    read = comparison(store, tenant, dataset)
    read.add_block([an_order("paid", key) for key in (1001, 1002)])

    read.seal()

    with store.transaction(tenant) as tx:
        versions = tx.fetch_all(
            RowVersion,
            "SELECT row_version FROM fcon.record_state WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": dataset.id},
        )
    assert [each.row_version for each in versions] == [1, 1]


@dataclass(frozen=True)
class RowVersion:
    row_version: int


# -- decision 2: within one read, the key's last answer wins, whatever form it takes ----------------


def plain(store: Store, tenant: Context, dataset: Dataset) -> Read:
    """A complete read of the dataset's one slice in the way `read`, its question asked."""
    return start_read(store, tenant, dataset, [ALL])


def test_a_later_reported_delete_wins_over_a_record_listed_earlier(store: Store, tenant: Context):
    dataset = orders(is_pushed=False)
    read = plain(store, tenant, dataset)
    read.add_block([an_order("new")])
    read.add_deletes(["1001"])

    read.seal()

    assert status(store, tenant, dataset) is None


def test_a_record_new_to_a_dataset_not_pushed_and_deleted_before_its_seal_leaves_no_state(
    store: Store, tenant: Context
):
    """Review 4, level 3.1 and test weakness 1: only a pushed dataset notes a key it never held (decision 3)."""
    dataset = Dataset(id=new_id(), key_field="order_id", scheme=Scheme(), is_pushed=False)
    read = start_read(store, tenant, dataset, [{}])
    read.add_block([an_order("new")])
    read.add_deletes(["1001"])

    read.seal()

    assert (status(store, tenant, dataset), kept(store, tenant, dataset)) == (None, None)


def test_a_later_skipped_answer_keeps_the_record_a_delete_said_gone(store: Store, tenant: Context):
    dataset = orders(is_pushed=False)
    kept_as(store, tenant, dataset, an_order("new"))
    read = plain(store, tenant, dataset)
    read.add_deletes(["1001"])
    read.add_block([], read_keys=["1001"])  # 1001 read again, and skipped

    read.seal()

    found = kept(store, tenant, dataset)
    assert found is not None and (found.is_present, found.asked) == (True, read.asked)


def test_a_later_set_aside_answer_keeps_the_record_a_changed_copy_said(store: Store, tenant: Context):
    dataset = orders()
    kept_as(store, tenant, dataset, an_order("new"))
    read = changes(store, tenant, dataset)
    read.add_block([an_order("paid")])
    read.add_block([], read_keys=["1001"])  # 1001 read again, and set aside

    read.seal()

    found = kept(store, tenant, dataset)
    assert (status(store, tenant, dataset), found is not None and found.asked == read.asked) == ("new", True)


def test_a_later_skipped_answer_of_a_changes_only_read_keeps_the_record_a_delete_said_gone(
    store: Store, tenant: Context
):
    """Review 4, level 1.1: a dataset that is not pushed keeps the later answer of a key it already has a candidate of.

    Unsliced, as a reported delete is refused for a sliced dataset (review 5, test weakness 1).
    """
    dataset = Dataset(id=new_id(), key_field="order_id", scheme=Scheme(), is_pushed=False)
    kept_as(store, tenant, dataset, an_order("new"))
    read = changes(store, tenant, dataset, "read")
    read.add_deletes(["1001"])
    read.add_block([], read_keys=["1001"])  # 1001 read again, and skipped

    read.seal()

    assert status(store, tenant, dataset) == "new"


def test_a_later_set_aside_answer_of_a_changes_only_read_keeps_the_record_a_changed_copy_said(
    store: Store, tenant: Context
):
    dataset = orders(is_pushed=False)
    kept_as(store, tenant, dataset, an_order("new"))
    read = changes(store, tenant, dataset, "read")
    read.add_block([an_order("paid")], read_keys=["1001"])
    read.add_block([], read_keys=["1001"])  # 1001 read again, and set aside

    read.seal()

    assert status(store, tenant, dataset) == "new"


BY_SHOP = Scheme((Field("shop", "value", "shop"),))


@pytest.mark.parametrize("first_shop", ["A", "B"])
def test_a_later_passing_copy_that_moved_slice_wins_over_its_earlier_copy(
    store: Store, tenant: Context, first_shop: str
):
    """Review 5, level 1.1: a passing copy is never taken as unusable, whichever slice the read opened first."""
    dataset = Dataset(id=new_id(), key_field="order_id", scheme=BY_SHOP, is_pushed=False)
    kept_as(store, tenant, dataset, {"order_id": 1001, "shop": "A", "status": "new"})
    read = changes(store, tenant, dataset, "read")
    read.add_block([{"order_id": 2002, "shop": first_shop, "status": "new"}], read_keys=["2002"])
    read.add_block([{"order_id": 1001, "shop": "A", "status": "paid"}], read_keys=["1001"])
    read.add_block([{"order_id": 1001, "shop": "B", "status": "shipped"}], read_keys=["1001"])

    sealed = read.seal()

    found = record_now(store, tenant, dataset, "1001")
    stored = [each.name for each in sealed if each.version_id is not None]
    assert (
        found is not None and (found.fields["status"], found.slice_name) == ("shipped", "Shop B") and "Shop B" in stored
    )
