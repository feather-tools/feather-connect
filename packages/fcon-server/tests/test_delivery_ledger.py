"""A delivery's moves: round 3's state machine of issue 31, every move at the row version read (design decision 5)."""

import itertools
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import get_args
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb
from server_kit import Ledger, a_catalog, an_order

from fcon_server.delivery import ledger, recording
from fcon_server.delivery.ledger import DeliveryState, StateMoveError
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import DELIVERY, PARTITION, VERSION
from fcon_server.store.transaction import Store

type SetSetting = Callable[[Context, UUID, str, str], None]

ALLOWED = {
    ("waiting", "applying"),
    ("waiting", "held"),
    ("waiting", "skipped"),
    ("applying", "applied"),
    ("applying", "failed"),
    ("applying", "held"),
    ("applying", "skipped"),  # an operator's skip between two tries (#209)
    ("failed", "waiting"),
    ("failed", "held"),
    ("failed", "superseded"),
    ("failed", "skipped"),
    ("held", "waiting"),
    ("held", "skipped"),
    ("applied", "reversing"),
    ("reversing", "reversed"),
    ("reversing", "reversing"),
    ("reversing", "applied"),
    *((state, "lost") for state in get_args(DeliveryState.__value__) if state != "lost"),
}
EVERY_MOVE = list(itertools.product(get_args(DeliveryState.__value__), repeat=2))


@pytest.mark.parametrize(("from_state", "to"), sorted(ALLOWED))
def test_the_ledger_allows_the_move(from_state: DeliveryState, to: DeliveryState):
    assert ledger.can_move(from_state, to)


@pytest.mark.parametrize(("from_state", "to"), [move for move in EVERY_MOVE if move not in ALLOWED])
def test_the_ledger_refuses_any_other_move(from_state: DeliveryState, to: DeliveryState):
    assert not ledger.can_move(from_state, to)


@pytest.fixture
def delivery_of(store: Store, tenant: Context, new_catalog: Callable[..., tuple[UUID, dict[str, UUID]]]):
    """A maker of a live delivery in a given state, of a sealed version of a slice of a dataset of its own."""

    def make(state: DeliveryState) -> UUID:
        dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
        with store.transaction(tenant) as tx:
            partition = tx.insert(PARTITION, {"dataset_id": dataset_id, "values": Jsonb({}), "values_key": "{}"})
            version = tx.insert(
                VERSION,
                {
                    "dataset_id": dataset_id,
                    "partition_id": partition["id"],
                    "read_id": new_id(),
                    "kind": "complete",
                    "state": "sealed",
                    "number": 1,
                    "commit_number": 1,
                    "read_started_at": datetime.now(UTC),
                },
            )
            delivery = tx.insert(
                DELIVERY,
                {
                    "route_id": routes["warehouse"],
                    "dataset_id": dataset_id,
                    "partition_id": partition["id"],
                    "version_id": version["id"],
                    "commit_number": 1,
                    "kind": "live",
                    "content": "changes",
                    "state": state,
                },
            )
        assert isinstance(delivery["id"], UUID)
        return delivery["id"]

    return make


@pytest.mark.database
def test_a_move_writes_the_new_state_with_its_values(store: Store, tenant: Context, delivery_of: Callable[..., UUID]):
    delivery_id = delivery_of("waiting")
    with store.transaction(tenant) as tx:
        ledger.move(tx, ledger.read(tx, delivery_id), "skipped", {"reason": "not needed"})

    with store.transaction(tenant) as tx:
        moved = ledger.read(tx, delivery_id)

    assert (moved.state, moved.reason, moved.row_version) == ("skipped", "not needed", 2)


@pytest.mark.database
def test_a_move_not_in_the_table_is_refused(store: Store, tenant: Context, delivery_of: Callable[..., UUID]):
    delivery_id = delivery_of("applied")

    with pytest.raises(StateMoveError, match="from applied to waiting"), store.transaction(tenant) as tx:
        ledger.move(tx, ledger.read(tx, delivery_id), "waiting")


@pytest.mark.database
def test_a_move_at_a_version_already_moved_is_changed_by_someone_else(
    store: Store, tenant: Context, delivery_of: Callable[..., UUID]
):
    delivery_id = delivery_of("failed")
    with store.transaction(tenant) as tx:
        read_first = ledger.read(tx, delivery_id)
    with store.transaction(tenant) as tx:
        ledger.move(tx, ledger.read(tx, delivery_id), "waiting")

    with pytest.raises(ChangedBySomeoneElseError), store.transaction(tenant) as tx:
        ledger.move(tx, read_first, "skipped", {"reason": "late"})


@pytest.mark.database
def test_a_delivery_not_there_is_not_found(store: Store, tenant: Context):
    with pytest.raises(LookupError), store.transaction(tenant) as tx:
        ledger.read(tx, new_id())


@dataclass(frozen=True)
class Row:
    tries_from_attempt: int
    pin_id: UUID | None


def row_of(warehouse: Ledger, delivery_id: UUID) -> Row:
    found = warehouse.run(
        lambda tx: tx.fetch_one(
            Row,
            "SELECT tries_from_attempt, pin_id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": delivery_id},
        )
    )
    assert found is not None
    return found


@pytest.mark.database
def test_a_move_to_waiting_counts_tries_from_the_next_attempt(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    warehouse.run(lambda tx: recording.fail(tx, attempt, "lasting", "down"))

    warehouse.move(delivery_id, "waiting")

    assert row_of(warehouse, delivery_id).tries_from_attempt == 2


@pytest.mark.database
def test_a_move_to_reversing_counts_tries_from_the_next_attempt(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)

    warehouse.move(delivery_id, "reversing")

    assert row_of(warehouse, delivery_id).tries_from_attempt == 2


@pytest.mark.database
def test_an_applying_delivery_whose_task_waits_for_its_budget_goes_back_to_waiting_keeping_its_tries(warehouse: Ledger):
    """Adversarial round 1, L1-7 (convention 19): fresh tries at every budget wait would retry a failing delivery for ever."""
    delivery_id = warehouse.seal(an_order(1001))
    tries_from = row_of(warehouse, delivery_id).tries_from_attempt
    attempt = warehouse.started(delivery_id)
    warehouse.run(lambda tx: recording.fail(tx, attempt, "passing", "waiting for budget shop-api", chargeable=False))

    warehouse.run(lambda tx: ledger.wait_for_budget(tx, ledger.read(tx, delivery_id, held=True)))

    assert (warehouse.read(delivery_id).state, row_of(warehouse, delivery_id).tries_from_attempt) == (
        "waiting",
        tries_from,
    )


@pytest.mark.database
def test_only_an_applying_delivery_goes_back_to_waiting_for_its_budget(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))

    with pytest.raises(StateMoveError, match="a waiting delivery cannot go back to waiting for its budget"):
        warehouse.run(lambda tx: ledger.wait_for_budget(tx, ledger.read(tx, delivery_id, held=True)))


def test_round_3_still_has_no_move_from_applying_to_waiting_for_any_other_caller():
    assert not ledger.can_move("applying", "waiting")


@dataclass(frozen=True)
class HoldState:
    state: str
    decided_by: str | None = None


def hold_states(warehouse: Ledger, delivery_id: UUID) -> list[tuple[str, str | None]]:
    """Each hold of the delivery: its state, and who decided it."""
    holds = warehouse.run(
        lambda tx: tx.fetch_all(
            HoldState,
            "SELECT state, decided_by FROM fcon.hold WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": delivery_id},
        )
    )
    return [(hold.state, hold.decided_by) for hold in holds]


@pytest.mark.database
def test_a_held_delivery_skipped_withdraws_its_hold(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.hold_whole(delivery_id)

    warehouse.move(delivery_id, "skipped")

    assert hold_states(warehouse, delivery_id) == [("withdrawn", "system:fcon-ledger")]


@pytest.fixture
def archive(store: Store, tenant: Context) -> Ledger:
    dataset_id, routes = a_catalog(store, tenant, {"archive": {"write_mode": "replace_slice"}})
    return Ledger(store, tenant, dataset_id, routes["archive"])


def pin_exists(ledger_route: Ledger, pin_id: UUID) -> bool:
    found = ledger_route.run(
        lambda tx: tx.fetch_one(
            HoldState,
            "SELECT 'pinned' AS state FROM fcon.snapshot_pin WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": pin_id},
        )
    )
    return found is not None


@pytest.mark.database
@pytest.mark.parametrize("final", ["skipped", "lost"])
def test_a_state_delivery_at_a_final_state_lets_its_pin_go(archive: Ledger, final: DeliveryState):
    delivery_id = archive.seal(an_order(1001))
    pin_id = row_of(archive, delivery_id).pin_id
    assert pin_id is not None and pin_exists(archive, pin_id)

    archive.move(delivery_id, final)

    assert (pin_exists(archive, pin_id), row_of(archive, delivery_id).pin_id) == (False, None)


@pytest.mark.database
def test_a_state_delivery_not_final_keeps_its_pin(archive: Ledger):
    delivery_id = archive.seal(an_order(1001))
    pin_id = row_of(archive, delivery_id).pin_id
    assert pin_id is not None

    archive.move(delivery_id, "applying", "failed")

    assert pin_exists(archive, pin_id)
