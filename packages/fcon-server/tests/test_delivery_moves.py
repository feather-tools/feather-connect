"""An operator's retry, skip and supersede of one delivery, at the version read, with a reason (#209, point 12b)."""

from dataclasses import dataclass, replace
from uuid import UUID, uuid4

import pytest
from delivery_kit import fail, try_again
from server_kit import Ledger, an_order

from fcon_server.api.environment import Environment, NeedsAReasonError
from fcon_server.delivery import ledger, moves
from fcon_server.delivery.acting import NeedsWhyError
from fcon_server.delivery.moves import DeliveryRead
from fcon_server.delivery.operating import MAY_HAVE_SENT_PART, SENDING_NOW, OperationRefusedError
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.store.transaction import Transaction
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database

STAGING, PRODUCTION = Environment("staging"), Environment("production", protected=True)


def as_role(warehouse: Ledger, role: Role, reason: str | None = None) -> Caller:
    return Caller(replace(warehouse.tenant, actor="user:7", reason=reason), role)


def operator(warehouse: Ledger, reason: str | None = None) -> Caller:
    return as_role(warehouse, Role.OPERATOR, reason)


def read_of(warehouse: Ledger, delivery_id: UUID) -> DeliveryRead:
    return DeliveryRead(delivery_id, warehouse.read(delivery_id).row_version)


def failed(warehouse: Ledger, *records: dict[str, object]) -> UUID:
    delivery_id = warehouse.seal(*(records or (an_order(1001),)))
    fail(warehouse, delivery_id, "down")
    return delivery_id


def task_failed(warehouse: Ledger, delivery_id: UUID) -> None:
    def end(tx: Transaction) -> None:
        tx.execute(
            "UPDATE fcon.task SET state = 'failed' WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": delivery_id},
        )

    warehouse.run(end)


@dataclass(frozen=True)
class Audited:
    action: str
    reason: str | None
    created_by: str


def audited(warehouse: Ledger, table: str) -> list[Audited]:
    sql = (
        "SELECT action, reason, created_by FROM fcon.audit WHERE tenant_id = %(tenant_id)s"
        " AND table_name = %(table)s ORDER BY created_at, id"
    )
    return warehouse.run(lambda tx: tx.fetch_all(Audited, sql, {"table": table}))


def task_state(warehouse: Ledger, delivery_id: UUID) -> str:
    @dataclass(frozen=True)
    class _State:
        state: str

    sql = "SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    found = warehouse.run(lambda tx: tx.fetch_one(_State, sql, {"id": delivery_id}))
    assert found is not None
    return found.state


# -- retry -------------------------------------------------------------------------------------


def test_a_failed_delivery_whose_task_failed_has_its_task_queued_again(warehouse: Ledger):
    delivery_id = failed(warehouse)
    task_failed(warehouse, delivery_id)

    moves.retry(warehouse.store, operator(warehouse), STAGING, read_of(warehouse, delivery_id))

    assert (task_state(warehouse, delivery_id), warehouse.read(delivery_id).state) == ("queued", "failed")


def test_a_failed_delivery_without_a_failed_task_waits_again(warehouse: Ledger):
    delivery_id = failed(warehouse)

    moves.retry(warehouse.store, operator(warehouse), STAGING, read_of(warehouse, delivery_id))

    assert warehouse.read(delivery_id).state == "waiting"


def test_an_applied_delivery_is_not_retried(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)

    with pytest.raises(ledger.StateMoveError):
        moves.retry(warehouse.store, operator(warehouse), STAGING, read_of(warehouse, delivery_id))


def test_a_held_delivery_is_not_retried_so_its_holds_stay(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.hold_whole(delivery_id)

    with pytest.raises(ledger.StateMoveError, match="only a failed delivery is retried: this one is held"):
        moves.retry(warehouse.store, operator(warehouse), STAGING, read_of(warehouse, delivery_id))

    assert warehouse.read(delivery_id).state == "held"


def test_a_retry_in_a_protected_environment_needs_a_reason(warehouse: Ledger):
    delivery_id = failed(warehouse)

    with pytest.raises(NeedsAReasonError):
        moves.retry(warehouse.store, operator(warehouse), PRODUCTION, read_of(warehouse, delivery_id))

    assert warehouse.read(delivery_id).state == "failed"


# -- skip --------------------------------------------------------------------------------------


def test_a_skip_keeps_the_reason_and_who_skipped(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))

    made = moves.skip(warehouse.store, operator(warehouse, "sent by hand"), read_of(warehouse, delivery_id))

    after = warehouse.read(delivery_id)
    assert (made, after.state, after.reason) == (None, "skipped", "sent by hand")
    assert audited(warehouse, "fcon.delivery")[-1] == Audited("update", "sent by hand", "user:7")


def test_a_failed_delivery_skipped_gives_its_catch_up(warehouse: Ledger):
    delivery_id = failed(warehouse)

    made = moves.skip(warehouse.store, operator(warehouse, "rebuilt"), read_of(warehouse, delivery_id))

    assert made is not None
    assert warehouse.read(made).kind == "catch_up"


def test_a_delivery_tried_again_is_skipped_between_its_tries_saying_it_may_have_sent_part(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    try_again(warehouse, delivery_id, "timed out")

    made = moves.skip(warehouse.store, operator(warehouse, "sent by hand"), read_of(warehouse, delivery_id))

    after = warehouse.read(delivery_id)
    assert (after.state, after.reason) == ("skipped", f"sent by hand ({MAY_HAVE_SENT_PART})")
    assert made is not None and warehouse.read(made).kind == "catch_up"


def test_a_delivery_whose_try_is_sending_now_is_not_skipped(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.started(delivery_id)  # its attempt runs: a sender holds it

    with pytest.raises(OperationRefusedError, match=SENDING_NOW):
        moves.skip(warehouse.store, operator(warehouse, "now"), read_of(warehouse, delivery_id))

    assert warehouse.read(delivery_id).state == "applying"


@pytest.mark.parametrize("reason", [None, "  "])
def test_a_skip_needs_a_reason_in_every_environment(warehouse: Ledger, reason: str | None):
    delivery_id = warehouse.seal(an_order(1001))

    with pytest.raises(NeedsWhyError, match="skipping a delivery needs a reason"):
        moves.skip(warehouse.store, operator(warehouse, reason), read_of(warehouse, delivery_id))

    assert warehouse.read(delivery_id).state == "waiting"
    assert audited(warehouse, "fcon.delivery")[-1].action == "refused"


def test_a_delivery_changed_since_it_was_read_is_not_skipped(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    read = read_of(warehouse, delivery_id)
    moves.skip(warehouse.store, operator(warehouse, "first"), read)

    with pytest.raises(ChangedBySomeoneElseError):
        moves.skip(warehouse.store, operator(warehouse, "second"), read)

    assert warehouse.read(delivery_id).reason == "first"


def test_a_delivery_the_tenant_has_not_is_not_found(warehouse: Ledger):
    with pytest.raises(NotFoundError):
        moves.skip(warehouse.store, operator(warehouse, "why"), DeliveryRead(uuid4(), 1))


@pytest.mark.parametrize("move", ["skip", "supersede"])
def test_a_viewer_neither_skips_nor_supersedes(warehouse: Ledger, move: str):
    delivery_id = failed(warehouse)
    viewer = as_role(warehouse, Role.VIEWER, "why")

    with pytest.raises(NotAllowedError):
        if move == "skip":
            moves.skip(warehouse.store, viewer, read_of(warehouse, delivery_id))
        else:
            moves.supersede(warehouse.store, viewer, read_of(warehouse, delivery_id), delivery_id)

    assert warehouse.read(delivery_id).state == "failed"


# -- supersede ---------------------------------------------------------------------------------


def test_a_failed_delivery_is_superseded_by_a_later_complete_one(warehouse: Ledger):
    first = failed(warehouse)
    later = warehouse.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])

    moves.supersede(warehouse.store, operator(warehouse, "the full read"), read_of(warehouse, first), later)

    assert (warehouse.read(first).state, warehouse.read(first).reason) == ("superseded", f"superseded by {later}")
    assert audited(warehouse, "fcon.delivery")[-1].reason == "the full read"


def test_a_supersede_needs_a_reason(warehouse: Ledger):
    first = failed(warehouse)
    later = warehouse.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])

    with pytest.raises(NeedsWhyError, match="superseding a delivery needs a reason"):
        moves.supersede(warehouse.store, operator(warehouse), read_of(warehouse, first), later)


def test_a_later_delivery_of_changes_only_is_refused(warehouse: Ledger):
    first = failed(warehouse)
    later = warehouse.seal(an_order(1001, amount="12.00"))

    with pytest.raises(OperationRefusedError, match="version 2 holds only changes"):
        moves.supersede(warehouse.store, operator(warehouse, "why"), read_of(warehouse, first), later)


def test_a_delivery_superseded_by_one_the_tenant_has_not_is_not_found(warehouse: Ledger):
    first = failed(warehouse)

    with pytest.raises(NotFoundError):
        moves.supersede(warehouse.store, operator(warehouse, "why"), read_of(warehouse, first), uuid4())
