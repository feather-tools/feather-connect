"""Parent before child: a child's record waits for its parent's to reach the parent route (decision 8, twelve rounds).

The routes here share one dataset of orders: `lines` is the child of `warehouse`, linked by the
order's id, so each order is its own parent.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import pytest
from gate_kit import approver, waiting_holds
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb
from server_kit import Ledger, a_catalog, an_order, kept_of

from fcon_server.data.snapshot import SnapshotError
from fcon_server.delivery import deciding, listing, operating, parents, recording, sending
from fcon_server.delivery.holding import ToHold
from fcon_server.delivery.order import Started
from fcon_server.delivery.sending import Change
from fcon_server.delivery.starting import start_route
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.tables import CROSS_REFERENCE
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database


@dataclass(frozen=True)
class Family:
    parent: Ledger
    child: Ledger


def a_family(store: Store, tenant: Context, child_items: dict[str, object]) -> Family:
    """A route `warehouse` and its child route `lines`, of one dataset of orders; the child's own items given."""
    dataset_id, routes = a_catalog(store, tenant, {"warehouse": {}, "lines": child_items})
    parent = Ledger(store, tenant, dataset_id, routes["warehouse"])
    child = Ledger(store, tenant, dataset_id, routes["lines"])
    parent_name = parent.run(lambda tx: listing.route_name(tx, parent.route_id))
    link = {"parent": {"dataset": "orders", "route": parent_name, "link_field": "order_id"}}
    child.run(
        lambda tx: tx.execute(
            "UPDATE fcon.catalog_definition SET definition = definition || %(link)s"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s",
            {"link": Jsonb(link), "id": child.route_id},
        )
    )
    return Family(parent, child)


@pytest.fixture
def family(store: Store, tenant: Context) -> Family:
    """A route `warehouse` and its child route `lines`, of one dataset of orders."""
    return a_family(store, tenant, {})


@pytest.fixture
def state_family(store: Store, tenant: Context) -> Family:
    """As `family`, its child replacing whole slices: every delivery of it sends a slice's state."""
    return a_family(store, tenant, {"write_mode": "replace_slice"})


def changes_of(route: Ledger, attempt: Started) -> list[Change]:
    return route.run(lambda tx: sending.block_changes(tx, attempt, 0).changes)


def split(route: Ledger, attempt: Started) -> list[str]:
    going = route.run(lambda tx: parents.split_children(tx, attempt, changes_of(route, attempt)))
    return [change.key for change in going]


@dataclass(frozen=True)
class WaitingRow:
    key: str
    parent_key: str | None
    state: str
    released_delivery_id: UUID | None


@dataclass(frozen=True)
class State:
    state: str


def waiting_rows(route: Ledger) -> list[WaitingRow]:
    return route.run(
        lambda tx: tx.fetch_all(
            WaitingRow,
            "SELECT key, parent_key, state, released_delivery_id FROM fcon.waiting_record"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY key",
            {"route_id": route.route_id},
        )
    )


@dataclass(frozen=True)
class Made:
    id: UUID
    kind: str
    content: str
    state: str
    waiting_for_parent: int


def made(route: Ledger) -> list[Made]:
    return route.run(
        lambda tx: tx.fetch_all(
            Made,
            "SELECT id, kind, content, state, waiting_for_parent FROM fcon.delivery"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY commit_number, id",
            {"route_id": route.route_id},
        )
    )


def child_waiting(family: Family) -> Started:
    """Seals order 1001, which both routes get, and starts the child's delivery, whose record waits."""
    family.parent.read_in(an_order(1001))
    attempt = family.child.started(family.child.deliveries()[0])
    assert split(family.child, attempt) == []
    return attempt


def test_a_child_whose_parent_has_not_arrived_waits_for_it(family: Family):
    child_waiting(family)

    assert waiting_rows(family.child) == [WaitingRow("1001", "1001", "waiting", None)]
    assert made(family.child)[0].waiting_for_parent == 1


def test_a_child_whose_parent_arrived_goes(family: Family):
    family.parent.read_in(an_order(1001))
    family.parent.apply(family.parent.deliveries()[0])
    attempt = family.child.started(family.child.deliveries()[0])

    assert split(family.child, attempt) == ["1001"]
    assert waiting_rows(family.child) == []


def test_a_waiting_child_whose_route_left_the_code_never_stops_its_parent(family: Family):
    """Nothing can send the child now; its parent's block must still be recorded, or it is sent again and again."""
    child_waiting(family)
    family.child.run(lambda tx: in_the_code(tx, family.child.route_id, is_in_code=False))

    family.parent.run(lambda tx: parents.release_children(tx, family.parent.route_id, ["1001"]))

    assert waiting_rows(family.child) == [WaitingRow("1001", "1001", "waiting", None)]


def test_a_child_route_that_comes_back_replaces_what_waited_before_it_left(family: Family):
    """Its starting delivery sends every record there is, so one still waiting from before would go twice."""
    child_waiting(family)

    family.child.run(lambda tx: start_route(tx, family.child.route_id, "added"))

    assert waiting_rows(family.child) == [WaitingRow("1001", "1001", "replaced", None)]


def test_a_child_route_that_comes_back_to_its_open_starting_delivery_keeps_what_waits_from_it(family: Family):
    """That delivery took the record out and never sends it, so only its parent's coming can."""
    family.parent.read_in(an_order(1001))
    family.child.run(lambda tx: start_route(tx, family.child.route_id, "added"))
    [starting] = [each.id for each in made(family.child) if each.kind == "starting"]
    family.child.move(family.child.deliveries()[0], "skipped")
    attempt = family.child.started(starting)
    assert split(family.child, attempt) == []

    family.child.run(lambda tx: start_route(tx, family.child.route_id, "added"))

    assert [each.id for each in made(family.child) if each.kind == "starting"] == [starting]
    assert waiting_rows(family.child) == [WaitingRow("1001", "1001", "waiting", None)]


def in_the_code(tx: Transaction, route_id: UUID, *, is_in_code: bool) -> None:
    """Takes the route out of the code, or back in, as a switch does."""
    tx.execute(
        "UPDATE fcon.catalog_entry SET is_in_code = %(is_in_code)s WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
        {"id": route_id, "is_in_code": is_in_code},
    )


def test_a_child_route_that_comes_back_releases_what_its_parent_came_for_meanwhile(family: Family):
    """The parent came while the child's route was away, and may never come again; its open starting delivery stands."""
    family.parent.read_in(an_order(1001))
    child = family.child
    child.run(lambda tx: start_route(tx, child.route_id, "added"))
    [starting] = [each.id for each in made(child) if each.kind == "starting"]
    child.move(child.deliveries()[0], "skipped")
    assert split(child, child.started(starting)) == []
    child.run(lambda tx: in_the_code(tx, child.route_id, is_in_code=False))
    family.parent.apply(family.parent.deliveries()[0])
    assert [row.state for row in waiting_rows(child)] == ["waiting"]

    child.run(lambda tx: in_the_code(tx, child.route_id, is_in_code=True))
    child.run(lambda tx: start_route(tx, child.route_id, "added"))

    [released] = [each.id for each in made(child) if each.kind == "released"]
    assert waiting_rows(child) == [WaitingRow("1001", "1001", "released", released)]


def test_a_switch_back_waits_for_a_parents_block_that_passes_over_its_child(family: Family):
    """Else neither would release the child: the block saw its route gone, and the switch sees no parent yet."""
    child_waiting(family)
    child = family.child
    child.run(lambda tx: in_the_code(tx, child.route_id, is_in_code=False))

    def switch_back(tx: Transaction) -> None:
        tx.execute("SET LOCAL lock_timeout = '200ms'")
        in_the_code(tx, child.route_id, is_in_code=True)

    def parents_block(tx: Transaction) -> None:
        keys = parents.children_to_release(tx, family.parent.route_id, ["1001"])
        assert parents.release_children(tx, family.parent.route_id, keys) == []
        with pytest.raises(StoreError) as refused:
            child.run(switch_back)
        assert isinstance(refused.value.__cause__, LockNotAvailable)

    family.parent.run(parents_block)


def set_aside_states(route: Ledger) -> list[str]:
    """The states of the route's set-aside records."""
    rows = route.run(
        lambda tx: tx.fetch_all(
            State,
            "SELECT state FROM fcon.set_aside_record"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY id",
            {"route_id": route.route_id},
        )
    )
    return [row.state for row in rows]


def test_a_record_given_back_is_replaced_once_a_start_has_sent_it(family: Family):
    """Left open, an operator would send it a second time (Q-04)."""
    first = child_waiting(family)
    child = family.child
    child.run(lambda tx: recording.block_done(tx, first, 0, []))
    child.run(lambda tx: recording.finish(tx, first))
    family.parent.apply(family.parent.deliveries()[0])
    child.move(next(each.id for each in made(child) if each.kind == "released"), "skipped")
    assert set_aside_states(child) == ["open"]

    child.run(lambda tx: start_route(tx, child.route_id, "added"))
    child.apply(next(each.id for each in made(child) if each.kind == "starting"))

    assert set_aside_states(child) == ["replaced"]


def test_a_deleted_parent_counts_as_not_arrived(family: Family):
    family.parent.read_in(an_order(1001))
    parent_delivery = family.parent.deliveries()[0]

    def tombstone(tx: Transaction) -> None:
        values = {"route_id": family.parent.route_id, "dataset_id": family.parent.dataset_id, "key": "1001"}
        tx.insert(
            CROSS_REFERENCE,
            {**values, "change_id": "1001", "delivery_id": parent_delivery, "applied_commit": 1, "is_deleted": True},
        )

    family.parent.run(tombstone)
    attempt = family.child.started(family.child.deliveries()[0])

    assert split(family.child, attempt) == []


def test_every_change_of_a_route_with_no_parent_goes(warehouse: Ledger):
    attempt = warehouse.started(warehouse.seal(an_order(1001)))

    assert split(warehouse, attempt) == ["1001"]


def test_a_parent_applied_releases_its_waiting_children_in_one_released_delivery(family: Family):
    child_waiting(family)

    family.parent.apply(family.parent.deliveries()[0])

    released = [row for row in made(family.child) if row.kind == "released"]
    assert [(row.content, row.state) for row in released] == [("records", "waiting")]
    assert waiting_rows(family.child) == [WaitingRow("1001", "1001", "released", released[0].id)]


def test_a_released_child_is_sent_from_its_version(family: Family):
    first = child_waiting(family)
    family.child.run(lambda tx: recording.block_done(tx, first, 0, []))
    family.child.run(lambda tx: recording.finish(tx, first))
    family.parent.apply(family.parent.deliveries()[0])
    released = next(row for row in made(family.child) if row.kind == "released")

    family.child.apply(released.id)

    assert family.child.read(released.id).state == "applied"


def test_a_record_sent_again_can_wait_for_its_parent_and_still_goes(family: Family):
    first = child_waiting(family)
    family.child.run(lambda tx: recording.block_done(tx, first, 0, []))
    family.child.run(lambda tx: recording.finish(tx, first))
    family.child.run(lambda tx: parents.release_children(tx, family.parent.route_id, ["1001"]))
    again = family.child.started(family.child.deliveries()[-1])

    assert split(family.child, again) == []
    family.child.run(lambda tx: recording.block_done(tx, again, 0, []))
    family.child.run(lambda tx: recording.finish(tx, again))
    family.parent.apply(family.parent.deliveries()[0])
    last = family.child.started(family.child.deliveries()[-1])

    assert split(family.child, last) == ["1001"]


def test_a_replayed_child_that_waited_for_its_parent_is_sent_again(family: Family):
    """Its first sending, before the replay, is what the replay was asked to repeat."""
    parent, child = family.parent, family.child
    parent.read_in(an_order(1001))
    parent.apply(parent.deliveries()[0])
    [first] = child.deliveries()
    child.apply(first)

    def parent_is_there(tx: Transaction, *, is_there: bool) -> None:
        tx.execute(
            "UPDATE fcon.cross_reference SET is_deleted = NOT %(is_there)s"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s",
            {"route_id": parent.route_id, "is_there": is_there},
        )

    parent.run(lambda tx: parent_is_there(tx, is_there=False))
    replay = child.started(child.run(lambda tx: operating.replay(tx, first, "the destination lost it")))
    assert split(child, replay) == []
    child.run(lambda tx: recording.block_done(tx, replay, 0, []))
    child.run(lambda tx: recording.finish(tx, replay))
    parent.run(lambda tx: parent_is_there(tx, is_there=True))
    [released] = child.run(lambda tx: parents.release_ready_children(tx, child.route_id))

    assert split(child, child.started(released)) == ["1001"]


def test_release_ready_children_releases_those_whose_parent_is_there(family: Family):
    child_waiting(family)
    parent_delivery = family.parent.deliveries()[0]

    def parent_arrived(tx: Transaction) -> None:
        values = {"route_id": family.parent.route_id, "dataset_id": family.parent.dataset_id, "key": "1001"}
        tx.insert(CROSS_REFERENCE, {**values, "change_id": "1001", "delivery_id": parent_delivery, "applied_commit": 1})

    family.parent.run(parent_arrived)

    released = family.child.run(lambda tx: parents.release_ready_children(tx, family.child.route_id))

    assert len(released) == 1
    assert [row.state for row in waiting_rows(family.child)] == ["released"]


def test_release_ready_children_of_a_route_with_no_parent_releases_nothing(warehouse: Ledger):
    assert warehouse.run(lambda tx: parents.release_ready_children(tx, warehouse.route_id)) == []


def test_release_ready_children_with_no_parent_there_releases_nothing(family: Family):
    child_waiting(family)

    assert family.child.run(lambda tx: parents.release_ready_children(tx, family.child.route_id)) == []


@dataclass(frozen=True)
class SetAsideRow:
    key: str
    reason_kind: str
    reason: str


def test_a_child_waiting_past_the_routes_limit_is_set_aside_as_parent_missing(family: Family):
    child_waiting(family)
    family.child.run(
        lambda tx: tx.execute(
            "UPDATE fcon.waiting_record SET created_at = created_at - interval '2 days'"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s",
            {"route_id": family.child.route_id},
        )
    )

    assert family.child.run(lambda tx: parents.expire_waiting_children(tx, family.child.route_id)) == 1

    assert [row.state for row in waiting_rows(family.child)] == ["set_aside"]
    rows = family.child.run(
        lambda tx: tx.fetch_all(
            SetAsideRow,
            "SELECT key, reason_kind, reason FROM fcon.set_aside_record"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s",
            {"route_id": family.child.route_id},
        )
    )
    assert rows == [SetAsideRow("1001", "parent_missing", "parent 1001 missing")]


def long_ago(family: Family) -> None:
    """The child's records waiting as if they had for two days, past the route's limit."""
    query = """UPDATE fcon.waiting_record SET created_at = created_at - interval '2 days'
        WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s"""
    family.child.run(lambda tx: tx.execute(query, {"route_id": family.child.route_id}))


def expired(family: Family) -> int:
    return family.child.run(lambda tx: parents.expire_waiting_children(tx, family.child.route_id))


def test_a_child_waits_past_the_limit_while_its_parent_waits_for_approval(family: Family):
    child_waiting(family)
    parent_delivery = family.parent.deliveries()[0]
    attempt = family.parent.started(parent_delivery)
    [change] = changes_of(family.parent, attempt)
    family.parent.take_out(attempt, ToHold(kept_of(change)))
    family.parent.finish_without(attempt, "1001")
    long_ago(family)

    assert expired(family) == 0
    decide(family.parent, approve=True)
    assert expired(family) == 0  # approved, and not sent yet
    skip_waiting(family.parent)
    assert expired(family) == 1


def test_a_child_waits_past_the_limit_while_its_parent_waits_with_its_whole_delivery(family: Family):
    child_waiting(family)
    [parent_delivery] = family.parent.deliveries()
    family.parent.hold_whole(parent_delivery)
    long_ago(family)

    assert expired(family) == 0
    decide(family.parent, approve=True)
    assert expired(family) == 0  # approved, and not sent yet
    skip_waiting(family.parent)
    assert expired(family) == 1


def test_a_child_of_a_rejected_parent_is_set_aside_past_the_limit(family: Family):
    child_waiting(family)
    family.parent.hold_whole(family.parent.deliveries()[0])
    long_ago(family)

    decide(family.parent, approve=False)

    assert expired(family) == 1


def test_a_child_waiting_past_the_limit_does_not_wait_for_another_parent_that_does(family: Family):
    family.parent.read_in(an_order(1001), an_order(1002))
    attempt = family.child.started(family.child.deliveries()[0])
    assert split(family.child, attempt) == []
    parent_attempt = family.parent.started(family.parent.deliveries()[0])
    [first, _] = changes_of(family.parent, parent_attempt)
    family.parent.take_out(parent_attempt, ToHold(kept_of(first)))
    long_ago(family)

    assert expired(family) == 1


def decide(route: Ledger, *, approve: bool) -> None:
    [hold_id] = waiting_holds(route)
    deciding.decide(route.store, approver(route), hold_id, approve=approve, reason="fine")


def skip_waiting(route: Ledger) -> None:
    """An operator skips every delivery of the route that waits to be sent."""
    for delivery_id in route.deliveries():
        if route.read(delivery_id).state == "waiting":
            route.run(lambda tx, each=delivery_id: operating.skip(tx, each, "not now"))


def test_a_child_within_the_routes_limit_keeps_waiting(family: Family):
    child_waiting(family)

    assert family.child.run(lambda tx: parents.expire_waiting_children(tx, family.child.route_id)) == 0


def test_a_parent_applied_while_its_child_splits_is_seen_by_the_child(family: Family):
    family.parent.read_in(an_order(1001))
    parent_attempt = family.parent.started(family.parent.deliveries()[0])
    child_attempt = family.child.started(family.child.deliveries()[0])
    child_changes = changes_of(family.child, child_attempt)
    parent_changes = changes_of(family.parent, parent_attempt)
    going: list[list[Change]] = []

    def child_splits(tx: Transaction) -> None:
        going.append(parents.split_children(tx, child_attempt, child_changes))

    with family.parent.store.transaction(family.parent.tenant) as tx:
        answers = [recording.Answer.to(change, "applied", dest_id="W-1") for change in parent_changes]
        recording.block_done(tx, parent_attempt, 0, answers)
        racing = threading.Thread(target=family.child.run, args=(child_splits,))
        racing.start()
        time.sleep(0.5)
        assert going == []
    racing.join()

    assert [[change.key for change in each] for each in going] == [["1001"]]
    assert waiting_rows(family.child) == []


def test_another_tenants_cross_references_are_not_read(warehouse: Ledger, new_tenant: Callable[[], Context]):
    warehouse.apply(warehouse.seal(an_order(1001)))
    name = warehouse.run(lambda tx: listing.route_name(tx, warehouse.route_id))

    with pytest.raises(LookupError), warehouse.store.transaction(new_tenant()) as tx:
        listing.cross_references(tx, name, "1001")


def released_from_state(family: Family) -> UUID:
    """A child of a state delivery, waited and released by its parent; gives the released delivery."""
    first = child_waiting(family)
    family.child.run(lambda tx: recording.block_done(tx, first, 0, []))
    family.child.run(lambda tx: recording.finish(tx, first))
    family.parent.apply(family.parent.deliveries()[0])
    return next(row.id for row in made(family.child) if row.kind == "released")


def test_a_released_child_of_a_slices_state_is_sent_from_that_state(state_family: Family):
    released = released_from_state(state_family)

    attempt = state_family.child.started(released)

    assert [change.key for change in changes_of(state_family.child, attempt)] == ["1001"]


def test_a_released_child_no_longer_in_its_state_cannot_be_sent(state_family: Family, monkeypatch: pytest.MonkeyPatch):
    released = released_from_state(state_family)
    attempt = state_family.child.started(released)

    def emptied(*_: object) -> list[tuple[str, dict[str, object]]]:
        return []

    monkeypatch.setattr("fcon_server.delivery.sending.state_of", emptied)

    with pytest.raises(sending.RecordsGoneError, match="no longer in its slice"):
        changes_of(state_family.child, attempt)


def test_a_released_child_whose_state_cannot_be_read_cannot_be_sent(
    state_family: Family, monkeypatch: pytest.MonkeyPatch
):
    released = released_from_state(state_family)
    attempt = state_family.child.started(released)

    def unreadable(*_: object) -> None:
        raise SnapshotError("version 1 expired")

    monkeypatch.setattr("fcon_server.delivery.sending.state_of", unreadable)

    with pytest.raises(sending.RecordsGoneError, match="cannot be read"):
        changes_of(state_family.child, attempt)


def test_a_child_taken_out_once_is_not_taken_out_again(family: Family):
    attempt = child_waiting(family)

    assert split(family.child, attempt) == []

    assert waiting_rows(family.child) == [WaitingRow("1001", "1001", "waiting", None)]


def test_two_released_children_of_one_state_are_read_from_it_once(state_family: Family):
    state_family.parent.read_in(an_order(1001), an_order(1002))
    first = state_family.child.started(state_family.child.deliveries()[0])
    assert split(state_family.child, first) == []
    state_family.child.run(lambda tx: recording.block_done(tx, first, 0, []))
    state_family.child.run(lambda tx: recording.finish(tx, first))
    state_family.parent.apply(state_family.parent.deliveries()[0])
    released = next(row.id for row in made(state_family.child) if row.kind == "released")

    attempt = state_family.child.started(released)

    assert [change.key for change in changes_of(state_family.child, attempt)] == ["1001", "1002"]


def test_two_waiting_copies_of_one_key_release_only_the_newer(family: Family):
    for amount in ("10.00", "20.00"):
        family.parent.read_in(an_order(1001, amount=amount))
        attempt = family.child.started(family.child.deliveries()[-1])
        assert split(family.child, attempt) == []
        family.child.run(lambda tx, attempt=attempt: recording.block_done(tx, attempt, 0, []))
        family.child.run(lambda tx, attempt=attempt: recording.finish(tx, attempt))

    family.parent.apply(family.parent.deliveries()[0])

    released = next(row.id for row in made(family.child) if row.kind == "released")
    resent = family.child.started(released)
    [change] = changes_of(family.child, resent)
    assert (change.key, change.fields["amount"]) == ("1001", "20.00")
    assert sorted(row.state for row in waiting_rows(family.child)) == ["released", "replaced"]
