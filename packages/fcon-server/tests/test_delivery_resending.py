"""An operator's moves of set-aside records and cross-references (design decisions 8 and 9).

A set-aside record sent again goes in a released delivery of its own, and is resolved when the
destination takes it, open again when it refuses it; one dismissed is closed, saying why; an id
corrected keeps the old one in the audit log.
"""

from dataclasses import dataclass, replace
from uuid import UUID

import pytest
from server_kit import Ledger, an_order

from fcon_server.delivery import operating, recording, resending, sending
from fcon_server.delivery.operating import OperationRefusedError
from fcon_server.delivery.order import Started
from fcon_server.delivery.resending import ReferenceRead
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.tables import SET_ASIDE_RECORD
from fcon_server.store.transaction import Transaction

pytestmark = pytest.mark.database


@dataclass(frozen=True)
class Row:
    id: UUID
    key: str
    reason: str
    state: str


def rows(route: Ledger) -> list[Row]:
    return route.run(
        lambda tx: tx.fetch_all(
            Row,
            "SELECT id, key, reason, state FROM fcon.set_aside_record"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY created_at, id",
            {"route_id": route.route_id},
        )
    )


def answered(route: Ledger, attempt: Started, outcome: recording.Outcome, reason: str | None = None) -> None:
    def send(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            changes = sending.block_changes(tx, attempt, block.number).changes
            answers = [recording.Answer.to(change, outcome, dest_id="W-1", reason=reason) for change in changes]
            recording.block_done(tx, attempt, block.number, answers, sent=changes)
        recording.finish(tx, attempt)

    route.run(send)


def refused_once(warehouse: Ledger) -> Row:
    attempt = warehouse.started(warehouse.seal(an_order(1001)))
    answered(warehouse, attempt, "refused", "unknown product")
    [row] = rows(warehouse)
    return row


def test_a_set_aside_record_sent_again_and_taken_is_resolved(warehouse: Ledger):
    row = refused_once(warehouse)

    made = warehouse.run(lambda tx: resending.resend(tx, row.id))

    assert rows(warehouse)[0].state == "retrying"
    answered(warehouse, warehouse.started(made), "applied")
    assert rows(warehouse)[0].state == "resolved"


def test_a_set_aside_record_sent_again_and_refused_is_open_again(warehouse: Ledger):
    row = refused_once(warehouse)
    made = warehouse.run(lambda tx: resending.resend(tx, row.id))

    answered(warehouse, warehouse.started(made), "refused", "still unknown")

    assert [(each.reason, each.state) for each in rows(warehouse)] == [("still unknown", "open")]


def test_a_set_aside_record_dismissed_is_closed_saying_why(warehouse: Ledger):
    row = refused_once(warehouse)

    warehouse.run(lambda tx: resending.dismiss(tx, row.id, "not ours"))

    assert [(each.reason, each.state) for each in rows(warehouse)] == [("not ours", "dismissed")]
    with pytest.raises(OperationRefusedError, match="dismissed, not open"):
        warehouse.run(lambda tx: resending.resend(tx, row.id))


def test_an_unknown_set_aside_record_is_not_found(warehouse: Ledger):
    with pytest.raises(LookupError):
        warehouse.run(lambda tx: resending.dismiss(tx, warehouse.route_id, "x"))


def test_a_record_set_aside_at_read_is_not_sent_again(warehouse: Ledger):
    warehouse.read_in(an_order(1001))

    def at_read(tx: Transaction) -> UUID:
        values = {"dataset_id": warehouse.dataset_id, "block_number": 0, "row_index": 0, "key": "9"}
        return UUID(
            str(tx.insert(SET_ASIDE_RECORD, {**values, "reason_kind": "invalid", "reason": "x", "state": "open"})["id"])
        )

    record_id = warehouse.run(at_read)

    with pytest.raises(OperationRefusedError, match="set aside at read"):
        warehouse.run(lambda tx: resending.resend(tx, record_id))


def test_an_id_corrected_is_kept_at_its_next_row_version(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001)))
    read = warehouse.run(lambda tx: resending.cross_reference(tx, warehouse.route_id, "1001"))
    assert read is not None

    corrected = warehouse.run(
        lambda tx: resending.correct_cross_reference(
            tx, warehouse.route_id, "1001", "W-9", read=ReferenceRead(read.id, read.row_version)
        )
    )

    assert corrected == replace(read, dest_id="W-9", row_version=read.row_version + 1)
    assert warehouse.run(lambda tx: resending.cross_reference(tx, warehouse.route_id, "1001")) == corrected


def test_a_key_without_a_cross_reference_reads_as_none(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001)))

    assert warehouse.run(lambda tx: resending.cross_reference(tx, warehouse.route_id, "404")) is None


def test_a_reference_read_is_not_corrected_as_another_keys(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001)))
    read = warehouse.run(lambda tx: resending.cross_reference(tx, warehouse.route_id, "1001"))
    assert read is not None

    with pytest.raises(ChangedBySomeoneElseError):
        warehouse.run(
            lambda tx: resending.correct_cross_reference(
                tx, warehouse.route_id, "404", "W-9", read=ReferenceRead(read.id, read.row_version)
            )
        )


def test_a_released_delivery_answering_nothing_settles_nothing(warehouse: Ledger):
    assert warehouse.run(lambda tx: resending.settle_retried(tx, warehouse.route_id, [], [])) == set()


def test_a_record_given_back_replaces_an_older_open_row_of_its_key(warehouse: Ledger):
    first = warehouse.seal(an_order(1001))
    answered(warehouse, warehouse.started(first), "refused", "unknown product")
    answered(warehouse, warehouse.started(warehouse.seal(an_order(1001, amount="12.00"))), "refused", "still unknown")
    [row] = rows(warehouse)
    made = warehouse.run(lambda tx: resending.resend(tx, row.id))

    def older_open(tx: Transaction) -> None:
        values = {"dataset_id": warehouse.dataset_id, "route_id": warehouse.route_id, "block_number": 1}
        older = {**values, "row_index": 0, "key": "1001", "reason_kind": "refused", "reason": "older"}
        tx.insert(SET_ASIDE_RECORD, {**older, "state": "open", "delivery_id": first})

    warehouse.run(older_open)

    warehouse.run(lambda tx: operating.skip(tx, made, "not now"))

    assert [(each.reason, each.state) for each in rows(warehouse)] == [("still unknown", "open"), ("older", "replaced")]


# The same record at the same version sent twice (#202 item 10).


def test_a_set_aside_record_the_route_takes_since_at_its_version_is_closed_as_already_delivered(warehouse: Ledger):
    refused_once(warehouse)
    first = warehouse.deliveries()[0]

    replayed = warehouse.run(lambda tx: operating.replay(tx, first, "the product list was fixed"))
    answered(warehouse, warehouse.started(replayed), "applied")

    assert [(each.reason, each.state) for each in rows(warehouse)] == [(resending.ALREADY_DELIVERED, "resolved")]


def test_a_set_aside_record_refused_again_at_its_version_stays_open(warehouse: Ledger):
    refused_once(warehouse)
    first = warehouse.deliveries()[0]

    replayed = warehouse.run(lambda tx: operating.replay(tx, first, "tried again"))
    answered(warehouse, warehouse.started(replayed), "refused", "still unknown")

    assert [(each.reason, each.state) for each in rows(warehouse)] == [("still unknown", "open")]


def test_a_record_sent_again_that_the_route_sends_nothing_for_is_closed(warehouse: Ledger):
    row = refused_once(warehouse)
    made = warehouse.run(lambda tx: resending.resend(tx, row.id))
    attempt = warehouse.started(made)

    def sends_nothing(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            recording.block_done(tx, attempt, block.number, [])
        recording.finish(tx, attempt)

    warehouse.run(sends_nothing)

    assert [(each.reason, each.state) for each in rows(warehouse)] == [(resending.SENDS_NOTHING, "resolved")]


def test_a_released_delivery_that_takes_the_key_leaves_another_open_record_of_it_open(warehouse: Ledger):
    row = refused_once(warehouse)
    first = warehouse.deliveries()[0]
    made = warehouse.run(lambda tx: resending.resend(tx, row.id))

    def another_piece(tx: Transaction) -> None:  # refused at the same commit, say another piece of the record
        values = {"dataset_id": warehouse.dataset_id, "route_id": warehouse.route_id, "block_number": 0}
        piece = {**values, "row_index": 0, "key": "1001", "reason_kind": "refused", "reason": "piece 2 refused"}
        tx.insert(SET_ASIDE_RECORD, {**piece, "state": "open", "delivery_id": first})

    warehouse.run(another_piece)
    answered(warehouse, warehouse.started(made), "applied")

    assert [(each.reason, each.state) for each in rows(warehouse)] == [
        ("unknown product", "resolved"),
        ("piece 2 refused", "open"),
    ]


def test_a_record_taken_though_a_piece_of_it_was_held_back_leaves_its_set_aside_record_open(warehouse: Ledger):
    refused_once(warehouse)
    replayed = warehouse.run(lambda tx: operating.replay(tx, warehouse.deliveries()[0], "tried again"))
    attempt = warehouse.started(replayed)

    def one_piece_held(tx: Transaction) -> None:  # held for approval, so not among what was sent whole
        changes = sending.block_changes(tx, attempt, 0).changes
        answers = [recording.Answer.to(change, "applied", dest_id="W-1") for change in changes]
        recording.block_done(tx, attempt, 0, answers, sent=[])
        recording.finish(tx, attempt)

    warehouse.run(one_piece_held)

    assert [each.state for each in rows(warehouse)] == ["open"]
