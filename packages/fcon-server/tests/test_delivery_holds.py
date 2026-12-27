"""Holds: a delivery, or some of its records, waiting for an approver (design decisions 7 and 9, eleven rounds).

An approver decides a hold: a delivery hold approved waits again, rejected is skipped; a records
hold approved sends its records still waiting in one released delivery, rejected sets them aside.
A released delivery that ends unapplied gives its records back.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from uuid import UUID

import pytest
from data_kit import define_also
from server_kit import Ledger, an_order, kept_of

from fcon_sdk.core.gate_judging import EVERY_DELIVERY
from fcon_server.catalog import operator_settings
from fcon_server.delivery import deciding, holds, listing, operating, recording, resending, sending, set_aside, starting
from fcon_server.delivery.deciding import Decided, HoldDecidedError, NoSuchHoldError
from fcon_server.delivery.hold_changes import Totals
from fcon_server.delivery.holding import ToHold
from fcon_server.store.context import Context
from fcon_server.store.tables import HOLD, SET_ASIDE_RECORD
from fcon_server.store.transaction import Transaction
from fcon_server.users.rights import Caller, GrantMissingError, NotAllowedError, Role

pytestmark = pytest.mark.database


def approver(route: Ledger) -> Caller:
    return Caller(replace(route.tenant, reason="looked at it"), Role.OPERATOR, may_decide_holds=True)


@dataclass(frozen=True)
class HoldRow:
    id: UUID
    kind: str
    delivery_id: UUID | None
    state: str
    decided_by: str | None
    reason: str | None


def hold_rows(route: Ledger) -> list[HoldRow]:
    return route.run(
        lambda tx: tx.fetch_all(
            HoldRow,
            "SELECT id, kind, delivery_id, state, decided_by, reason FROM fcon.hold"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY created_at, id",
            {"route_id": route.route_id},
        )
    )


@dataclass(frozen=True)
class Shown:
    id: UUID
    kind: str
    content: str
    state: str
    commit_number: int
    reason: str | None
    tries_from_attempt: int


def shown(route: Ledger) -> list[Shown]:
    return route.run(
        lambda tx: tx.fetch_all(
            Shown,
            "SELECT id, kind, content, state, commit_number, reason, tries_from_attempt FROM fcon.delivery"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY commit_number, id",
            {"route_id": route.route_id},
        )
    )


def one(route: Ledger, delivery_id: UUID) -> Shown:
    return next(row for row in shown(route) if row.id == delivery_id)


def held_whole(route: Ledger, amount: str = "10.00") -> UUID:
    """Seals order 1001 with this amount and holds its delivery whole at its first try; gives the delivery."""
    delivery_id = route.seal(an_order(1001, amount=amount))
    route.hold_whole(delivery_id)
    return delivery_id


def failed(route: Ledger, delivery_id: UUID) -> UUID:
    attempt = route.started(delivery_id)
    route.run(lambda tx: recording.fail(tx, attempt, "lasting", "down"))
    return delivery_id


def name_of(route: Ledger) -> str:
    return route.run(lambda tx: listing.route_name(tx, route.route_id))


def switch_approval(route: Ledger, value: str) -> None:
    operator = Caller(route.tenant, Role.OPERATOR)
    operator_settings.set_setting(route.store, operator, name_of(route), "approval", value, protected=False)


# Deciding a delivery hold.


def test_an_approved_delivery_hold_lets_the_delivery_wait_again(warehouse: Ledger):
    delivery_id = held_whole(warehouse)
    hold = hold_rows(warehouse)[0]

    decided = deciding.decide(warehouse.store, approver(warehouse), hold.id, approve=True, reason="fine")

    assert decided == Decided(hold.id, "approved", None, totals=Totals(1, 0, 1, 0))
    assert one(warehouse, delivery_id).state == "waiting"
    assert hold_rows(warehouse)[0].state == "approved"
    assert hold_rows(warehouse)[0].reason == "fine"
    assert hold_rows(warehouse)[0].decided_by == warehouse.tenant.actor


def test_a_rejected_delivery_hold_skips_the_delivery_with_no_catch_up(warehouse: Ledger):
    delivery_id = held_whole(warehouse)
    hold = hold_rows(warehouse)[0]

    decided = deciding.decide(warehouse.store, approver(warehouse), hold.id, approve=False, reason="not now")

    assert decided.made is None
    assert [(row.state, row.reason) for row in shown(warehouse)] == [("skipped", "not now")]
    assert one(warehouse, delivery_id).state == "skipped"


def test_approving_a_held_delivery_that_had_failed_gives_it_full_tries(warehouse: Ledger):
    delivery_id = failed(warehouse, warehouse.seal(an_order(1001)))
    warehouse.run(lambda tx: operating.retry(tx, delivery_id))
    warehouse.hold_whole(delivery_id)
    hold = hold_rows(warehouse)[0]

    deciding.decide(warehouse.store, approver(warehouse), hold.id, approve=True, reason="fine")

    assert (one(warehouse, delivery_id).state, one(warehouse, delivery_id).tries_from_attempt) == ("waiting", 3)
    shown_attempts = warehouse.run(lambda tx: listing.deliveries(tx, name_of(warehouse))).deliveries[0].attempts
    assert [(attempt.number, attempt.state) for attempt in shown_attempts] == [(1, "failed"), (2, "held")]


def test_rejecting_a_held_delivery_that_superseded_another_makes_a_catch_up(warehouse: Ledger):
    old = failed(warehouse, warehouse.seal(an_order(1001)))
    newer = warehouse.seal(an_order(1001, amount="20.00"), slices=[{"day": "2026-10-18"}])
    warehouse.run(lambda tx: operating.supersede(tx, old, newer))
    warehouse.hold_whole(newer)
    hold = hold_rows(warehouse)[0]

    decided = deciding.decide(warehouse.store, approver(warehouse), hold.id, approve=False, reason="no")

    assert decided.made is not None
    assert (one(warehouse, decided.made).kind, one(warehouse, decided.made).state) == ("catch_up", "waiting")


def test_rejecting_a_held_catch_up_makes_no_further_catch_up(warehouse: Ledger):
    tried = failed(warehouse, warehouse.seal(an_order(1001)))
    catch_up = warehouse.run(lambda tx: operating.skip(tx, tried, "not this one"))
    assert catch_up is not None
    warehouse.hold_whole(catch_up)
    hold = next(row for row in hold_rows(warehouse) if row.delivery_id == catch_up)

    decided = deciding.decide(warehouse.store, approver(warehouse), hold.id, approve=False, reason="no")

    assert decided.made is None
    assert [row.kind for row in shown(warehouse)] == ["live", "catch_up"]


def test_a_decided_hold_is_not_decided_again(warehouse: Ledger):
    held_whole(warehouse)
    hold = hold_rows(warehouse)[0]
    deciding.decide(warehouse.store, approver(warehouse), hold.id, approve=True, reason="fine")

    with pytest.raises(HoldDecidedError, match="approved"):
        deciding.decide(warehouse.store, approver(warehouse), hold.id, approve=False, reason="no")


def test_another_tenants_hold_is_not_found(warehouse: Ledger, new_tenant: Callable[[], Context]):
    held_whole(warehouse)
    hold = hold_rows(warehouse)[0]
    other = Caller(new_tenant(), Role.OPERATOR, may_decide_holds=True)

    with pytest.raises(NoSuchHoldError):
        deciding.decide(warehouse.store, other, hold.id, approve=True, reason="fine")

    assert hold_rows(warehouse)[0].state == "waiting"
    assert holds.list_holds(warehouse.store, other) == []


@dataclass(frozen=True)
class Refused:
    created_by: str
    reason: str


def test_an_operator_without_the_approver_grant_is_refused_and_audited(warehouse: Ledger):
    held_whole(warehouse)
    hold = hold_rows(warehouse)[0]
    operator = Caller(warehouse.tenant, Role.OPERATOR)

    with pytest.raises(GrantMissingError, match="deciding holds needs the right to decide holds"):
        deciding.decide(warehouse.store, operator, hold.id, approve=True, reason="fine")
    with pytest.raises(NotAllowedError):
        holds.list_holds(warehouse.store, Caller(warehouse.tenant, Role.VIEWER, may_decide_holds=True))

    refusals = warehouse.run(
        lambda tx: tx.fetch_all(
            Refused,
            "SELECT created_by, reason FROM fcon.audit WHERE tenant_id = %(tenant_id)s AND action = 'refused'",
        )
    )
    assert any(row.reason == "deciding holds needs the right to decide holds" for row in refusals)


# Switching approval.


@pytest.mark.parametrize("approval", ["every-delivery", "always", "per-record", "by-group"])
def test_switching_approval_on_leaves_waiting_and_failed_deliveries_as_they_are(warehouse: Ledger, approval: str):
    waiting = warehouse.seal(an_order(1001))
    other_slice = failed(warehouse, warehouse.seal(an_order(1002, day="2026-10-19")))

    switch_approval(warehouse, approval)

    assert [one(warehouse, each).state for each in (waiting, other_slice)] == ["waiting", "failed"]
    assert hold_rows(warehouse) == []


def test_switching_approval_away_leaves_a_held_delivery_held_for_the_reason_it_was(warehouse: Ledger):
    delivery_id = held_whole(warehouse)

    switch_approval(warehouse, "never")

    assert one(warehouse, delivery_id).state == "held"
    shown_now = warehouse.run(lambda tx: listing.deliveries(tx, name_of(warehouse))).deliveries[0]
    assert shown_now.reason == EVERY_DELIVERY


# Holding records one by one.


@dataclass(frozen=True)
class WaitingRow:
    key: str
    state: str
    hold_id: UUID | None
    released_delivery_id: UUID | None


def waiting_rows(route: Ledger) -> list[WaitingRow]:
    return route.run(
        lambda tx: tx.fetch_all(
            WaitingRow,
            "SELECT key, state, hold_id, released_delivery_id FROM fcon.waiting_record"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY key",
            {"route_id": route.route_id},
        )
    )


@dataclass(frozen=True)
class Count:
    waiting_for_approval: int


def records_held(route: Ledger, *keys: str) -> tuple[UUID, UUID]:
    """Seals one order per key in one slice and delivers it holding them all, one by one; gives the delivery and hold."""
    delivery_id = route.seal(*(an_order(int(key)) for key in keys))
    attempt = route.started(delivery_id)
    for change in route.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes:
        route.take_out(attempt, ToHold(kept_of(change)))
    route.finish_without(attempt, *keys)
    [hold] = [row for row in hold_rows(route) if row.delivery_id == delivery_id]
    return delivery_id, hold.id


def test_records_held_for_approval_wait_under_one_hold_of_the_delivery(warehouse: Ledger):
    delivery_id, hold_id = records_held(warehouse, "1001", "1002")

    assert [(row.key, row.state, row.hold_id) for row in waiting_rows(warehouse)] == [
        ("1001", "waiting", hold_id),
        ("1002", "waiting", hold_id),
    ]
    count = warehouse.run(
        lambda tx: tx.fetch_one(
            Count,
            "SELECT waiting_for_approval FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": delivery_id},
        )
    )
    assert count == Count(2)


def test_an_approved_records_hold_sends_its_records_still_waiting_in_one_released_delivery(warehouse: Ledger):
    delivery_id, hold_id = records_held(warehouse, "1001", "1002")
    warehouse.apply(warehouse.seal(an_order(1002, amount="30.00")))

    decided = deciding.decide(warehouse.store, approver(warehouse), hold_id, approve=True, reason="fine")

    assert decided.made is not None
    released = one(warehouse, decided.made)
    assert (released.kind, released.content, released.state) == ("released", "kept", "waiting")
    assert released.commit_number == one(warehouse, delivery_id).commit_number
    assert [(row.key, row.state, row.released_delivery_id) for row in waiting_rows(warehouse)] == [
        ("1001", "released", decided.made),
        ("1002", "replaced", None),
    ]


def test_a_restart_withdraws_a_records_hold(warehouse: Ledger):
    _, hold_id = records_held(warehouse, "1001")
    warehouse.run(lambda tx: starting.start_route(tx, warehouse.route_id, "restarted"))

    with pytest.raises(HoldDecidedError, match="withdrawn"):
        deciding.decide(warehouse.store, approver(warehouse), hold_id, approve=True, reason="fine")


@dataclass(frozen=True)
class SetAsideRow:
    key: str
    reason_kind: str
    reason: str
    state: str


def set_aside_rows(route: Ledger) -> list[SetAsideRow]:
    return route.run(
        lambda tx: tx.fetch_all(
            SetAsideRow,
            "SELECT key, reason_kind, reason, state FROM fcon.set_aside_record"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY key, id",
            {"route_id": route.route_id},
        )
    )


def test_a_rejected_records_hold_sets_its_records_aside(warehouse: Ledger):
    _, hold_id = records_held(warehouse, "1001", "1002")

    decided = deciding.decide(warehouse.store, approver(warehouse), hold_id, approve=False, reason="wrong amounts")

    assert decided == Decided(hold_id, "rejected", None, totals=Totals(2, 0, 2, 0))
    assert [row.state for row in waiting_rows(warehouse)] == ["set_aside", "set_aside"]
    assert set_aside_rows(warehouse) == [
        SetAsideRow("1001", "rejected", "wrong amounts", "open"),
        SetAsideRow("1002", "rejected", "wrong amounts", "open"),
    ]


def test_a_records_hold_whose_records_are_all_gone_closes_with_no_delivery(warehouse: Ledger):
    _, hold_id = records_held(warehouse, "1001")
    warehouse.apply(warehouse.seal(an_order(1001, amount="30.00")))

    decided = deciding.decide(warehouse.store, approver(warehouse), hold_id, approve=True, reason="fine")

    assert decided == Decided(hold_id, "approved", None, totals=Totals(0, 0, 0, 0))


# A released delivery that ends unapplied gives its records back.


def released(route: Ledger) -> UUID:
    _, hold_id = records_held(route, "1001")
    made = deciding.decide(route.store, approver(route), hold_id, approve=True, reason="fine").made
    assert made is not None
    return made


def test_a_skipped_released_delivery_sets_its_waiting_records_aside(warehouse: Ledger):
    made = released(warehouse)

    warehouse.run(lambda tx: operating.skip(tx, made, "not wanted"))

    assert [row.state for row in waiting_rows(warehouse)] == ["set_aside"]
    assert set_aside_rows(warehouse) == [SetAsideRow("1001", "skipped", "released delivery skipped", "open")]


def test_a_restart_replaces_the_records_of_a_released_delivery_it_skips(warehouse: Ledger):
    made = released(warehouse)

    warehouse.run(lambda tx: starting.start_route(tx, warehouse.route_id, "restarted"))

    assert one(warehouse, made).state == "skipped"
    assert [row.state for row in waiting_rows(warehouse)] == ["replaced"]
    assert set_aside_rows(warehouse) == []


def test_a_skipped_released_delivery_opens_the_set_aside_records_it_was_retrying(warehouse: Ledger):
    made = released(warehouse)

    def retrying(tx: Transaction) -> None:
        values = {"dataset_id": warehouse.dataset_id, "route_id": warehouse.route_id, "block_number": 1}
        row = {**values, "row_index": 0, "key": "2001", "reason_kind": "refused", "reason": "no", "delivery_id": made}
        tx.insert(SET_ASIDE_RECORD, {**row, "state": "retrying", "released_delivery_id": made})
        tx.insert(SET_ASIDE_RECORD, {**row, "key": "2002", "state": "retrying", "released_delivery_id": made})
        tx.insert(SET_ASIDE_RECORD, {**row, "key": "2002", "state": "open"})

    warehouse.run(retrying)

    warehouse.run(lambda tx: operating.skip(tx, made, "not wanted"))

    rows = set_aside_rows(warehouse)
    assert SetAsideRow("2001", "refused", "no", "open") in rows
    assert [row.state for row in rows if row.key == "2002"] == ["replaced", "open"]
    released_by = warehouse.run(
        lambda tx: tx.fetch_all(
            WaitingRow,
            "SELECT key, state, NULL::uuid AS hold_id, released_delivery_id FROM fcon.set_aside_record"
            " WHERE tenant_id = %(tenant_id)s AND key = '2001'",
        )
    )
    assert [row.released_delivery_id for row in released_by] == [None]


def test_setting_aside_a_key_with_an_open_row_reuses_that_row(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    where = (warehouse.dataset_id, warehouse.route_id, None, 1, 0, "1001")

    first = set_aside.Record(*where, "refused", "first", delivery_id, 1)
    second = set_aside.Record(*where, "rejected", "second", delivery_id, 1)

    assert warehouse.run(lambda tx: set_aside.set_aside(tx, first)) is True
    assert warehouse.run(lambda tx: set_aside.set_aside(tx, second)) is True

    assert set_aside_rows(warehouse) == [SetAsideRow("1001", "rejected", "second", "open")]


def test_an_older_record_set_aside_again_leaves_the_open_row(warehouse: Ledger):
    older = warehouse.seal(an_order(1001))
    newer = warehouse.seal(an_order(1001, amount="20.00"))
    where = (warehouse.dataset_id, warehouse.route_id, None, 1, 0, "1001")
    warehouse.run(lambda tx: set_aside.set_aside(tx, set_aside.Record(*where, "refused", "newer", newer, 2)))

    kept = warehouse.run(lambda tx: set_aside.set_aside(tx, set_aside.Record(*where, "refused", "older", older, 1)))

    assert kept is False
    assert set_aside_rows(warehouse) == [SetAsideRow("1001", "refused", "newer", "open")]


def test_two_racing_set_asides_of_a_key_make_one_row(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    where = (warehouse.dataset_id, warehouse.route_id, None, 1, 0, "1001")
    second = set_aside.Record(*where, "refused", "second", delivery_id, 1)

    def race(tx: Transaction) -> bool:
        return set_aside.set_aside(tx, second)

    with warehouse.store.transaction(warehouse.tenant) as first:
        set_aside.set_aside(first, set_aside.Record(*where, "refused", "first", delivery_id, 1))
        racing = threading.Thread(target=warehouse.run, args=(race,))
        racing.start()
        time.sleep(0.5)
    racing.join()

    assert set_aside_rows(warehouse) == [SetAsideRow("1001", "refused", "second", "open")]


# Listing.


def test_holds_are_listed_waiting_first_with_their_route_slice_and_version(warehouse: Ledger):
    first_delivery = held_whole(warehouse)
    first = hold_rows(warehouse)[0]
    deciding.decide(warehouse.store, approver(warehouse), first.id, approve=True, reason="fine")
    warehouse.finish_without(warehouse.started(first_delivery))
    held_whole(warehouse, amount="20.00")

    listed = holds.list_holds(warehouse.store, approver(warehouse))

    assert [(each.kind, each.route, each.slice, each.version, each.state) for each in listed] == [
        ("delivery", name_of(warehouse), "18 Oct 2026", 2, "waiting"),
        ("delivery", name_of(warehouse), "18 Oct 2026", 1, "approved"),
    ]
    assert (listed[1].decided_by, listed[1].reason) == (warehouse.tenant.actor, "fine")


def waiting_too_long(route: Ledger) -> bool:
    [hold] = holds.list_holds(route.store, approver(route))
    return hold.waiting_too_long


def made_earlier(route: Ledger, hours: int) -> None:
    """The route's holds as if they had been made so many hours earlier."""
    query = """UPDATE fcon.hold SET created_at = created_at - make_interval(hours => %(hours)s)
        WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s"""
    route.run(lambda tx: tx.execute(query, {"hours": hours, "id": route.route_id}))


def test_a_hold_past_a_day_is_marked_as_waiting_too_long_until_it_is_decided(warehouse: Ledger):
    held_whole(warehouse)
    made_earlier(warehouse, 23)
    before = waiting_too_long(warehouse)
    made_earlier(warehouse, 2)
    after = waiting_too_long(warehouse)
    [hold] = hold_rows(warehouse)

    deciding.decide(warehouse.store, approver(warehouse), hold.id, approve=True, reason="fine")

    assert (before, after, waiting_too_long(warehouse)) == (False, True, False)


def test_a_routes_own_limit_says_when_its_hold_waits_too_long(
    warehouse: Ledger, set_setting: Callable[[Context, UUID, str, str], None]
):
    held_whole(warehouse)
    made_earlier(warehouse, 5)
    set_setting(warehouse.tenant, warehouse.route_id, "hold-alert-after", "4h")

    assert waiting_too_long(warehouse)


def test_a_hold_of_a_route_no_longer_in_the_code_waits_too_long_after_a_day(warehouse: Ledger):
    held_whole(warehouse)
    gone = "UPDATE fcon.catalog_entry SET is_in_code = false WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
    warehouse.run(lambda tx: tx.execute(gone, {"id": warehouse.route_id}))
    before = waiting_too_long(warehouse)
    made_earlier(warehouse, 25)

    assert (before, waiting_too_long(warehouse)) == (False, True)


def test_the_stale_overwrite_guard_applies_to_a_replay(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)
    replay = warehouse.run(lambda tx: operating.replay(tx, delivery_id, "again"))

    assert warehouse.run(lambda tx: sending.is_guarded(tx, warehouse.read(replay))) is True


def shape_change_held(route: Ledger) -> UUID:
    """A hold of the dataset's change of shape, which names no route and no delivery."""
    values = {"kind": "shape_change", "dataset_id": route.dataset_id, "state": "waiting"}
    return UUID(str(route.run(lambda tx: tx.insert(HOLD, values))["id"]))


def test_a_hold_of_no_route_is_listed_and_waits_too_long_after_a_day(warehouse: Ledger):
    hold_id = shape_change_held(warehouse)
    before = waiting_too_long(warehouse)
    older = """UPDATE fcon.hold SET created_at = created_at - interval '25 hours'
        WHERE tenant_id = %(tenant_id)s AND id = %(id)s"""
    warehouse.run(lambda tx: tx.execute(older, {"id": hold_id}))

    assert (before, waiting_too_long(warehouse)) == (False, True)


def test_a_hold_of_no_delivery_is_closed_by_its_decision_alone(warehouse: Ledger):
    hold_id = shape_change_held(warehouse)

    assert deciding.decide(warehouse.store, approver(warehouse), hold_id, approve=True, reason="fine") == Decided(
        hold_id, "approved", None, totals=Totals(0, 0, 0, 0)
    )


def test_another_tenants_set_aside_and_waiting_records_are_not_read(
    warehouse: Ledger, new_tenant: Callable[[], Context]
):
    records_held(warehouse, "1001")
    other = new_tenant()

    with pytest.raises(LookupError), warehouse.store.transaction(other) as tx:
        listing.set_aside(tx, name_of(warehouse))
    with pytest.raises(LookupError), warehouse.store.transaction(other) as tx:
        listing.waiting(tx, name_of(warehouse))


def test_a_record_refused_in_a_released_delivery_is_sent_again_when_asked(warehouse: Ledger):
    made = released(warehouse)
    attempt = warehouse.started(made)

    def refuse(tx: Transaction) -> None:
        changes = sending.block_changes(tx, attempt, 0).changes
        recording.block_done(
            tx, attempt, 0, [recording.Answer.to(change, "refused", reason="no") for change in changes]
        )
        recording.finish(tx, attempt)

    warehouse.run(refuse)
    [row] = [each for each in set_aside_rows(warehouse) if each.state == "open"]
    record_id = warehouse.run(
        lambda tx: tx.fetch_all(
            Ids,
            "SELECT id FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s"
            " AND state = 'open'",
            {"route_id": warehouse.route_id},
        )
    )[0].id

    again = warehouse.run(lambda tx: resending.resend(tx, record_id))
    resent = warehouse.started(again)

    assert row.key == "1001"
    assert [change.key for change in warehouse.run(lambda tx: sending.block_changes(tx, resent, 0)).changes] == ["1001"]


@dataclass(frozen=True)
class Ids:
    id: UUID


def test_a_holds_slice_hides_its_personal_part_from_one_without_the_right(warehouse: Ledger):
    held_whole(warehouse)
    define_also(warehouse, personal=["ordered_at"])
    reader = replace(approver(warehouse), may_see_personal_data=True)

    [hidden] = holds.list_holds(warehouse.store, approver(warehouse))
    [whole] = holds.list_holds(warehouse.store, reader)

    assert (hidden.slice, whole.slice) == ("****", "18 Oct 2026")
    for show in (holds.one_hold, holds.show_hold):
        shown = [show(warehouse.store, each, hidden.id).slice for each in (approver(warehouse), reader)]
        assert shown == ["****", "18 Oct 2026"]
