"""What the destination had of a record just before a change of it was sent (dashboard-pages, design decision 13; #188).

Read from what the ledger kept: the last delivery's own answers, or those of the slice's earlier
deliveries, in whatever slice; not known once they are no longer kept, or further back than a look goes.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import pytest
from delivery_kit import answer, remove_held
from server_kit import Ledger, a_catalog, an_order

from fcon_sdk.changes import Record
from fcon_sdk.core.gate import NoRecord
from fcon_sdk.core.partitions import Values
from fcon_server.delivery import ledger as ledger_of
from fcon_server.delivery import operating, recording, sending, sent_before
from fcon_server.delivery.sent_before import SentAt, records_before, slice_before
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

DAY: list[Values] = [{"day": "2026-10-18"}]  # the slice of every order whose day is not given


@dataclass(frozen=True)
class _Answered:
    """When the delivery's first answers were written, and its slice."""

    at: datetime
    partition_id: UUID


def sent_at(ledger: Ledger, delivery_id: UUID) -> SentAt:
    query = """
        SELECT min(a.created_at) AS at, d.partition_id FROM fcon.delivery d
        JOIN fcon.delivery_answer a ON a.tenant_id = %(tenant_id)s AND a.delivery_id = d.id
        WHERE d.tenant_id = %(tenant_id)s AND d.id = %(id)s GROUP BY d.partition_id
    """
    found = ledger.run(lambda tx: tx.fetch_one(_Answered, query, {"id": delivery_id}))
    assert found is not None
    return SentAt(delivery_id, found.partition_id, found.at)


def before(ledger: Ledger, delivery_id: UUID, *keys: str) -> dict[str, Record | NoRecord]:
    """What was there of the records before the delivery."""
    at = sent_at(ledger, delivery_id)
    found = ledger.run(lambda tx: records_before(tx, ledger.route_id, {f"{key}#0": at for key in keys}))
    return {change_id.removesuffix("#0"): record for change_id, record in found.items()}


def delivered(ledger: Ledger, *records: dict[str, object], whole: bool = False) -> UUID:
    """The orders sealed and sent, those of the day left out deleted when `whole`."""
    delivery_id = ledger.seal(*records, slices=DAY if whole else None)
    ledger.apply(delivery_id)
    return delivery_id


def amount(record: Record | NoRecord) -> object:
    return record if isinstance(record, NoRecord) else record["amount"]


def forget(ledger: Ledger, delivery_id: UUID) -> None:
    """Drops the delivery's answers, as the retention does."""
    drop = "DELETE FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    ledger.run(lambda tx: tx.execute(drop, {"id": delivery_id}))


def reversible(store: Store, tenant: Context) -> Ledger:
    """A route whose destination can put back what was there."""
    dataset_id, routes = a_catalog(store, tenant, {"shop": {"destination": {"can_reverse": True}}})
    return Ledger(store, tenant, dataset_id, routes["shop"])


def test_a_record_was_what_the_delivery_before_sent_or_not_there(warehouse: Ledger):
    first = delivered(warehouse, an_order(1001))
    second = delivered(warehouse, an_order(1001, amount="12.00"), an_order(1002))

    now = before(warehouse, second, "1001", "1002")

    assert (amount(now["1001"]), now["1002"]) == ("10.00", NoRecord.NOT_THERE)
    assert before(warehouse, first, "1001") == {"1001": NoRecord.NOT_THERE}


def test_a_record_sent_again_since_is_found_in_its_slices_earlier_deliveries(warehouse: Ledger):
    first, *others = [delivered(warehouse, an_order(1001, amount=f"{number}.00")) for number in range(1, 5)]

    assert amount(before(warehouse, others[0], "1001")["1001"]) == "1.00"
    assert amount(before(warehouse, others[1], "1001")["1001"]) == "2.00"
    assert before(warehouse, first, "1001") == {"1001": NoRecord.NOT_THERE}


def test_a_record_deleted_and_sent_again_was_not_there(warehouse: Ledger):
    delivered(warehouse, an_order(1001), an_order(1002))
    delivered(warehouse, an_order(1002), whole=True)
    again = delivered(warehouse, an_order(1001))
    assert before(warehouse, again, "1001") == {"1001": NoRecord.NOT_THERE}

    delivered(warehouse, an_order(1001, amount="11.00"))
    delivered(warehouse, an_order(1001, amount="12.00"))
    assert before(warehouse, again, "1001") == {"1001": NoRecord.NOT_THERE}


def test_the_others_of_the_same_deliveries_are_passed_over(warehouse: Ledger):
    first, second, *_ = [
        delivered(warehouse, an_order(1001, amount=f"{number}.00"), an_order(1002, amount=f"{number}.50"))
        for number in range(1, 5)
    ]

    assert amount(before(warehouse, second, "1002")["1002"]) == "1.50"
    assert before(warehouse, first, "1002") == {"1002": NoRecord.NOT_THERE}


def test_a_refused_change_met_what_was_sent_before_it(warehouse: Ledger):
    delivered(warehouse, an_order(1001), an_order(1002))
    delivered(warehouse, an_order(1002), whole=True)
    refused = warehouse.seal(an_order(1001), an_order(1002, amount="12.00"), an_order(1003))
    answer(warehouse, refused, "1001", "1002", "1003")

    now = before(warehouse, refused, "1001", "1002", "1003")

    assert (now["1001"], amount(now["1002"]), now["1003"]) == (NoRecord.NOT_THERE, "10.00", NoRecord.NOT_THERE)


def test_what_is_no_longer_kept_is_not_known(warehouse: Ledger):
    first = delivered(warehouse, an_order(1001))
    second = delivered(warehouse, an_order(1001, amount="12.00"))
    forget(warehouse, first)

    assert before(warehouse, second, "1001") == {"1001": NoRecord.NOT_KNOWN}


def test_what_a_reversed_delivery_sent_was_not_there(store: Store, tenant: Context):
    shop = reversible(store, tenant)
    delivered(shop, an_order(1001))
    second = delivered(shop, an_order(1001, amount="11.00"))
    reversed_one = delivered(shop, an_order(1001, amount="12.00"))
    shop.run(lambda tx: operating.reverse(tx, reversed_one, "posted twice"))
    third = shop.seal(an_order(1001, amount="13.00"))
    attempt = shop.started(reversed_one)
    shop.run(lambda tx: operating.end_reverse(tx, attempt))

    assert amount(before(shop, second, "1001")["1001"]) == "10.00"  # the reverse left no word of what was before it
    shop.apply(third)
    assert amount(before(shop, third, "1001")["1001"]) == "11.00"


def test_what_a_delivery_being_reversed_sent_may_be_there_or_not(warehouse: Ledger):
    delivered(warehouse, an_order(1001))
    later = delivered(warehouse, an_order(1001, amount="12.00"))
    third = delivered(warehouse, an_order(1001, amount="13.00"))
    undo = "UPDATE fcon.delivery SET state = 'reversing' WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
    warehouse.run(lambda tx: tx.execute(undo, {"id": later}))

    assert before(warehouse, third, "1001") == {"1001": NoRecord.NOT_KNOWN}


@pytest.mark.parametrize("sent_since", [False, True])
def test_what_a_superseded_delivery_sent_was_there(warehouse: Ledger, sent_since: bool):
    """Of two records at 1.00 it sent one at 2.00, then failed, and the next took its place."""
    delivered(warehouse, an_order(1001, amount="1.00"), an_order(1002, amount="1.00"))
    partly = warehouse.seal(an_order(1001, amount="2.00"), an_order(1002, amount="2.00"))
    attempt = warehouse.started(partly)
    of_1001, of_1002 = warehouse.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes
    taken = [recording.Answer.to(of_1001, "applied"), recording.Answer.to(of_1002, "unanswered")]
    warehouse.run(lambda tx: recording.block_done(tx, attempt, 0, taken))
    warehouse.run(lambda tx: recording.fail(tx, attempt, "lasting", "no answer"))
    warehouse.run(lambda tx: ledger_of.move(tx, warehouse.read(partly), "superseded"))
    third = delivered(warehouse, an_order(1001, amount="3.00"), an_order(1002, amount="3.00"))
    if sent_since:
        delivered(warehouse, an_order(1001, amount="4.00"), an_order(1002, amount="4.00"))

    now = before(warehouse, third, "1001", "1002")

    assert (amount(now["1001"]), amount(now["1002"])) == ("2.00", "1.00")


def test_a_record_sent_from_another_slice_in_between_was_as_that_one_sent_it(warehouse: Ledger):
    delivered(warehouse, an_order(1001, amount="1.00"))
    delivered(warehouse, an_order(1001, amount="2.00", day="2026-10-19"))
    third = delivered(warehouse, an_order(1001, amount="3.00"))
    delivered(warehouse, an_order(1001, amount="4.00"))

    assert amount(before(warehouse, third, "1001")["1001"]) == "2.00"


@pytest.mark.parametrize("limit", ["MOST_BLOCKS", "MOST_DELIVERIES"])
def test_a_look_goes_back_so_many_blocks_and_no_further(warehouse: Ledger, monkeypatch: pytest.MonkeyPatch, limit: str):
    _, second, *_ = [delivered(warehouse, an_order(1001, amount=f"{number}.00")) for number in range(1, 5)]
    monkeypatch.setattr(sent_before, limit, 0)

    assert before(warehouse, second, "1001") == {"1001": NoRecord.NOT_KNOWN}


# -- a route that replaces whole slices --------------------------------------------------------


@pytest.fixture
def archive(store: Store, tenant: Context) -> Ledger:
    """A route that replaces whole slices."""
    dataset_id, routes = a_catalog(store, tenant, {"archive": {"write_mode": "replace_slice"}})
    return Ledger(store, tenant, dataset_id, routes["archive"])


def slice_then(archive: Ledger, delivery_id: UUID) -> dict[str, object] | None:
    """The amounts the slice had before the delivery, by key; None when not known."""
    at = sent_at(archive, delivery_id)
    found = archive.run(lambda tx: slice_before(tx, archive.route_id, at.partition_id, at.at))
    return None if found is None else {each.key: each.record["amount"] for each in found.values()}


def test_a_replaced_slice_had_what_its_last_replacement_sent(archive: Ledger):
    first = delivered(archive, an_order(1001), an_order(1002))
    second = delivered(archive, an_order(1002, amount="12.00"), whole=True)
    third = delivered(archive, an_order(1003), whole=True)

    assert slice_then(archive, first) == {}
    assert slice_then(archive, second) == {"1001": "10.00", "1002": "10.00"}
    assert slice_then(archive, third) == {"1002": "12.00"}


def test_a_record_deleted_since_its_slice_was_replaced_was_not_there(archive: Ledger):
    delivered(archive, an_order(1001), an_order(1002))
    remove_held(archive, "1001")
    last = delivered(archive, an_order(1003), whole=True)

    assert slice_then(archive, last) == {"1002": "10.00"}


def test_a_slice_whose_answers_are_gone_or_too_many_is_not_known(archive: Ledger, monkeypatch: pytest.MonkeyPatch):
    first = delivered(archive, an_order(1001))
    second = delivered(archive, an_order(1002), whole=True)
    with monkeypatch.context() as fewer:
        fewer.setattr(sent_before, "MOST_BLOCKS", 0)
        assert slice_then(archive, second) is None
    forget(archive, first)

    assert slice_then(archive, second) is None
