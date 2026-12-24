"""A delivery judged by its route's policy as it is sent (approval-gate, design decisions 1 to 4, 6 and 7).

Each test seals orders by day into a route of its own and delivers them through `gate_kit`'s host,
`Shop`. The rules themselves are tested in `test_gate_judging`; here is what a
delivery does with them.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import UUID

import psycopg
import pytest
from gate_kit import (
    DAY,
    NO_LIMITS,
    OVER_TWO,
    PRICE_MOVES,
    Id,
    NewRoute,
    Shop,
    approve,
    deliver,
    judged,
    kept_changes,
    matched,
    new_route,
    prices,
    send,
    waiting,
)
from server_kit import Ledger, a_catalog, an_order

from fcon_sdk.boundary.judging import ShapedBlock
from fcon_sdk.boundary.secrets import MASK, Redactor
from fcon_sdk.changes import Change, ChangeBlock
from fcon_sdk.core.keys import change_id
from fcon_server.data.blocks import decode_records
from fcon_server.delivery import (
    gate,
    ledger,
    listing,
    operating,
    outgoing,
    recording,
    releasing,
    routes,
    sending,
    starting,
)
from fcon_server.delivery.gate import CannotKeepError, ShapedOtherwiseError
from fcon_server.delivery.gate_blocks import AttemptBlocks
from fcon_server.delivery.gate_host import CannotReadError, Written
from fcon_server.store.context import Context
from fcon_server.store.tables import WAITING_RECORD
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database


@pytest.fixture
def route(store: Store, tenant: Context) -> NewRoute:
    return new_route(store, tenant)


# When nothing needs judging.


@pytest.mark.parametrize("settings", [{"approval": "never"}, {}], ids=["no-approval", "few-deletes"])
def test_a_delivery_nothing_can_hold_is_not_judged(route: NewRoute, settings: dict[str, str]):
    shop, prices_out = Shop(), route(settings)
    attempt = prices_out.started(prices_out.seal(an_order(1001)))

    assert judged(prices_out, shop, attempt) is None
    assert shop.shaped == 0


@pytest.mark.parametrize(("transforms", "is_judged"), [([], False), (["shop.discontinued"], True)])
def test_a_slices_state_has_deletes_only_a_transform_can_make(route: NewRoute, transforms: list[str], is_judged: bool):
    shop, prices_out = Shop(), route({**OVER_TWO, "mass-delete-number": "0"}, transforms=transforms)
    prices_out.seal(an_order(1001))
    prices_out.run(lambda tx: starting.start_route(tx, prices_out.route_id, "restarted"))

    judged(prices_out, shop, prices_out.started(prices_out.deliveries()[-1]))

    assert (shop.shaped == 1) is is_judged


def test_a_delivery_being_reversed_is_not_judged(route: NewRoute):
    shop, archive = Shop(), route({"approval": "every-record"}, destination={"can_reverse": True})
    delivery_id = archive.seal(an_order(1001))
    archive.apply(delivery_id)
    archive.run(lambda tx: operating.reverse(tx, delivery_id, "wrong"))

    assert judged(archive, shop, archive.started(delivery_id)) is None


# One change at a time.


def test_a_change_a_rule_matches_waits_and_the_rest_go(route: NewRoute):
    shop, prices_out = Shop(has={"1001#0": {"amount": "5.00"}, "1002#0": {"amount": "9.00"}}), route(PRICE_MOVES)

    delivery_id = deliver(prices_out, shop, *prices(o1001="10.00", o1002="10.00"))

    assert (shop.got, waiting(prices_out)) == ([("upsert", "1002")], [("1001", "price-moves")])
    assert prices_out.read(delivery_id).state == "applied"


def test_what_waits_is_kept_with_what_the_destination_has_and_why(route: NewRoute):
    shop, prices_out = Shop(has={"1001#0": {"amount": Decimal("5.00")}}), route(PRICE_MOVES)

    deliver(prices_out, shop, *prices(o1001="10.00"))

    [change] = kept_changes(prices_out)
    assert (change.current, change.known_from, change.rule) == (
        {"amount": Decimal("5.00")},
        "destination",
        "price-moves",
    )
    assert (change.line, change.why) == ("amount moves over 30%", "amount moves from 5.00 to 10.00, more than 30%")


def test_a_destination_that_cannot_be_read_is_compared_with_what_was_last_sent(route: NewRoute):
    shop, prices_out = Shop(), route({**PRICE_MOVES, "batch-size": "1"})
    deliver(prices_out, shop, *prices(o1001="5.00"))

    deliver(prices_out, shop, *prices(o1001="10.00"))

    [change] = kept_changes(prices_out)
    assert (change.known_from, (change.current or {})["amount"]) == ("last sent", "5.00")


def test_a_record_the_destination_could_not_say_is_compared_with_what_was_last_sent(route: NewRoute):
    shop, prices_out = Shop(has={}), route(PRICE_MOVES)
    deliver(prices_out, shop, *prices(o1001="5.00"))

    deliver(prices_out, shop, *prices(o1001="10.00"))

    assert [each.known_from for each in kept_changes(prices_out)] == ["last sent"]


def test_a_change_of_a_record_nothing_is_known_of_waits(route: NewRoute, database_url: str):
    shop, prices_out = Shop(), route(PRICE_MOVES)
    first = deliver(prices_out, shop, *prices(o1001="5.00"))
    with psycopg.connect(database_url) as connection:
        connection.execute("DELETE FROM fcon.delivery_answer WHERE delivery_id = %s", [first])

    deliver(prices_out, shop, *prices(o1001="5.10"))

    assert [(each.known_from, each.current) for each in kept_changes(prices_out)] == [("not known", None)]


def test_a_failed_read_before_judging_sends_nothing(route: NewRoute):
    shop, prices_out = Shop(cannot_read=True), route(PRICE_MOVES)

    with pytest.raises(CannotReadError, match="the shop is closed"):
        deliver(prices_out, shop, *prices(o1001="10.00"))

    assert (shop.got, waiting(prices_out)) == ([], [])


def test_a_failed_read_after_judging_keeps_what_was_last_sent(route: NewRoute):
    shop, prices_out = Shop(), route({"approval-rule.low": "amount below 6.00"})
    deliver(prices_out, shop, *prices(o1001="9.00"))
    shop.cannot_read = True

    deliver(prices_out, shop, *prices(o1001="5.00"))

    [change] = kept_changes(prices_out)
    assert (change.known_from, (change.current or {})["amount"]) == ("last sent", "9.00")


def test_every_record_waits_one_by_one_when_the_route_says_so(route: NewRoute):
    shop, prices_out = Shop(), route({"approval": "every-record"})

    deliver(prices_out, shop, an_order(1001), an_order(1002))

    assert (shop.got, waiting(prices_out)) == ([], [("1001", None), ("1002", None)])


def test_a_block_with_nothing_left_to_send_is_never_written(route: NewRoute):
    shop, prices_out = Shop(), route({"approval": "every-record"})

    deliver(prices_out, shop, an_order(1001))

    assert shop.written == []


def test_each_group_waits_under_a_hold_of_its_own(route: NewRoute):
    shop = Shop()
    by_amount = route({"approval": "by-group", "approval-group": "amount"})

    deliver(by_amount, shop, *prices(o1001="1.00", o1002="2.00", o1003="1.00"))

    query = "SELECT id FROM fcon.hold WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s"
    assert len(by_amount.run(lambda tx: tx.fetch_all(Id, query, {"id": by_amount.route_id}))) == 2


def test_a_rule_that_holds_its_group_holds_the_changes_of_other_blocks_too(route: NewRoute):
    settings = {"approval-group": "note", "approval-rule.low": "amount below 2.00, hold group", "batch-size": "1"}
    shop, by_note = Shop(), route(settings)
    records = [
        {**an_order(1001, amount="5.00"), "note": "dairy"},
        {**an_order(1002, amount="5.00"), "note": "bakery"},
        {**an_order(1003, amount="1.00"), "note": "dairy"},
    ]

    deliver(by_note, shop, *records)

    assert (shop.got, waiting(by_note)) == ([("upsert", "1002")], [("1001", "low"), ("1003", "low")])


def test_a_watched_rule_counts_what_it_matches_and_holds_nothing(route: NewRoute):
    shop = Shop(has={"1001#0": {"amount": "5.00"}})
    watched = route({**PRICE_MOVES, "approval": "watch"})

    delivery_id = deliver(watched, shop, *prices(o1001="10.00"))

    assert (shop.got, waiting(watched)) == ([("upsert", "1001")], [])
    assert matched(watched, delivery_id) == {"price-moves": 1}
    shown = watched.run(lambda tx: listing.deliveries(tx, listing.route_name(tx, watched.route_id)))
    assert [each.matched_by_rule for each in shown.deliveries] == [{"price-moves": 1}]


def test_a_block_recorded_already_counts_its_matches_once(route: NewRoute):
    shop = Shop()
    watched = route({"approval-rule.low": "amount below 6.00", "approval": "watch"})
    attempt = watched.started(watched.seal(*prices(o1001="5.00")))
    answer = judged(watched, shop, attempt)

    for _ in range(2):
        answer.send(sending.BlockToSend(0, maybe_sent=False))

    assert matched(watched, attempt.delivery_id) == {"low": 1}


def test_every_released_record_may_be_a_delete(route: NewRoute):
    shop, prices_out = Shop(), route({**OVER_TWO, "mass-delete-number": "0"})
    prices_out.seal(an_order(1001))
    released = prices_out.run(lambda tx: _released_again(tx, prices_out))

    send(prices_out, shop, prices_out.started(released))

    # Judged whole, then shaped again as it is sent and compared with what was judged.
    assert (shop.shaped, shop.got) == (2, [("upsert", "1001")])


def _released_again(tx: Transaction, route: Ledger) -> UUID:
    """The route's one delivery skipped, and its record sent again as a parent's arrival would release it."""
    [delivery_id] = [each.id for each in tx.fetch_all(Id, _OF_ROUTE, {"id": route.route_id})]
    delivery = ledger.read(tx, delivery_id)
    where = {"block_number": 1, "row_index": 0, "key": "1001", "waits_for": "parent", "state": "waiting"}
    parent = {"parent_key": "1", "parent_route_id": route.route_id}
    ids = {"route_id": route.route_id, "delivery_id": delivery_id, "version_id": delivery.version_id}
    values = {**ids, **where, **parent}
    row = tx.insert(WAITING_RECORD, values)
    operating.skip(tx, delivery_id, "sent again")
    record = releasing.Waiting(
        UUID(str(row["id"])), route.route_id, delivery_id, delivery.version_id, 1, 0, "1001", 1, 1
    )
    made = releasing.release(tx, route.dataset_id, delivery.partition_id, [record], "records")
    assert made is not None
    return made


_OF_ROUTE = "SELECT id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s"


def replaces_slice(on: Ledger, shop: Shop, delivery_id: UUID) -> bool:
    """Whether the gate takes the delivery, started, to replace its slice."""
    attempt = on.started(delivery_id)
    return on.run(
        lambda tx: (
            AttemptBlocks(
                on.store, on.tenant, attempt, shop, routes.route(tx, on.route_id), ledger.read(tx, delivery_id)
            ).replaces_slice
        )
    )


def test_a_slices_state_replaces_it_and_a_release_of_some_of_its_records_does_not(route: NewRoute):
    shop, price_list, other_list = Shop(), *(replacing(route, {"approval": "every-delivery"}) for _ in range(2))
    price_list.seal(an_order(1001))
    released = price_list.run(lambda tx: _released_again(tx, price_list))

    assert replaces_slice(other_list, shop, other_list.seal(an_order(1001))) is True
    assert replaces_slice(price_list, shop, released) is False


def test_the_routes_own_precondition_holds_what_it_says_yes_to(route: NewRoute):
    shop = Shop(says_yes_to=frozenset({"1001"}))
    prices_out = route({"approval-rule.big-order": "flow code"})

    deliver(prices_out, shop, an_order(1001), an_order(1002))

    assert (waiting(prices_out), set(shop.asked)) == ([("1001", "big-order")], {frozenset({"big-order"})})


def test_a_change_an_earlier_attempt_took_out_is_neither_sent_nor_held_again(route: NewRoute):
    shop, prices_out = Shop(), route({"approval-rule.low": "amount below 6.00"})
    delivery_id = prices_out.seal(*prices(o1001="5.00", o1002="9.00"))
    first = prices_out.started(delivery_id)
    answer = judged(prices_out, replace_write(shop, OSError("the line dropped")), first)
    with pytest.raises(OSError, match="the line dropped"):
        answer.send(sending.BlockToSend(0, maybe_sent=False))
    prices_out.run(lambda tx: recording.fail(tx, first, "passing", "the line dropped"))

    send(prices_out, shop, prices_out.started(delivery_id))

    assert (shop.got, waiting(prices_out)) == ([("upsert", "1002")], [("1001", "low")])


def test_what_was_taken_out_is_left_out_once_the_route_needs_no_approval(
    route: NewRoute, set_setting: Callable[[Context, UUID, str, str], None]
):
    shop, prices_out = Shop(), route({"approval": "every-record"})
    delivery_id = prices_out.seal(an_order(1001))
    first = prices_out.started(delivery_id)
    judged(prices_out, shop, first).send(sending.BlockToSend(0, maybe_sent=False))
    set_setting(prices_out.tenant, prices_out.route_id, "approval", "never")
    prices_out.run(lambda tx: _undo_blocks(tx, delivery_id))
    prices_out.run(lambda tx: recording.fail(tx, first, "passing", "cut short"))

    send(prices_out, shop, prices_out.started(delivery_id))

    assert (shop.got, waiting(prices_out)) == ([], [("1001", None)])


def _undo_blocks(tx: Transaction, delivery_id: UUID) -> None:
    """The delivery's blocks not done, as if its sender stopped before it recorded them."""
    params = {"id": delivery_id}
    tx.execute("DELETE FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s", params)
    tx.execute("DELETE FROM fcon.delivery_block WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s", params)


def replace_write(shop: Shop, error: Exception) -> Shop:
    """The shop, but whose writes fail."""

    class Broken(Shop):
        def write(self, block: ChangeBlock) -> Written:
            raise error

    return Broken(shop.mask, shop.shape_of, shop.has)


# Approving what waited.


def test_an_approved_change_goes_as_it_was_kept_and_is_not_judged_again(route: NewRoute):
    shop, prices_out = Shop(), route({"approval": "every-record"})
    deliver(prices_out, shop, an_order(1001))
    released = approve(prices_out)
    assert released is not None
    shaped = shop.shaped

    state = send(prices_out, shop, prices_out.started(released))

    assert (state, shop.got, shop.shaped, waiting(prices_out)) == ("applied", [("upsert", "1001")], shaped, [])


def test_an_approved_release_whose_kept_changes_are_gone_is_not_reversed_unseen(route: NewRoute):
    shop, prices_out = Shop(), route({"approval": "every-record"}, destination={"can_reverse": True})
    deliver(prices_out, shop, an_order(1001))
    released = approve(prices_out)
    assert released is not None
    send(prices_out, shop, prices_out.started(released))  # applied, and what was kept of it then dropped

    with pytest.raises(operating.OperationRefusedError, match="no longer kept"):
        prices_out.run(lambda tx: operating.reverse(tx, released, "wrong"))

    assert prices_out.read(released).state == "applied"


def test_both_lines_of_a_split_order_go_once_approved(route: NewRoute):
    def lines(change: Change) -> list[Change]:
        return [replace(change, change_id=change_id(change.key, n), key=f"{change.key}-{n}") for n in range(2)]

    shop, prices_out = Shop(shape_of=lines), route({"approval": "every-record"})
    deliver(prices_out, shop, an_order(1001))
    released = approve(prices_out)
    assert released is not None

    send(prices_out, shop, prices_out.started(released))

    assert shop.got == [("upsert", "1001-0"), ("upsert", "1001-1")]


# A mass delete.


def test_too_many_deletes_wait_and_the_other_changes_go(route: NewRoute):
    shop, prices_out = Shop(), route(OVER_TWO)
    deliver(prices_out, shop, *(an_order(each) for each in range(1001, 1005)))
    shop.written.clear()

    deliver(prices_out, shop, *prices(o1001="20.00"), slices=DAY)

    assert shop.got == [("upsert", "1001")]
    assert waiting(prices_out) == [(key, "mass delete") for key in ("1002", "1003", "1004")]
    assert {each.why for each in kept_changes(prices_out)} == {"would delete 3 of 4 records"}


def test_judging_a_whole_delivery_reads_the_destination_only_where_its_verdict_needs_it(route: NewRoute):
    shop = Shop(has={f"{each}#0": {"amount": "10.00"} for each in range(1001, 1005)})
    prices_out = route({**OVER_TWO, **PRICE_MOVES})
    deliver(prices_out, shop, *(an_order(each) for each in range(1001, 1005)))
    shop.reads = 0

    deliver(prices_out, shop, *prices(o1001="11.00"), slices=DAY)

    assert waiting(prices_out) == [(key, "mass delete") for key in ("1002", "1003", "1004")]
    assert shop.reads == 1  # as the block is sent; judging the whole delivery read nothing (budget option 2)


def test_deletes_within_the_limit_go(route: NewRoute):
    shop, prices_out = Shop(), route(OVER_TWO)
    deliver(prices_out, shop, *(an_order(each) for each in range(1001, 1004)))

    deliver(prices_out, shop, an_order(1001), slices=DAY)

    assert (waiting(prices_out), shop.got[3:]) == ([], [("delete", "1002"), ("delete", "1003")])


def test_records_a_transform_deletes_count_as_deletes(route: NewRoute):
    def discontinued(change: Change) -> list[Change]:
        return [replace(change, op="delete", record=None, change_id=each) for each in change.dest_ids]

    shop, prices_out = Shop(), route(OVER_TWO, transforms=["shop.discontinued"])
    deliver(prices_out, shop, *(an_order(each) for each in range(1001, 1004)))
    shop.shape_of = discontinued

    deliver(prices_out, shop, *(an_order(each, amount="11.00") for each in range(1001, 1004)))

    assert [key for key, _ in waiting(prices_out)] == ["1001", "1002", "1003"]


def test_a_resumed_attempt_keeps_the_verdict_of_the_first(route: NewRoute):
    shop, prices_out = Shop(), route(OVER_TWO)
    deliver(prices_out, shop, *(an_order(each) for each in range(1001, 1005)))
    delivery_id = prices_out.seal(an_order(1001), slices=DAY)
    first = prices_out.started(delivery_id)
    judged(prices_out, shop, first)
    prices_out.run(lambda tx: recording.fail(tx, first, "passing", "cut short"))
    shaped = shop.shaped

    judged(prices_out, shop, prices_out.started(delivery_id))

    assert shop.shaped == shaped


def test_a_delete_the_destination_skips_is_recorded_as_skipped(route: NewRoute):
    shop, prices_out = Shop(skips_deletes=True), route({**OVER_TWO, "approval-rule.low": "amount below 1.00"})
    deliver(prices_out, shop, *(an_order(each) for each in range(1001, 1005)))

    delivery_id = deliver(prices_out, shop, an_order(1001), slices=DAY)

    answers = prices_out.run(lambda tx: _answers(tx, delivery_id))
    assert (waiting(prices_out), [each for each in answers if each[1] == "skipped"]) == (
        [],
        [(key, "skipped", "the destination skips deletes") for key in ("1002", "1003", "1004")],
    )


@dataclass(frozen=True)
class Data:
    data: bytes


def _answers(tx: Transaction, delivery_id: UUID) -> list[tuple[str, str, str | None]]:
    """The delivery's answers: each key, its outcome and why."""
    query = "SELECT data FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    found = [
        row.fields for block in tx.fetch_all(Data, query, {"id": delivery_id}) for row in decode_records(block.data)
    ]
    return sorted((each["key"], each["outcome"], each["reason"]) for each in found)


# A delivery that waits whole.


def test_a_route_that_approves_every_delivery_holds_it_whole(route: NewRoute):
    shop, prices_out = Shop(has={"1001#0": {"amount": "5.00"}}), route({"approval": "every-delivery"})

    delivery_id = deliver(prices_out, shop, an_order(1001))

    [change] = kept_changes(prices_out)
    assert (prices_out.read(delivery_id).state, shop.got) == ("held", [])
    assert (change.current, change.known_from, change.role) == ({"amount": "5.00"}, "destination", "sent")


def test_what_ends_the_task_commits_with_the_hold(route: NewRoute):
    shop, prices_out = Shop(), route({"approval": "every-delivery"})
    attempt = prices_out.started(prices_out.seal(an_order(1001)))
    states: list[str] = []

    def on_held(tx: Transaction) -> None:
        states.append(ledger.read(tx, attempt.delivery_id).state)

    assert (judged(prices_out, shop, attempt, on_held), states) == ("held", ["held"])


def test_a_rule_that_holds_the_delivery_sends_nothing_of_it(route: NewRoute):
    settings = {"approval-rule.low": "amount below 1.00, hold delivery", "batch-size": "1"}
    shop, prices_out = Shop(), route(settings)

    delivery_id = deliver(prices_out, shop, *prices(o1001="5.00", o1002="0.50"))

    assert (prices_out.read(delivery_id).state, shop.got) == ("held", [])
    assert [(each.key, each.rule) for each in kept_changes(prices_out)] == [("1001", None), ("1002", "low")]


def test_an_approved_delivery_sends_what_was_kept(route: NewRoute):
    shop, prices_out = Shop(), route({"approval": "every-delivery"})
    delivery_id = deliver(prices_out, shop, an_order(1001), an_order(1002))
    approve(prices_out)
    shaped = shop.shaped

    state = send(prices_out, shop, prices_out.started(delivery_id))

    assert (state, shop.got, shop.shaped) == ("applied", [("upsert", "1001"), ("upsert", "1002")], shaped)


def test_an_approved_delivery_records_the_deletes_the_destination_skips(route: NewRoute):
    shop, prices_out = Shop(skips_deletes=True), route({"approval": "every-delivery"})
    first = deliver(prices_out, shop, an_order(1001), an_order(1002))
    approve(prices_out)
    send(prices_out, shop, prices_out.started(first))
    delivery_id = deliver(prices_out, shop, an_order(1001, amount="11.00"), slices=DAY)
    approve(prices_out)

    send(prices_out, shop, prices_out.started(delivery_id))

    answers = prices_out.run(lambda tx: _answers(tx, delivery_id))
    assert [each[:2] for each in answers] == [("1001", "applied"), ("1002", "skipped")]


def test_a_delivery_approved_before_its_changes_were_kept_waits_once_more(route: NewRoute):
    shop, prices_out = Shop(), route({"approval": "every-delivery"})
    delivery_id = prices_out.seal(an_order(1001))
    prices_out.hold_unseen(delivery_id)
    approve(prices_out)

    state = send(prices_out, shop, prices_out.started(delivery_id))

    assert (state, [each.key for each in kept_changes(prices_out)]) == ("held", ["1001"])


def test_one_approved_before_the_gate_waits_once_more_even_if_nothing_holds_it_now(route: NewRoute):
    shop, prices_out = Shop(), route({"approval": "never"})
    delivery_id = prices_out.seal(an_order(1001))
    prices_out.hold_unseen(delivery_id)
    approve(prices_out)

    assert send(prices_out, shop, prices_out.started(delivery_id)) == "held"


# A route that replaces slices.


def replacing(route: NewRoute, settings: Mapping[str, str]) -> Ledger:
    return route(settings, write_mode="replace_slice")


def test_a_match_on_a_route_that_replaces_slices_holds_the_whole_delivery(route: NewRoute):
    shop, price_list = Shop(), replacing(route, {"approval-rule.low": "amount below 1.00", **NO_LIMITS})

    delivery_id = deliver(price_list, shop, *prices(o1001="5.00", o1002="0.50"))

    assert (price_list.read(delivery_id).state, shop.got) == ("held", [])


def test_a_slice_nothing_matches_is_replaced(route: NewRoute):
    shop, price_list = Shop(), replacing(route, {"approval-rule.low": "amount below 1.00", **NO_LIMITS})

    deliver(price_list, shop, *prices(o1001="5.00", o1002="6.00"))

    assert ([block.kind for block in shop.written], len(shop.got)) == (["complete"], 2)


def test_a_field_not_sent_to_a_replaced_slice_is_judged_as_cleared(route: NewRoute):
    def without_amount(change: Change) -> list[Change]:
        return [replace(change, record={"order_id": 1001})]

    shop = Shop(shape_of=without_amount, has={"1001#0": {"amount": "5.00"}})
    price_list = replacing(route, {**PRICE_MOVES, **NO_LIMITS})

    delivery_id = deliver(price_list, shop, an_order(1001))

    assert price_list.read(delivery_id).state == "held"


def test_a_replacement_shaped_otherwise_when_sent_than_when_judged_fails_and_sends_nothing(route: NewRoute):
    passes: list[str] = []

    def cheaper_the_second_time(change: Change) -> list[Change]:
        passes.append(change.key)
        amount = "5.00" if len(passes) == 1 else "0.50"
        return [replace(change, record={**(change.record or {}), "amount": amount})]

    shop = Shop(shape_of=cheaper_the_second_time)
    price_list = replacing(route, {"approval-rule.low": "amount below 1.00", **NO_LIMITS})

    with pytest.raises(ShapedOtherwiseError, match="answered otherwise when sending than when judging"):
        deliver(price_list, shop, an_order(1001))

    assert shop.got == []


def otherwise_from(change_number: int) -> tuple[Shop, list[str]]:
    """A shop whose transform makes the amount 0.50, not 5.00, from its `change_number`th change shaped on."""
    passes: list[str] = []

    def cheaper_later(change: Change) -> list[Change]:
        passes.append(change.key)
        amount = "5.00" if len(passes) < change_number else "0.50"
        return [replace(change, record={**(change.record or {}), "amount": amount})]

    return Shop(shape_of=cheaper_later), passes


def test_a_replacement_sent_to_another_key_than_it_was_judged_for_fails(route: NewRoute):
    passes: list[str] = []

    def elsewhere_the_second_time(change: Change) -> list[Change]:
        passes.append(change.key)
        return [replace(change, key="A" if len(passes) == 1 else "B")]

    shop = Shop(shape_of=elsewhere_the_second_time)
    price_list = replacing(route, {"approval-rule.low": "amount below 1.00", **NO_LIMITS})

    with pytest.raises(ShapedOtherwiseError):
        deliver(price_list, shop, an_order(1001))

    assert shop.got == []


def test_what_was_judged_is_told_by_the_pieces_that_go_whatever_was_taken_out_of_the_block():
    piece = Change("1001#0", "upsert", "1001", {"amount": "5.00"}, "idem")
    sent = ShapedBlock((piece,), preconditions={"1001#0": frozenset({"clearance"})})
    with_a_follower = ShapedBlock(
        (piece,), skipped=("1002",), preconditions={**sent.preconditions, "1003#0": frozenset({"clearance"})}
    )

    assert gate.shaped_digest(with_a_follower) == gate.shaped_digest(sent)
    assert gate.shaped_digest(ShapedBlock((piece,))) != gate.shaped_digest(sent)


def test_a_resumed_attempt_compares_its_blocks_with_what_the_first_one_judged(route: NewRoute):
    shop, _ = otherwise_from(2)
    price_list = replacing(route, {"approval-rule.low": "amount below 1.00", **NO_LIMITS})
    delivery_id = price_list.seal(an_order(1001))
    first = price_list.started(delivery_id)
    judged(price_list, shop, first)  # judged whole, then cut short before its block is sent
    price_list.run(lambda tx: recording.fail(tx, first, "passing", "cut short"))

    with pytest.raises(ShapedOtherwiseError):
        send(price_list, shop, price_list.started(delivery_id))

    assert shop.got == []


def test_a_delivery_judged_whole_with_nothing_held_is_sent_through_the_gate_and_compared(route: NewRoute):
    shop, prices_out = Shop(), route(OVER_TWO, transforms=["shop.cheaper"])
    deliver(prices_out, shop, *(an_order(each) for each in range(1001, 1005)))
    shop.shape_of = otherwise_from(4)[0].shape_of  # judging shapes the three changes, sending them again

    with pytest.raises(ShapedOtherwiseError):
        deliver(prices_out, shop, *prices(o1001="11.00", o1002="11.00", o1003="11.00"))


def test_a_whole_hold_kept_from_otherwise_shaped_blocks_fails_and_keeps_nothing(route: NewRoute):
    shop, _ = otherwise_from(2)
    price_list = replacing(route, {"approval": "every-delivery"})

    with pytest.raises(ShapedOtherwiseError):
        deliver(price_list, shop, an_order(1001))

    assert kept_changes(price_list) == []


def test_records_a_replacement_leaves_out_are_shown_as_removed(route: NewRoute):
    shop, price_list = Shop(), replacing(route, OVER_TWO)
    deliver(price_list, shop, *(an_order(each) for each in range(1001, 1005)))

    delivery_id = deliver(price_list, shop, an_order(1001), slices=DAY)

    removed = [each for each in kept_changes(price_list) if each.role == "removed"]
    assert price_list.read(delivery_id).state == "held"
    assert [(each.key, each.op, each.why) for each in removed] == [
        (key, "delete", "would delete 3 of 4 records") for key in ("1002", "1003", "1004")
    ]
    assert {each.known_from for each in removed} == {"last sent"}


def test_removing_every_record_of_a_slice_sends_one_empty_complete_block_once_approved(route: NewRoute):
    shop, price_list = Shop(), replace(replacing(route, OVER_TWO), allows_empty=True)
    deliver(price_list, shop, *(an_order(each) for each in range(1001, 1005)))
    shop.written.clear()
    delivery_id = deliver(price_list, shop, slices=DAY)
    assert (price_list.read(delivery_id).state, shop.written) == ("held", [])
    approve(price_list)

    send(price_list, shop, price_list.started(delivery_id))

    assert [(block.kind, block.changes) for block in shop.written] == [("complete", ())]


def test_a_routes_empty_starting_block_says_its_slice_has_no_records_on_any_path(route: NewRoute):
    price_list = replacing(route, {"approval": "never"})
    price_list.seal(an_order(1001))
    price_list.run(lambda tx: starting.start_route(tx, price_list.route_id, "restarted"))
    restarted = price_list.read(price_list.deliveries()[-1])

    clears = price_list.run(lambda tx: outgoing.clears_slice(tx, restarted, sending.BlockOfChanges(0, [], 0)))

    assert (restarted.kind, clears) == ("starting", True)


def test_an_approved_replacement_cut_short_after_its_first_block_is_not_held_for_what_it_removed(route: NewRoute):
    shop = Shop(has={"1001#0": {"amount": "1.00"}, "1002#0": {"amount": "1.00"}})
    price_list = replacing(route, {**PRICE_MOVES, **NO_LIMITS, "batch-size": "1"})
    delivery_id = deliver(price_list, shop, *prices(o1001="2.00", o1002="2.00"))
    assert price_list.read(delivery_id).state == "held"
    approve(price_list)
    first = price_list.started(delivery_id)
    sender = judged(price_list, shop, first)
    sender.send(price_list.run(lambda tx: sending.blocks_to_send(tx, first))[0])
    price_list.run(lambda tx: recording.fail(tx, first, "passing", "cut short"))
    shop.has = {"1001#0": {"amount": "2.00"}, "1002#0": None}  # replacing the slice removed what block 2 sends

    assert judged(price_list, shop, price_list.started(delivery_id)) != "held"


def test_a_slice_whose_last_records_are_no_longer_known_waits_saying_so(route: NewRoute, database_url: str):
    shop, price_list = Shop(), replacing(route, OVER_TWO)
    first = deliver(price_list, shop, an_order(1001))
    with psycopg.connect(database_url) as connection:
        connection.execute("DELETE FROM fcon.delivery_answer WHERE delivery_id = %s", [first])

    delivery_id = deliver(price_list, shop, an_order(1002), slices=DAY)

    assert price_list.read(delivery_id).state == "held"


def test_a_watched_mass_delete_of_a_replaced_slice_is_counted(route: NewRoute):
    shop, price_list = Shop(), replacing(route, {**OVER_TWO, "approval": "watch"})
    deliver(price_list, shop, *(an_order(each) for each in range(1001, 1005)))

    delivery_id = deliver(price_list, shop, an_order(1001), slices=DAY)

    assert (price_list.read(delivery_id).state, matched(price_list, delivery_id)) == ("applied", {"mass delete": 3})


# Secrets.

SECRET = "warehouse-token-1"


def with_the_secret(change: Change) -> list[Change]:
    """A transform that puts the connection's secret in order 1001."""
    return [replace(change, record={**(change.record or {}), "note": SECRET})] if change.key == "1001" else [change]


@dataclass(frozen=True)
class SetAside:
    key: str
    reason: str


def set_aside(route: Ledger) -> list[SetAside]:
    query = "SELECT key, reason FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s"
    return route.run(lambda tx: tx.fetch_all(SetAside, query, {"id": route.route_id}))


@pytest.mark.parametrize("approval", ["every-record", "every-delivery"])
def test_a_change_holding_a_secret_is_set_aside_never_kept(route: NewRoute, approval: str):
    shop, prices_out = Shop(Redactor([SECRET]), with_the_secret), route({"approval": approval})

    deliver(prices_out, shop, an_order(1001), an_order(1002))

    assert [each.key for each in kept_changes(prices_out)] == ["1002"]
    assert set_aside(prices_out) == [SetAside("1001", gate.HOLDS_A_SECRET)]
    assert shop.got == []


def test_a_replaced_slice_holding_a_secret_fails_rather_than_lose_the_record(route: NewRoute):
    shop, price_list = Shop(Redactor([SECRET]), with_the_secret), replacing(route, {"approval": "every-delivery"})

    with pytest.raises(CannotKeepError, match="holds a secret"):
        deliver(price_list, shop, an_order(1001))

    assert kept_changes(price_list) == []


def test_a_secret_the_destination_has_is_masked_before_it_is_kept(route: NewRoute):
    shop = Shop(Redactor([SECRET]), has={"1001#0": {"amount": SECRET}})
    prices_out = route(PRICE_MOVES)

    deliver(prices_out, shop, an_order(1001))

    [change] = kept_changes(prices_out)
    assert (change.current, SECRET in (change.why or "")) == ({"amount": MASK}, False)


# What is said of it.


def test_one_line_says_how_many_waited_by_rule_and_never_which(route: NewRoute, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.INFO, "fcon.approvals")
    shop, prices_out = Shop(), route({"approval-rule.low": "amount below 6.00"})

    delivery_id = deliver(prices_out, shop, *prices(o1001="5.00", o1002="9.00"))

    [line] = [record.getMessage() for record in caplog.records if record.name == "fcon.approvals"]
    assert line == (
        f"tenant {prices_out.tenant.tenant_id}: delivery {delivery_id}, block 0: 1 change(s) go, 1 wait (low 1)"
    )


def test_a_whole_delivery_held_says_why(route: NewRoute, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.INFO, "fcon.approvals")
    shop, prices_out = Shop(), route({"approval": "every-delivery"})

    delivery_id = deliver(prices_out, shop, an_order(1001))

    [line] = [record.getMessage() for record in caplog.records if record.name == "fcon.approvals"]
    assert line == (
        f"tenant {prices_out.tenant.tenant_id}: delivery {delivery_id} waits whole, 1 change(s): "
        "every delivery needs approval"
    )


@pytest.mark.parametrize("approval", ["exceptions", "every-delivery"])
def test_no_value_of_what_waits_is_logged_or_audited(
    route: NewRoute, approval: str, caplog: pytest.LogCaptureFixture, database_url: str
):
    caplog.set_level(logging.DEBUG)
    shop = Shop(has={"1001#0": {"amount": "4321.09"}})
    prices_out = route({**PRICE_MOVES, "approval": approval})

    deliver(prices_out, shop, *prices(o1001="9876.54"))

    with psycopg.connect(database_url) as connection:
        audited = connection.execute(
            "SELECT string_agg(a::text, ' ') FROM fcon.audit a WHERE a.tenant_id = %s", [prices_out.tenant.tenant_id]
        ).fetchone()
    said = caplog.text + str(audited)
    assert [each.why is not None for each in kept_changes(prices_out)] == [True]
    assert ("4321.09" in said, "9876.54" in said) == (False, False)


# Children of a parent that is not there yet.


def test_a_delivery_judged_whole_counts_a_child_without_its_parent_once(store: Store, tenant: Context):
    settings = {"approval-rule.low": "amount below 1.00, hold delivery"}
    dataset_id, routes = a_catalog(store, tenant, {"heads": {}, "lines": {"settings": settings}})
    lines = Ledger(store, tenant, dataset_id, routes["lines"])
    lines.run(lambda tx: _with_parent(tx, lines, routes["heads"]))
    shop = Shop()

    delivery_id = deliver(lines, shop, an_order(1001))

    query = "SELECT waiting_for_parent AS count FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
    assert (shop.written, lines.run(lambda tx: tx.fetch_one(Count, query, {"id": delivery_id}))) == ([], Count(1))


@dataclass(frozen=True)
class Count:
    count: int


def _with_parent(tx: Transaction, lines: Ledger, heads: UUID) -> None:
    """Makes the route `lines` a child of `heads`, each record naming its own order as its parent."""
    query = """UPDATE fcon.catalog_definition d SET definition = d.definition || jsonb_build_object('parent',
            jsonb_build_object('route', o.name, 'link_field', %(link_field)s::text))
        FROM fcon.catalog_entry o
        WHERE d.tenant_id = %(tenant_id)s AND d.entry_id = %(lines)s AND o.tenant_id = %(tenant_id)s AND o.id = %(heads)s"""
    tx.execute(query, {"lines": lines.route_id, "heads": heads, "link_field": "order_id"})
