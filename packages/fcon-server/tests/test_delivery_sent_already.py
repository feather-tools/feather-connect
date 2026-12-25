"""A record resent or released goes once: not when another delivery applied it at the same commit (issue 179, Q-04).

What an operator or an approver lets go may have arrived meanwhile, in the state a start sent.
Then nothing is sent and its set-aside record is closed. Anything else still goes: a replay, a
record undone at the destination since, the pieces of a record of which only some were taken.
"""

from dataclasses import dataclass, replace
from uuid import UUID

import pytest
from gate_kit import approve
from server_kit import Ledger, a_catalog, an_order, kept_of

from fcon_server.delivery import operating, recording, resending, sending
from fcon_server.delivery.holding import ToHold
from fcon_server.delivery.order import Started
from fcon_server.delivery.starting import StartReason, start_route
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database


@pytest.fixture
def route(store: Store, tenant: Context) -> Ledger:
    """A route whose destination can reverse."""
    dataset_id, routes = a_catalog(store, tenant, {"warehouse": {"destination": {"can_reverse": True}}})
    return Ledger(store, tenant, dataset_id, routes["warehouse"])


@dataclass(frozen=True)
class Row:
    id: UUID
    state: str


def set_aside_rows(route: Ledger) -> list[Row]:
    return route.run(
        lambda tx: tx.fetch_all(
            Row,
            "SELECT id, state FROM fcon.set_aside_record"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY created_at, id",
            {"route_id": route.route_id},
        )
    )


def refused(route: Ledger) -> UUID:
    """Order 1001 refused by the destination; gives its set-aside record."""
    attempt = route.started(route.seal(an_order(1001)))
    answer(route, attempt, "refused")
    [row] = set_aside_rows(route)
    return row.id


def answer(route: Ledger, attempt: Started, outcome: recording.Outcome) -> list[str]:
    """Sends what the delivery sends, each change answered so, and finishes it; gives the keys sent."""

    def send(tx: Transaction) -> list[str]:
        changes = sending.block_changes(tx, attempt, 0).changes
        recording.block_done(tx, attempt, 0, [recording.Answer.to(each, outcome) for each in changes])
        recording.finish(tx, attempt)
        return [each.key for each in changes]

    return route.run(send)


def resent(route: Ledger, set_aside_id: UUID) -> list[str]:
    """Sends the set-aside record again; gives the keys that went."""
    made = route.run(lambda tx: resending.resend(tx, set_aside_id))
    return answer(route, route.started(made), "applied")


def a_start(route: Ledger, reason: StartReason = "restarted") -> UUID:
    """Starts the route from the current state; gives the starting delivery."""
    route.run(lambda tx: start_route(tx, route.route_id, reason))
    return route.deliveries()[-1]


def test_a_refused_record_a_restart_has_sent_is_not_sent_again(route: Ledger):
    row = refused(route)
    route.apply(a_start(route))

    assert resent(route, row) == []
    assert set_aside_rows(route) == [Row(row, "resolved")]


def test_a_refused_record_whose_resend_a_switch_ended_is_not_sent_again_once_the_route_is_back(route: Ledger):
    row = refused(route)
    made = route.run(lambda tx: resending.resend(tx, row))
    route.move(made, "skipped")
    route.apply(a_start(route, "added"))

    assert resent(route, row) == []
    assert set_aside_rows(route) == [Row(row, "resolved")]


def test_a_record_resent_before_the_start_reaches_it_goes_once(route: Ledger):
    row = refused(route)
    starting = a_start(route)
    made = route.run(lambda tx: resending.resend(tx, row))
    route.apply(starting)

    assert answer(route, route.started(made), "applied") == []
    assert set_aside_rows(route) == [Row(row, "resolved")]


def test_a_change_approved_after_a_start_has_sent_it_is_not_sent_again(route: Ledger):
    attempt = route.started(route.seal(an_order(1001)))
    [change] = route.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes
    route.take_out(attempt, ToHold(kept_of(change)))
    route.finish_without(attempt, "1001")
    route.apply(a_start(route, "added"))

    made = approve(route)
    assert made is not None

    assert answer(route, route.started(made), "applied") == []


def test_a_replay_sends_the_same_records_again(route: Ledger):
    first = route.seal(an_order(1001))
    route.apply(first)

    made = route.run(lambda tx: operating.replay(tx, first, "the destination lost it"))

    assert answer(route, route.started(made), "applied") == ["1001"]


def test_a_record_a_reverse_has_undone_is_sent(route: Ledger):
    row = refused(route)
    starting = a_start(route)
    route.apply(starting)
    route.run(lambda tx: operating.reverse(tx, starting, "posted twice"))
    undoing = route.started(starting)
    route.run(lambda tx: operating.end_reverse(tx, undoing))

    assert resent(route, row) == ["1001"]


def test_a_record_a_reverse_given_up_may_have_undone_is_sent(route: Ledger):
    row = refused(route)
    starting = a_start(route)
    route.apply(starting)
    route.run(lambda tx: operating.reverse(tx, starting, "posted twice"))
    route.run(lambda tx: operating.give_up_reverse(tx, starting, "the destination is gone"))

    assert resent(route, row) == ["1001"]


def test_a_record_of_which_one_piece_was_refused_is_sent_again_whole(route: Ledger):
    """The other piece was taken by the delivery that set the record aside, and says nothing of this one."""
    attempt = route.started(route.seal(an_order(1001)))

    def in_two_pieces(tx: Transaction) -> None:
        [change] = sending.block_changes(tx, attempt, 0).changes
        pieces = [replace(change, change_id=f"1001#{number}") for number in range(2)]
        outcomes: list[recording.Outcome] = ["applied", "refused"]
        answers = [recording.Answer.to(*each) for each in zip(pieces, outcomes, strict=True)]
        recording.block_done(tx, attempt, 0, answers)
        recording.finish(tx, attempt)

    route.run(in_two_pieces)
    [row] = set_aside_rows(route)

    assert resent(route, row.id) == ["1001"]
