"""What a sender records: a block done once with its answers, then the attempt finished or failed (design decision 4).

A block is marked done once, in the transaction that stores its answers, its cross-references,
its set-aside records and the delivery's counts; an open set-aside record a newer version applied
is replaced (HC-10); every text stored is cleaned by the sender's masker (adversarial review 5).
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import psycopg
import pytest
from server_kit import Ledger, a_catalog, an_order

from fcon_server.data.blocks import decode_records
from fcon_server.delivery import recording, sending
from fcon_server.delivery import set_aside as set_aside_module
from fcon_server.delivery.ledger import StateMoveError
from fcon_server.delivery.order import Started
from fcon_server.delivery.recording import Answer, BlocksNotDoneError
from fcon_server.delivery.sending import Change
from fcon_server.store.context import Context
from fcon_server.store.tables import CROSS_REFERENCE, WAITING_RECORD
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database

type SetSetting = Callable[[Context, UUID, str, str], None]


def changes_of(warehouse: Ledger, attempt: Started, block: int = 0) -> list[Change]:
    return warehouse.run(lambda tx: sending.block_changes(tx, attempt, block).changes)


def done(
    warehouse: Ledger,
    attempt: Started,
    answers: list[Answer],
    block: int = 0,
    *,
    replaced_before: int = 0,
    mask: Callable[[str], str] = recording.unmasked,
) -> bool:
    return warehouse.run(
        lambda tx: recording.block_done(tx, attempt, block, answers, replaced_before=replaced_before, mask=mask)
    )


def applied(change: Change, dest_id: str | None = None) -> Answer:
    return Answer.to(change, "applied", dest_id=dest_id)


@dataclass(frozen=True)
class Counts:
    applied: int
    already_current: int
    refused: int
    set_aside: int
    replaced: int


def counts(warehouse: Ledger, delivery_id: UUID) -> Counts:
    found = warehouse.run(
        lambda tx: tx.fetch_one(
            Counts,
            "SELECT applied, already_current, refused, set_aside, replaced FROM fcon.delivery"
            " WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": delivery_id},
        )
    )
    assert found is not None
    return found


@dataclass(frozen=True)
class Xref:
    change_id: str
    destination_id: str | None
    applied_commit: int


def xrefs(warehouse: Ledger) -> list[tuple[str, str | None, int]]:
    found = warehouse.run(
        lambda tx: tx.fetch_all(
            Xref,
            "SELECT change_id, destination_id, applied_commit FROM fcon.cross_reference"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY change_id",
            {"route_id": warehouse.route_id},
        )
    )
    return [(xref.change_id, xref.destination_id, xref.applied_commit) for xref in found]


def test_a_block_done_counts_its_answers(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001), an_order(1002), an_order(1003))
    attempt = warehouse.started(delivery_id)
    first, second, third = changes_of(warehouse, attempt)

    done(warehouse, attempt, [applied(first), Answer.to(second, "already_current"), Answer.to(third, "refused")])

    assert counts(warehouse, delivery_id) == Counts(1, 1, 1, 1, 0)


def test_a_block_done_twice_is_recorded_once(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    answers = [applied(change) for change in changes_of(warehouse, attempt)]
    done(warehouse, attempt, answers)

    again = done(warehouse, attempt, answers)

    assert (again, counts(warehouse, delivery_id).applied) == (False, 1)


@dataclass(frozen=True)
class AnswerBlock:
    block_number: int
    row_count: int
    data: bytes


def answer_blocks(warehouse: Ledger, delivery_id: UUID) -> list[AnswerBlock]:
    return warehouse.run(
        lambda tx: tx.fetch_all(
            AnswerBlock,
            "SELECT block_number, row_count, data FROM fcon.delivery_answer"
            " WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": delivery_id},
        )
    )


def test_a_blocks_answers_are_kept_with_what_was_sent(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    [change] = changes_of(warehouse, attempt)

    done(warehouse, attempt, [Answer.to(change, "applied", dest_id="W-1", payload={"sku": "A"})])

    [block] = answer_blocks(warehouse, delivery_id)
    [stored] = decode_records(block.data)
    assert (
        block.row_count,
        stored.fields["outcome"],
        stored.fields["dest_id"],
        json.loads(stored.fields["payload"]),
    ) == (
        1,
        "applied",
        "W-1",
        {"sku": "A"},
    )


def test_the_maskers_cleaning_is_what_is_kept(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    [change] = changes_of(warehouse, attempt)

    done(
        warehouse,
        attempt,
        [Answer.to(change, "refused", reason="bad token s3cret")],
        mask=lambda text: text.replace("s3cret", "***"),
    )

    [stored] = decode_records(answer_blocks(warehouse, delivery_id)[0].data)
    assert stored.fields["reason"] == "bad token ***"


def test_an_applied_change_keeps_its_destination_id(warehouse: Ledger):
    attempt = warehouse.started(warehouse.seal(an_order(1001)))

    done(warehouse, attempt, [applied(change, "W-1") for change in changes_of(warehouse, attempt)])

    assert xrefs(warehouse) == [("1001#0", "W-1", 1)]


def test_an_answer_with_no_destination_id_keeps_the_one_known(warehouse: Ledger):
    first = warehouse.started(warehouse.seal(an_order(1001)))
    done(warehouse, first, [applied(change, "W-1") for change in changes_of(warehouse, first)])
    warehouse.run(lambda tx: recording.finish(tx, first))
    second = warehouse.started(warehouse.seal(an_order(1001, amount="12.00")))

    done(warehouse, second, [applied(change) for change in changes_of(warehouse, second)])

    assert xrefs(warehouse) == [("1001#0", "W-1", 2)]


@dataclass(frozen=True)
class Kept:
    change_id: str
    is_deleted: bool
    applied_commit: int
    prev_dest_id: str | None
    prev_applied_commit: int | None
    prev_delivery_id: UUID | None


def kept(warehouse: Ledger) -> list[tuple[object, ...]]:
    found = warehouse.run(
        lambda tx: tx.fetch_all(
            Kept,
            "SELECT change_id, is_deleted, applied_commit, prev_dest_id, prev_applied_commit, prev_delivery_id"
            " FROM fcon.cross_reference WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY change_id",
            {"route_id": warehouse.route_id},
        )
    )
    return [
        (
            row.change_id,
            row.is_deleted,
            row.applied_commit,
            row.prev_dest_id,
            row.prev_applied_commit,
            row.prev_delivery_id,
        )
        for row in found
    ]


def test_an_applied_delete_keeps_the_cross_reference_marked_deleted(warehouse: Ledger):
    first = warehouse.seal(an_order(1001), an_order(1002))
    warehouse.apply(first)
    second = warehouse.started(warehouse.seal(an_order(1002), slices=[{"day": "2026-10-18"}]))

    done(warehouse, second, [applied(change) for change in changes_of(warehouse, second)])

    assert kept(warehouse)[0] == ("1001#0", True, 2, "W-1001", 1, first)


def test_a_late_change_older_than_a_delete_never_brings_the_record_back(warehouse: Ledger):
    older = warehouse.seal(an_order(1001))
    attempt = warehouse.started(older)

    def deleted_at_commit_9(tx: Transaction) -> None:
        values = {"route_id": warehouse.route_id, "dataset_id": warehouse.dataset_id, "delivery_id": older}
        tx.insert(
            CROSS_REFERENCE, {**values, "key": "1001", "change_id": "1001#0", "applied_commit": 9, "is_deleted": True}
        )

    warehouse.run(deleted_at_commit_9)
    done(warehouse, attempt, [applied(change) for change in changes_of(warehouse, attempt)])

    assert kept(warehouse) == [("1001#0", True, 9, None, None, None)]


def test_a_cross_reference_keeps_the_value_its_last_delivery_replaced(warehouse: Ledger):
    first = warehouse.seal(an_order(1001))
    warehouse.apply(first)
    second = warehouse.started(warehouse.seal(an_order(1001, amount="12.00")))

    done(warehouse, second, [applied(change, "W-2") for change in changes_of(warehouse, second)])

    assert kept(warehouse) == [("1001#0", False, 2, "W-1001", 1, first)]


def test_a_late_delivery_never_overwrites_a_newer_cross_reference(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    [change] = changes_of(warehouse, attempt)

    def newer_on_the_route(tx: Transaction) -> None:
        values = {"route_id": warehouse.route_id, "dataset_id": warehouse.dataset_id, "delivery_id": delivery_id}
        tx.insert(
            CROSS_REFERENCE,
            {**values, "key": "1001", "change_id": "1001#0", "destination_id": "W-9", "applied_commit": 9},
        )

    warehouse.run(newer_on_the_route)

    done(warehouse, attempt, [applied(change, "W-1")])

    assert (xrefs(warehouse), counts(warehouse, delivery_id).replaced) == ([("1001#0", "W-9", 9)], 1)


def test_changes_left_out_before_sending_count_as_replaced(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)

    done(warehouse, attempt, [], replaced_before=2)

    assert counts(warehouse, delivery_id).replaced == 2


@dataclass(frozen=True)
class SetAside:
    key: str
    version_id: UUID | None
    block_number: int
    row_index: int
    reason_kind: str
    reason: str
    state: str


def set_aside(warehouse: Ledger) -> list[tuple[object, ...]]:
    found = warehouse.run(
        lambda tx: tx.fetch_all(
            SetAside,
            "SELECT key, version_id, block_number, row_index, reason_kind, reason, state FROM fcon.set_aside_record"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY created_at",
            {"route_id": warehouse.route_id},
        )
    )
    return [
        (row.key, row.version_id, row.block_number, row.row_index, row.reason_kind, row.reason, row.state)
        for row in found
    ]


def test_a_refused_change_is_set_aside_pointing_to_its_record(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    [change] = changes_of(warehouse, attempt)

    done(warehouse, attempt, [Answer.to(change, "refused", reason="unknown sku")])

    assert set_aside(warehouse) == [
        ("1001", warehouse.read(delivery_id).version_id, 1, 0, "refused", "unknown sku", "open")
    ]


def test_a_set_aside_record_is_replaced_when_a_newer_version_is_applied(warehouse: Ledger):
    first = warehouse.started(warehouse.seal(an_order(1001)))
    done(warehouse, first, [Answer.to(change, "refused") for change in changes_of(warehouse, first)])
    warehouse.run(lambda tx: recording.finish(tx, first))
    second = warehouse.started(warehouse.seal(an_order(1001, amount="12.00")))

    done(warehouse, second, [applied(change) for change in changes_of(warehouse, second)])

    assert [record[-1] for record in set_aside(warehouse)] == ["replaced"]


def test_a_set_aside_record_is_replaced_when_a_newer_version_is_sent_with_nothing_going_out(warehouse: Ledger):
    """Nothing went out for the newer version, yet the older set-aside record is replaced.

    A delete with nothing to delete, or the route's own `Delete()` or skip, sends nothing; a resend of the older
    record would bring back a copy older than the route's decision (convention 20; #207).
    """
    first = warehouse.started(warehouse.seal(an_order(1001)))
    done(warehouse, first, [Answer.to(change, "refused") for change in changes_of(warehouse, first)])
    warehouse.run(lambda tx: recording.finish(tx, first))
    second = warehouse.started(warehouse.seal(an_order(1001, amount="12.00")))
    sent = changes_of(warehouse, second)

    warehouse.run(lambda tx: recording.block_done(tx, second, 0, [], sent=sent))

    assert [record[-1] for record in set_aside(warehouse)] == ["replaced"]


def test_finishing_applies_the_delivery(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    done(warehouse, attempt, [applied(change) for change in changes_of(warehouse, attempt)])

    warehouse.run(lambda tx: recording.finish(tx, attempt))

    assert (warehouse.read(delivery_id).state, attempt_states(warehouse, delivery_id)) == ("applied", ["succeeded"])


def test_a_delivery_with_blocks_not_done_does_not_finish(warehouse: Ledger):
    attempt = warehouse.started(warehouse.seal(an_order(1001)))

    with pytest.raises(BlocksNotDoneError):
        warehouse.run(lambda tx: recording.finish(tx, attempt))


@dataclass(frozen=True)
class Pin:
    reason: str


def pins(store: Store, tenant: Context, dataset_id: UUID) -> list[str]:
    with store.transaction(tenant) as tx:
        found = tx.fetch_all(
            Pin,
            "SELECT reason FROM fcon.snapshot_pin WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": dataset_id},
        )
    return [pin.reason for pin in found]


def test_a_state_delivery_finished_lets_its_commit_go(store: Store, tenant: Context):
    dataset_id, routes = a_catalog(store, tenant, {"archive": {"write_mode": "replace_slice"}})
    archive = Ledger(store, tenant, dataset_id, routes["archive"])
    attempt = archive.started(archive.seal(an_order(1001)))
    done(archive, attempt, [applied(change) for change in changes_of(archive, attempt)])

    archive.run(lambda tx: recording.finish(tx, attempt))

    assert pins(store, tenant, dataset_id) == []


@dataclass(frozen=True)
class AttemptRow:
    state: str
    error_kind: str | None
    error_message: str | None


@dataclass(frozen=True)
class Chargeable:
    is_chargeable: bool


def attempt_rows(warehouse: Ledger, delivery_id: UUID) -> list[tuple[str, str | None, str | None]]:
    found = warehouse.run(
        lambda tx: tx.fetch_all(
            AttemptRow,
            "SELECT state, error_kind, error_message FROM fcon.delivery_attempt"
            " WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s ORDER BY number",
            {"id": delivery_id},
        )
    )
    return [(row.state, row.error_kind, row.error_message) for row in found]


def attempt_states(warehouse: Ledger, delivery_id: UUID) -> list[str]:
    return [row[0] for row in attempt_rows(warehouse, delivery_id)]


def test_a_lasting_error_fails_the_delivery(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)

    state = warehouse.run(lambda tx: recording.fail(tx, attempt, "lasting", "the warehouse refused the slice"))

    assert (state, warehouse.read(delivery_id).state, attempt_rows(warehouse, delivery_id)) == (
        "failed",
        "failed",
        [("failed", "lasting", "the warehouse refused the slice")],
    )


def test_a_passing_error_leaves_the_delivery_applying_for_the_next_run(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)

    state = warehouse.run(lambda tx: recording.fail(tx, attempt, "passing", "timed out"))

    assert (state, attempt_states(warehouse, delivery_id)) == ("applying", ["retried"])


def test_a_passing_error_at_the_routes_last_try_fails_the_delivery(warehouse: Ledger, set_setting: SetSetting):
    set_setting(warehouse.tenant, warehouse.route_id, "tries", "1")
    attempt = warehouse.started(warehouse.seal(an_order(1001)))

    assert warehouse.run(lambda tx: recording.fail(tx, attempt, "passing", "timed out")) == "failed"


def test_an_attempt_that_spends_no_try_is_kept_retried_at_the_routes_last_try(
    warehouse: Ledger, set_setting: SetSetting
):
    set_setting(warehouse.tenant, warehouse.route_id, "tries", "1")
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)

    state = warehouse.run(lambda tx: recording.fail(tx, attempt, "passing", "token turned down", chargeable=False))

    assert (state, attempt_states(warehouse, delivery_id)) == ("applying", ["retried"])


def test_an_attempt_that_spends_no_try_never_fails_the_delivery_after_its_tries_were_lowered(
    warehouse: Ledger, set_setting: SetSetting
):
    """Adversarial round 3, L2-9: else a budget wait fails the delivery while its task waits, never to start it."""
    set_setting(warehouse.tenant, warehouse.route_id, "tries", "3")
    delivery_id = warehouse.seal(an_order(1001))
    for _ in range(2):
        spent = warehouse.started(delivery_id)
        warehouse.run(lambda tx, spent=spent: recording.fail(tx, spent, "passing", "timed out"))
    attempt = warehouse.started(delivery_id)
    warehouse.run(  # an operator lowers the route's tries meanwhile
        lambda tx: tx.execute(
            "UPDATE fcon.operator_setting SET value = '2' WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s",
            {"id": warehouse.route_id},
        )
    )

    state = warehouse.run(lambda tx: recording.fail(tx, attempt, "passing", "waiting for budget", chargeable=False))

    assert state == "applying"


def test_an_attempt_that_spends_no_try_is_kept_not_chargeable(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)

    warehouse.run(lambda tx: recording.fail(tx, attempt, "passing", "token turned down", chargeable=False))

    found = warehouse.run(
        lambda tx: tx.fetch_all(
            Chargeable,
            "SELECT is_chargeable FROM fcon.delivery_attempt WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": delivery_id},
        )
    )
    assert [row.is_chargeable for row in found] == [False]


def test_an_attempt_that_spent_no_try_leaves_the_route_its_tries(warehouse: Ledger, set_setting: SetSetting):
    set_setting(warehouse.tenant, warehouse.route_id, "tries", "1")
    delivery_id = warehouse.seal(an_order(1001))
    first = warehouse.started(delivery_id)
    warehouse.run(lambda tx: recording.fail(tx, first, "passing", "token turned down", chargeable=False))
    second = warehouse.started(delivery_id)

    assert warehouse.run(lambda tx: recording.chargeable_tries(tx, second)) == 1


def test_the_tries_counted_are_the_attempts_since_the_delivery_was_sent_again(
    warehouse: Ledger, set_setting: SetSetting
):
    set_setting(warehouse.tenant, warehouse.route_id, "tries", "2")
    delivery_id = warehouse.seal(an_order(1001))
    for _ in range(2):
        attempt = warehouse.started(delivery_id)
        warehouse.run(lambda tx, attempt=attempt: recording.fail(tx, attempt, "passing", "down"))
    warehouse.move(delivery_id, "waiting")
    again = warehouse.started(delivery_id)

    assert warehouse.run(lambda tx: recording.chargeable_tries(tx, again)) == 1


def test_an_error_message_is_kept_as_the_masker_cleans_it(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)

    warehouse.run(
        lambda tx: recording.fail(
            tx, attempt, "lasting", "key s3cret refused", mask=lambda t: t.replace("s3cret", "***")
        )
    )

    assert attempt_rows(warehouse, delivery_id)[0][2] == "key *** refused"


def test_a_crash_between_two_blocks_resumes_at_the_second_maybe_sent(
    warehouse: Ledger, database_url: str, set_setting: Callable[[Context, UUID, str, str], None]
):
    set_setting(warehouse.tenant, warehouse.route_id, "batch-size", "1")
    delivery_id = warehouse.seal(an_order(1001), an_order(1002))
    first = warehouse.started(delivery_id)
    warehouse.run(lambda tx: sending.mark_block_started(tx, first, 0))
    done(warehouse, first, [applied(change) for change in changes_of(warehouse, first, 0)], block=0)
    warehouse.run(lambda tx: sending.mark_block_started(tx, first, 1))
    with psycopg.connect(database_url) as connection:
        connection.execute(
            b"UPDATE fcon.delivery_attempt SET lease_ends_at = statement_timestamp() - interval '1 second'"
            b" WHERE delivery_id = %s",
            [delivery_id],
        )

    second = warehouse.started(delivery_id)

    assert warehouse.run(lambda tx: sending.blocks_to_send(tx, second)) == [sending.BlockToSend(1, maybe_sent=True)]


def test_another_tenant_records_nothing_on_a_delivery(warehouse: Ledger, new_tenant: Callable[[], Context]):
    attempt = warehouse.started(warehouse.seal(an_order(1001)))

    with pytest.raises(LookupError), warehouse.store.transaction(new_tenant()) as tx:
        recording.block_done(tx, attempt, 0, [])


def test_a_waiting_record_of_a_key_a_newer_version_applied_is_replaced(warehouse: Ledger):
    first = warehouse.seal(an_order(1001))

    def waits_for_its_parent(tx: Transaction) -> None:
        tx.insert(
            WAITING_RECORD,
            {
                "route_id": warehouse.route_id,
                "delivery_id": first,
                "version_id": warehouse.read(first).version_id,
                "block_number": 1,
                "row_index": 0,
                "key": "1001",
                "waits_for": "parent",
                "parent_key": "7",
                "parent_route_id": warehouse.route_id,
                "state": "waiting",
            },
        )

    warehouse.run(waits_for_its_parent)
    warehouse.move(first, "skipped")

    warehouse.apply(warehouse.seal(an_order(1001, amount="12.00")))

    states = warehouse.run(
        lambda tx: tx.fetch_all(
            Kind,
            "SELECT state AS name FROM fcon.waiting_record WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s",
            {"route_id": warehouse.route_id},
        )
    )
    assert states == [Kind("replaced")]


@dataclass(frozen=True)
class Kind:
    name: str


def test_a_delivery_sent_again_gets_the_routes_full_tries(warehouse: Ledger, set_setting: SetSetting):
    set_setting(warehouse.tenant, warehouse.route_id, "tries", "2")
    delivery_id = warehouse.seal(an_order(1001))
    for _ in range(2):
        attempt = warehouse.started(delivery_id)
        warehouse.run(lambda tx, attempt=attempt: recording.fail(tx, attempt, "passing", "down"))
    warehouse.move(delivery_id, "waiting")
    again = warehouse.started(delivery_id)

    assert warehouse.run(lambda tx: recording.fail(tx, again, "passing", "down")) == "applying"


def test_a_reverse_that_fails_for_good_stays_reversing_saying_it_is_stuck(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)
    warehouse.move(delivery_id, "reversing")
    attempt = warehouse.started(delivery_id)

    state = warehouse.run(lambda tx: recording.fail(tx, attempt, "lasting", "no such posting"))

    assert (state, warehouse.read(delivery_id).reason, attempt_states(warehouse, delivery_id)) == (
        "reversing",
        "the reverse is stuck: no such posting",
        ["succeeded", "failed"],
    )


def test_a_reverse_that_fails_for_now_stays_reversing_for_the_next_run(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)
    warehouse.move(delivery_id, "reversing")
    attempt = warehouse.started(delivery_id)

    state = warehouse.run(lambda tx: recording.fail(tx, attempt, "passing", "timed out"))

    assert (state, warehouse.read(delivery_id).reason) == ("reversing", None)


def test_a_refused_change_older_than_its_keys_open_set_aside_row_counts_as_replaced(warehouse: Ledger):
    older = warehouse.seal(an_order(1001))
    newer = warehouse.seal(an_order(1001, amount="12.00"))
    where = (warehouse.dataset_id, warehouse.route_id, None, 1, 0, "1001")
    warehouse.run(lambda tx: set_aside_module.set_aside(tx, set_aside_module.Record(*where, "refused", "x", newer, 2)))
    attempt = warehouse.started(older)

    done(warehouse, attempt, [Answer.to(change, "refused") for change in changes_of(warehouse, attempt)])

    assert (counts(warehouse, older).set_aside, counts(warehouse, older).replaced) == (0, 1)
    assert [(record[0], record[5]) for record in set_aside(warehouse)] == [("1001", "x")]


def test_a_reverse_its_sender_could_not_resume_stays_reversing_saying_it_is_stuck(warehouse: Ledger):
    """Codex review of #88: a reverse whose sign-in failed after its token was turned down is not left silent."""
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)
    warehouse.move(delivery_id, "reversing")

    warehouse.run(lambda tx: recording.fail_unstarted(tx, delivery_id, "sign-in failed"))

    assert (warehouse.read(delivery_id).state, warehouse.read(delivery_id).reason) == (
        "reversing",
        "the reverse is stuck: sign-in failed",
    )


def test_an_applied_delivery_is_not_failed_unstarted(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)

    with pytest.raises(StateMoveError):
        warehouse.run(lambda tx: recording.fail_unstarted(tx, delivery_id, "sign-in failed"))


def test_a_delivery_another_sender_is_delivering_is_not_failed_unstarted(warehouse: Ledger):
    """Codex review round 2: its sender, holding a live attempt, records how it ends."""
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.started(delivery_id)

    with pytest.raises(StateMoveError):
        warehouse.run(lambda tx: recording.fail_unstarted(tx, delivery_id, "sign-in failed"))


def test_an_attempt_whose_lease_ran_out_ends_crashed_when_its_delivery_is_failed_unstarted(
    warehouse: Ledger, database_url: str
):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.started(delivery_id)
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.delivery_attempt SET lease_ends_at = now() - interval '1 minute' WHERE delivery_id = %(id)s",
            {"id": delivery_id},
        )

    warehouse.run(lambda tx: recording.fail_unstarted(tx, delivery_id, "sign-in failed"))

    assert (warehouse.read(delivery_id).state, attempt_states(warehouse, delivery_id)) == (
        "failed",
        ["crashed", "failed"],
    )
