"""A set-aside record sent again or dismissed by an operator, at the version read (dashboard-pages, #174)."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from uuid import uuid4

import pytest
from server_kit import Ledger, a_catalog, an_order

from fcon_server.api.environment import Environment, NeedsAReasonError
from fcon_server.delivery import acting, listing, recording, sending
from fcon_server.delivery.acting import NeedsWhyError, SetAsideRead
from fcon_server.delivery.browsing import SetAsideRow, set_aside_page
from fcon_server.delivery.operating import OperationRefusedError
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.store.tables import SET_ASIDE_RECORD
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database

STAGING, PRODUCTION = Environment("staging"), Environment("production", protected=True)


def operator(warehouse: Ledger, reason: str | None = None) -> Caller:
    return Caller(replace(warehouse.tenant, reason=reason), Role.OPERATOR)


def name_of(warehouse: Ledger) -> str:
    return warehouse.run(lambda tx: listing.route_name(tx, warehouse.route_id))


def refused_once(warehouse: Ledger) -> SetAsideRead:
    """Order 1001 refused by the warehouse and set aside, as the route's page reads it."""
    attempt = warehouse.started(warehouse.seal(an_order(1001)))

    def send(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            changes = sending.block_changes(tx, attempt, block.number).changes
            answers = [recording.Answer.to(each, "refused", reason="unknown product") for each in changes]
            recording.block_done(tx, attempt, block.number, answers)
        recording.finish(tx, attempt)

    warehouse.run(send)
    row = the_record(warehouse)
    return SetAsideRead(name_of(warehouse), row.id, row.row_version)


def the_record(warehouse: Ledger) -> SetAsideRow:
    [row] = set_aside_page(warehouse.store, operator(warehouse), name_of(warehouse)).records
    return row


@dataclass(frozen=True)
class Audited:
    action: str
    reason: str | None


def audited(warehouse: Ledger, action: str) -> list[Audited]:
    sql = (
        "SELECT action, reason FROM fcon.audit WHERE tenant_id = %(tenant_id)s AND table_name = 'fcon.set_aside_record'"
        " AND action = %(action)s ORDER BY created_at, id"
    )
    return warehouse.run(lambda tx: tx.fetch_all(Audited, sql, {"action": action}))


def test_a_record_is_sent_again_in_a_delivery_of_its_own(warehouse: Ledger):
    read = refused_once(warehouse)
    before = len(warehouse.deliveries())

    acting.send_again(warehouse.store, operator(warehouse), STAGING, read)

    assert (the_record(warehouse).state, len(warehouse.deliveries())) == ("retrying", before + 1)


def test_a_second_press_of_send_again_sends_nothing_more(warehouse: Ledger):
    read = refused_once(warehouse)
    acting.send_again(warehouse.store, operator(warehouse), STAGING, read)
    before = len(warehouse.deliveries())

    acting.send_again(warehouse.store, operator(warehouse), STAGING, read)

    assert len(warehouse.deliveries()) == before


def test_a_record_is_dismissed_saying_why_and_by_whom_once(warehouse: Ledger):
    read = refused_once(warehouse)

    acting.dismiss(warehouse.store, operator(warehouse, "test order"), read)
    acting.dismiss(warehouse.store, operator(warehouse, "a second press"), read)

    row = the_record(warehouse)
    assert (row.state, row.reason) == ("dismissed", "test order")
    assert audited(warehouse, "update")[-1] == Audited("update", "test order")


@pytest.mark.parametrize("reason", [None, "  "])
def test_a_record_is_dismissed_only_with_a_reason(warehouse: Ledger, reason: str | None):
    read = refused_once(warehouse)

    with pytest.raises(NeedsWhyError, match="needs a reason"):
        acting.dismiss(warehouse.store, operator(warehouse, reason), read)

    assert the_record(warehouse).state == "open"
    assert audited(warehouse, "refused") == [Audited("refused", "dismissing a set-aside record needs a reason.")]


def test_in_a_protected_environment_sending_again_needs_a_reason_too(warehouse: Ledger):
    read = refused_once(warehouse)

    with pytest.raises(NeedsAReasonError):
        acting.send_again(warehouse.store, operator(warehouse), PRODUCTION, read)
    acting.send_again(warehouse.store, operator(warehouse, "the product is known now"), PRODUCTION, read)

    assert the_record(warehouse).state == "retrying"
    assert [each.reason for each in audited(warehouse, "refused")] == ["production needs a reason for every change."]


def test_a_record_someone_else_changed_since_it_was_read_is_left_as_it_is(warehouse: Ledger):
    read = refused_once(warehouse)
    acting.dismiss(warehouse.store, operator(warehouse, "test order"), read)

    with pytest.raises(ChangedBySomeoneElseError):
        acting.send_again(warehouse.store, operator(warehouse), STAGING, read)

    assert the_record(warehouse).state == "dismissed"


def test_a_record_that_is_closed_is_not_sent_again(warehouse: Ledger):
    read = refused_once(warehouse)
    acting.dismiss(warehouse.store, operator(warehouse, "test order"), read)
    now = SetAsideRead(read.route, read.id, the_record(warehouse).row_version)

    with pytest.raises(OperationRefusedError, match="dismissed, not open"):
        acting.send_again(warehouse.store, operator(warehouse), STAGING, now)


def test_a_record_set_aside_as_it_was_read_can_only_be_dismissed(warehouse: Ledger):
    place = {"dataset_id": warehouse.dataset_id, "key": "1009", "block_number": 0, "row_index": 0}
    why = {"reason_kind": "invalid", "reason": "no date", "state": "open"}
    warehouse.run(lambda tx: tx.insert(SET_ASIDE_RECORD, place | why))
    row = the_record(warehouse)
    read = SetAsideRead(name_of(warehouse), row.id, row.row_version)

    with pytest.raises(OperationRefusedError, match="no route"):
        acting.send_again(warehouse.store, operator(warehouse), STAGING, read)
    acting.dismiss(warehouse.store, operator(warehouse, "test order"), read)

    assert the_record(warehouse).state == "dismissed"


type Act = Callable[[Store, Caller, SetAsideRead], None]


def send_again(store: Store, caller: Caller, read: SetAsideRead) -> None:
    acting.send_again(store, caller, STAGING, read)


@pytest.mark.parametrize("act", [send_again, acting.dismiss])
def test_a_viewer_may_not_act_on_a_set_aside_record(warehouse: Ledger, act: Act):
    read = refused_once(warehouse)

    with pytest.raises(NotAllowedError):
        act(warehouse.store, Caller(warehouse.tenant, Role.VIEWER), read)

    assert the_record(warehouse).state == "open"


@pytest.mark.parametrize("act", [send_again, acting.dismiss])
def test_a_record_of_another_route_or_tenant_or_of_none_is_not_found(
    warehouse: Ledger, new_tenant: Callable[[], Context], act: Act
):
    read = refused_once(warehouse)
    elsewhere = Caller(replace(new_tenant(), reason="why"), Role.OPERATOR)
    mine = operator(warehouse, "why")

    for caller, asked in (
        (elsewhere, read),
        (mine, replace(read, id=uuid4())),
        (mine, replace(read, route="shop.no-such-route")),
    ):
        with pytest.raises(NotFoundError):
            act(warehouse.store, caller, asked)


def test_a_record_of_another_route_of_the_tenant_is_not_found(warehouse: Ledger):
    read = refused_once(warehouse)
    _, routes = a_catalog(warehouse.store, warehouse.tenant, {"lake": {}})
    other = warehouse.run(lambda tx: listing.route_name(tx, routes["lake"]))

    with pytest.raises(NotFoundError):
        acting.send_again(warehouse.store, operator(warehouse), STAGING, replace(read, route=other))
