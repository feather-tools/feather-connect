"""Changes and whole deliveries held for approval, and what an approval then sends (approval-gate, design decisions 3 and 7).

The gate decides what waits (`test_delivery_gate`); here is what holding does in the ledger: the
changes kept as they would be sent, the hold and its waiting records, the attempt that held a whole
delivery; then what a decision does with them, and when what was kept goes.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from server_kit import Ledger, an_order, kept_of

from fcon_sdk.core.gate_judging import Verdict
from fcon_server.delivery import (
    deciding,
    holding,
    kept,
    ledger,
    listing,
    operating,
    recording,
    sending,
    starting,
    verdicts,
)
from fcon_server.delivery.holding import ToHold
from fcon_server.delivery.kept import NewKeptBlock
from fcon_server.delivery.order import Started
from fcon_server.delivery.sending import Change, LeaseLostError
from fcon_server.store.context import Context
from fcon_server.store.tables import CROSS_REFERENCE
from fcon_server.store.transaction import Transaction
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database


def decide(route: Ledger, *, approve: bool, hold_id: UUID | None = None) -> UUID | None:
    """An approver decides the route's one waiting hold, or the one given; gives the delivery it made, if any."""
    caller = Caller(replace(route.tenant, reason="looked at it"), Role.OPERATOR, may_decide_holds=True)
    if hold_id is None:
        [hold_id] = [hold.id for hold in hold_rows(route) if hold.state == "waiting"]
    return deciding.decide(route.store, caller, hold_id, approve=approve, reason="looked at it").made


@dataclass(frozen=True)
class HoldRow:
    id: UUID
    kind: str
    state: str


def hold_rows(route: Ledger) -> list[HoldRow]:
    query = """SELECT id, kind, state FROM fcon.hold
        WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY created_at, id"""
    return route.run(lambda tx: tx.fetch_all(HoldRow, query, {"route_id": route.route_id}))


@dataclass(frozen=True)
class WaitingRow:
    change_id: str
    rule: str | None
    group_digest: str | None
    hold_id: UUID
    kept_block_id: UUID | None
    kept_row: int
    state: str


def waiting_rows(route: Ledger) -> list[WaitingRow]:
    query = """SELECT change_id, rule, group_digest, hold_id, kept_block_id, kept_row, state FROM fcon.waiting_record
        WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY created_at, kept_row, id"""
    return route.run(lambda tx: tx.fetch_all(WaitingRow, query, {"route_id": route.route_id}))


@dataclass(frozen=True)
class DeliveryRow:
    waiting_for_approval: int
    matched_by_rule: dict[str, int]
    verdict: dict[str, Any] | None
    verdict_policy: str | None


def delivery_row(route: Ledger, delivery_id: UUID) -> DeliveryRow:
    query = """SELECT waiting_for_approval, matched_by_rule, verdict, verdict_policy FROM fcon.delivery
        WHERE tenant_id = %(tenant_id)s AND id = %(id)s"""
    found = route.run(lambda tx: tx.fetch_one(DeliveryRow, query, {"id": delivery_id}))
    assert found is not None
    return found


@dataclass(frozen=True)
class Count:
    count: int


def kept_blocks(route: Ledger) -> int:
    query = """SELECT count(*) AS count FROM fcon.kept_change_block k
        JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = k.delivery_id
        WHERE k.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s"""
    found = route.run(lambda tx: tx.fetch_one(Count, query, {"route_id": route.route_id}))
    assert found is not None
    return found.count


def changes_of(route: Ledger, attempt: Started, block: int = 0) -> list[Change]:
    return route.run(lambda tx: sending.block_changes(tx, attempt, block)).changes


def a_started(route: Ledger, *order_ids: int) -> Started:
    return route.started(route.seal(*(an_order(each) for each in order_ids)))


def held(change: Change, rule: str = "price-moves", group: str | None = None, **values: object) -> ToHold:
    return ToHold(kept_of(change, rule=rule, line="amount moves over 30%", **values), group, (rule,))


def held_out(route: Ledger, *order_ids: int) -> UUID:
    """Delivers orders of these ids, all of whose changes wait for approval; gives the delivery."""
    attempt = a_started(route, *order_ids)
    route.take_out(attempt, *(held(each) for each in changes_of(route, attempt)))
    route.finish_without(attempt, *(str(each) for each in order_ids))
    return attempt.delivery_id


# Changes taken out of a delivery.


def test_a_change_taken_out_waits_under_a_hold_of_records(warehouse: Ledger):
    held_out(warehouse, 1001)

    [hold] = hold_rows(warehouse)
    [waiting] = waiting_rows(warehouse)
    assert (hold.kind, hold.state) == ("records", "waiting")
    assert (waiting.change_id, waiting.rule, waiting.hold_id, waiting.state) == (
        "1001#0",
        "price-moves",
        hold.id,
        "waiting",
    )


def test_a_waiting_change_names_the_row_that_keeps_it(warehouse: Ledger):
    held_out(warehouse, 1001, 1002)

    second = waiting_rows(warehouse)[1]

    block_id = second.kept_block_id
    assert block_id is not None
    found = warehouse.run(lambda tx: kept.read(tx, [block_id]))
    assert (second.change_id, found[block_id][second.kept_row].change_id) == ("1002#0", "1002#0")


def test_the_changes_of_two_blocks_wait_under_one_hold(warehouse: Ledger):
    attempt = a_started(warehouse, 1001, 1002)
    first, second = changes_of(warehouse, attempt)

    warehouse.take_out(attempt, held(first))
    warehouse.take_out(attempt, held(second), block=1)

    assert len(hold_rows(warehouse)) == 1
    assert delivery_row(warehouse, attempt.delivery_id).waiting_for_approval == 2


def test_each_group_has_a_hold_of_its_own(warehouse: Ledger):
    attempt = a_started(warehouse, 1001, 1002, 1003)
    first, second, third = changes_of(warehouse, attempt)

    changes = held(first, group="dairy-digest"), held(second, group="bakery-digest"), held(third, group="dairy-digest")
    warehouse.take_out(attempt, *changes, per_group=True)

    by_change = {row.change_id: (row.hold_id, row.group_digest) for row in waiting_rows(warehouse)}
    assert len(hold_rows(warehouse)) == 2
    assert by_change["1001#0"] == by_change["1003#0"] != by_change["1002#0"]


def test_a_change_taken_out_is_not_held_again_by_a_later_attempt(warehouse: Ledger):
    attempt = a_started(warehouse, 1001)
    change = changes_of(warehouse, attempt)[0]
    warehouse.take_out(attempt, held(change))

    warehouse.take_out(attempt, held(change))

    row = delivery_row(warehouse, attempt.delivery_id)
    assert (len(waiting_rows(warehouse)), row.waiting_for_approval, kept_blocks(warehouse)) == (1, 1, 1)
    assert row.matched_by_rule == {"price-moves": 1}


def test_what_an_attempt_took_out_is_told_by_its_change_ids(warehouse: Ledger):
    delivery_id = held_out(warehouse, 1001)

    assert warehouse.run(lambda tx: sending.taken_out(tx, delivery_id)) == {"1001#0"}


def test_an_attempt_that_lost_its_lease_holds_nothing(warehouse: Ledger):
    attempt = a_started(warehouse, 1001)
    change = changes_of(warehouse, attempt)[0]

    with pytest.raises(LeaseLostError):
        warehouse.take_out(replace(attempt, attempt=9), held(change))

    assert waiting_rows(warehouse) == []


# Approving them.


def approved(route: Ledger) -> Started:
    """The route's hold approved, and what it released started."""
    made = decide(route, approve=True)
    assert made is not None
    return route.started(made)


def test_an_approval_releases_the_changes_as_they_were_kept(warehouse: Ledger):
    attempt = a_started(warehouse, 1001)
    change = changes_of(warehouse, attempt)[0]
    in_euros = {"order_id": 1001, "amount": Decimal("9.50"), "note": None}
    warehouse.take_out(attempt, held(change, sent_key="E-1001", record=in_euros))
    warehouse.finish_without(attempt, "1001")

    released = approved(warehouse)

    block = warehouse.run(lambda tx: sending.block_changes(tx, released, 0))
    assert warehouse.read(released.delivery_id).content == "kept"
    assert block.is_ready
    assert [(each.change_id, each.sent_key, each.fields) for each in block.changes] == [("1001#0", "E-1001", in_euros)]


def test_both_lines_of_a_split_record_go(warehouse: Ledger):
    attempt = a_started(warehouse, 1001)
    change = changes_of(warehouse, attempt)[0]
    lines = [held(change, change_id=f"1001#{n}", sent_key=f"1001 {item}") for n, item in enumerate(["pen", "ink"])]
    warehouse.take_out(attempt, *lines)
    warehouse.finish_without(attempt, "1001")

    released = approved(warehouse)

    assert [each.sent_key for each in changes_of(warehouse, released)] == ["1001 pen", "1001 ink"]


def test_a_kept_delete_goes_with_what_it_carried(warehouse: Ledger):
    attempt = a_started(warehouse, 1001)
    change = changes_of(warehouse, attempt)[0]
    warehouse.take_out(attempt, held(change, op="delete", record=None))
    warehouse.finish_without(attempt, "1001")

    [delete] = changes_of(warehouse, approved(warehouse))

    assert (delete.op, delete.fields) == ("delete", {})


def test_approved_changes_go_in_the_order_they_would_have_gone(warehouse: Ledger):
    held_out(warehouse, 1003, 1001, 1002)

    released = approved(warehouse)

    assert [each.key for each in changes_of(warehouse, released)] == ["1003", "1001", "1002"]


def test_approved_changes_go_in_blocks_of_the_routes_size(
    warehouse: Ledger, set_setting: Callable[[Context, UUID, str, str], None]
):
    set_setting(warehouse.tenant, warehouse.route_id, "batch-size", "2")
    attempt = a_started(warehouse, 1003, 1001, 1002)
    first, second = changes_of(warehouse, attempt)
    [third] = changes_of(warehouse, attempt, 1)
    warehouse.take_out(attempt, held(first), held(second))
    warehouse.take_out(attempt, held(third), block=1)
    warehouse.finish_without(attempt, "1001", "1002", "1003")

    released = approved(warehouse)

    assert [[each.key for each in changes_of(warehouse, released, number)] for number in (0, 1)] == [
        ["1003", "1001"],
        ["1002"],
    ]


def test_an_approved_change_older_than_what_the_route_holds_is_replaced(warehouse: Ledger):
    held_out(warehouse, 1001)
    made = decide(warehouse, approve=True)
    newer = warehouse.seal(an_order(1001, amount="30.00"))
    assert made is not None
    warehouse.run(lambda tx: _taken_at(tx, warehouse, newer))
    released = warehouse.started(made)

    block = warehouse.run(lambda tx: sending.block_changes(tx, released, 0))

    assert (block.changes, block.replaced) == ([], 1)


def _taken_at(tx: Transaction, route: Ledger, delivery_id: UUID) -> None:
    """The destination has order 1001 from the delivery, as another sender recorded it."""
    values = {"route_id": route.route_id, "dataset_id": route.dataset_id, "key": "1001", "change_id": "1001#0"}
    tx.insert(CROSS_REFERENCE, {**values, "delivery_id": delivery_id, "applied_commit": 2})


def test_a_refused_approved_change_is_set_aside_where_its_record_is(warehouse: Ledger):
    held_from = held_out(warehouse, 1001)
    released = approved(warehouse)
    [change] = changes_of(warehouse, released)

    warehouse.run(
        lambda tx: recording.block_done(tx, released, 0, [recording.Answer.to(change, "refused", reason="no")])
    )

    query = "SELECT version_id AS id FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s"
    found = warehouse.run(lambda tx: tx.fetch_one(Id, query, {"id": warehouse.route_id}))
    assert found == Id(warehouse.read(held_from).version_id)


@dataclass(frozen=True)
class Id:
    id: UUID | None


# When what was kept goes.


def test_an_approval_alone_deletes_nothing(warehouse: Ledger):
    held_out(warehouse, 1001)

    decide(warehouse, approve=True)

    assert kept_blocks(warehouse) == 1


def test_kept_changes_go_once_what_they_were_released_in_is_applied(warehouse: Ledger):
    held_out(warehouse, 1001)

    warehouse.finish_without(approved(warehouse))

    assert (kept_blocks(warehouse), [row.state for row in waiting_rows(warehouse)]) == (0, ["released"])


def test_kept_changes_stay_while_what_they_were_released_in_is_retried(warehouse: Ledger):
    held_out(warehouse, 1001)
    released = approved(warehouse)

    warehouse.run(lambda tx: recording.fail(tx, released, "lasting", "down"))
    warehouse.run(lambda tx: operating.retry(tx, released.delivery_id))

    again = warehouse.started(released.delivery_id)
    assert [each.key for each in changes_of(warehouse, again)] == ["1001"]


def test_kept_changes_go_once_rejected(warehouse: Ledger):
    held_out(warehouse, 1001, 1002)

    decide(warehouse, approve=False)

    assert (kept_blocks(warehouse), {row.state for row in waiting_rows(warehouse)}) == (0, {"set_aside"})


def test_a_block_stays_while_one_of_its_changes_waits(warehouse: Ledger):
    attempt = a_started(warehouse, 1001, 1002)
    first, second = changes_of(warehouse, attempt)
    warehouse.take_out(attempt, held(first, group="a"), held(second, group="b"), per_group=True)
    warehouse.finish_without(attempt, "1001", "1002")

    decide(warehouse, approve=False, hold_id=hold_rows(warehouse)[0].id)

    assert kept_blocks(warehouse) == 1


def test_kept_changes_go_once_newer_ones_replace_them(warehouse: Ledger):
    held_out(warehouse, 1001)

    warehouse.apply(warehouse.seal(an_order(1001, amount="30.00")))

    assert (kept_blocks(warehouse), [row.state for row in waiting_rows(warehouse)]) == (0, ["replaced"])


def test_kept_changes_go_when_the_route_starts_again(warehouse: Ledger):
    held_out(warehouse, 1001)

    warehouse.run(lambda tx: starting.start_route(tx, warehouse.route_id, "restarted"))

    assert kept_blocks(warehouse) == 0


def test_kept_changes_go_when_what_they_were_released_in_is_skipped(warehouse: Ledger):
    held_out(warehouse, 1001)
    made = decide(warehouse, approve=True)
    assert made is not None

    warehouse.run(lambda tx: operating.skip(tx, made, "not wanted"))

    assert (kept_blocks(warehouse), [row.state for row in waiting_rows(warehouse)]) == (0, ["set_aside"])


# A whole delivery.


@dataclass(frozen=True)
class AttemptRow:
    state: str
    is_chargeable: bool


def attempts(route: Ledger, delivery_id: UUID) -> list[AttemptRow]:
    query = """SELECT state, is_chargeable FROM fcon.delivery_attempt
        WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s ORDER BY number"""
    return route.run(lambda tx: tx.fetch_all(AttemptRow, query, {"id": delivery_id}))


def test_a_whole_delivery_is_held_with_all_its_changes_kept(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001), an_order(1002))

    warehouse.hold_whole(delivery_id)

    [block] = warehouse.run(lambda tx: kept.of_whole_delivery(tx, delivery_id))
    assert warehouse.read(delivery_id).state == "held"
    assert [(hold.kind, hold.state) for hold in hold_rows(warehouse)] == [("delivery", "waiting")]
    assert [each.key for each in block.changes] == ["1001", "1002"]


def test_the_attempt_that_held_a_delivery_ends_held_spending_no_try(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))

    warehouse.hold_whole(delivery_id)

    assert attempts(warehouse, delivery_id) == [AttemptRow("held", False)]


def test_a_held_delivery_keeps_the_verdict_with_its_policy(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    verdict = Verdict(is_whole=True, why="would delete 40 of 200 records", mass_delete="would delete 40 of 200 records")

    warehouse.hold_whole(delivery_id, verdict)

    row = delivery_row(warehouse, delivery_id)
    assert (row.verdict, row.verdict_policy) == ({**verdict.as_json(), "shaped": {}}, "the-policy")


def name_of(route: Ledger) -> str:
    return route.run(lambda tx: listing.route_name(tx, route.route_id))


def test_a_held_delivery_is_listed_with_its_own_reason(warehouse: Ledger):
    warehouse.hold_whole(warehouse.seal(an_order(1001)), Verdict(is_whole=True, why="would delete 40 of 200 records"))

    [shown] = warehouse.run(lambda tx: listing.deliveries(tx, name_of(warehouse))).deliveries

    assert (shown.state, shown.reason) == ("held", "would delete 40 of 200 records")


def test_an_approved_delivery_sends_what_was_kept_as_its_own_content(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.hold_whole(delivery_id)

    decide(warehouse, approve=True)

    attempt = warehouse.started(delivery_id)
    block = warehouse.run(lambda tx: sending.block_changes(tx, attempt, 0))
    assert (warehouse.read(delivery_id).content, block.is_ready) == ("changes", True)
    assert [each.key for each in block.changes] == ["1001"]


def test_an_approved_delivery_never_sends_a_record_its_slice_loses(warehouse: Ledger):
    attempt = a_started(warehouse, 1001)
    [change] = changes_of(warehouse, attempt)
    removed = kept_of(change, change_id="1002#0", key="1002", op="delete", record=None, role="removed")

    def hold(tx: Transaction) -> None:
        judged = verdicts.KeptVerdict(Verdict(is_whole=True), "p")
        holding.hold_whole(tx, attempt, [NewKeptBlock.of(0, [kept_of(change), removed])], judged)

    warehouse.run(hold)
    decide(warehouse, approve=True)

    again = warehouse.started(attempt.delivery_id)
    assert [each.key for each in changes_of(warehouse, again)] == ["1001"]


@pytest.mark.parametrize("approve", [True, False])
def test_what_was_kept_of_a_delivery_goes_once_it_ends(warehouse: Ledger, approve: bool):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.hold_whole(delivery_id)

    decide(warehouse, approve=approve)
    if approve:
        assert kept_blocks(warehouse) == 1
        warehouse.finish_without(warehouse.started(delivery_id))

    assert (kept_blocks(warehouse), warehouse.read(delivery_id).state) == (0, "applied" if approve else "skipped")


def test_a_delivery_held_again_keeps_only_its_last_changes(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.hold_whole(delivery_id)
    decide(warehouse, approve=True)

    warehouse.hold_whole(delivery_id)

    assert (kept_blocks(warehouse), [hold.state for hold in hold_rows(warehouse)]) == (1, ["approved", "waiting"])


@pytest.mark.parametrize(
    ("decided", "is_kept", "expected"),
    [(True, True, "as kept"), (True, False, "not seen"), (False, True, "none")],
    ids=["approved", "held-by-an-earlier-version", "never-approved"],
)
def test_an_approval_is_of_what_was_kept(warehouse: Ledger, decided: bool, is_kept: bool, expected: str):
    delivery_id = warehouse.seal(an_order(1001))
    if is_kept:
        warehouse.hold_whole(delivery_id)
    else:
        warehouse.hold_unseen(delivery_id)
    if decided:
        decide(warehouse, approve=True)

    assert warehouse.run(lambda tx: verdicts.approval_of(tx, ledger.read(tx, delivery_id))) == expected


# What an operator does with a held delivery.


def test_a_held_delivery_skipped_needs_no_catch_up(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.hold_whole(delivery_id)

    assert warehouse.run(lambda tx: operating.skip(tx, delivery_id, "not wanted")) is None


def test_a_rejected_delivery_part_of_which_was_sent_is_caught_up(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    warehouse.run(lambda tx: sending.mark_block_started(tx, attempt, 0))
    warehouse.run(lambda tx: recording.fail(tx, attempt, "lasting", "down"))
    warehouse.run(lambda tx: operating.retry(tx, delivery_id))
    warehouse.hold_whole(delivery_id)

    made = decide(warehouse, approve=False)

    assert made is not None and warehouse.read(made).kind == "catch_up"


def test_a_rejected_delivery_that_only_failed_to_be_judged_needs_no_catch_up(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    warehouse.run(lambda tx: recording.fail(tx, attempt, "lasting", "the tills could not be read"))
    warehouse.run(lambda tx: operating.retry(tx, delivery_id))
    warehouse.hold_whole(delivery_id)

    assert decide(warehouse, approve=False) is None


# A kept verdict.


def test_a_verdict_is_kept_for_the_attempt_that_resumes(warehouse: Ledger):
    attempt = a_started(warehouse, 1001)
    judged = verdicts.KeptVerdict(Verdict(mass_delete="would delete 40 of 200 records"), "p1")

    warehouse.run(lambda tx: verdicts.keep_verdict(tx, attempt.delivery_id, judged))

    assert warehouse.run(lambda tx: verdicts.kept_verdict(tx, attempt.delivery_id)) == judged


def test_a_delivery_not_judged_whole_has_no_verdict(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))

    assert warehouse.run(lambda tx: verdicts.kept_verdict(tx, delivery_id)) is None


def test_matches_add_up_by_rule(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    for matched in ({"low": 2}, {"low": 1, "moves": 1}, {}):
        warehouse.run(lambda tx, matched=matched: verdicts.add_matched(tx, delivery_id, matched))

    assert delivery_row(warehouse, delivery_id).matched_by_rule == {"low": 3, "moves": 1}
