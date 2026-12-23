"""What the approval gate keeps, as its migration makes it (approval-gate, design decisions 2, 3 and 7; ADR 0049).

The changes kept as they would be sent, where each waiting record's is, and what a delivery's
judging decided. The keys, the who-and-when columns and the indexes are checked for every table
by `test_tables`; these are the rules particular to these.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, LiteralString
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb
from server_kit import a_delivery

from fcon_server.store.context import Context
from fcon_server.store.errors import AlreadyExistsError, StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import DELIVERY, DELIVERY_ATTEMPT, HOLD, WAITING_RECORD
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database


@dataclass(frozen=True)
class Held:
    """A delivery with a waiting hold of its records, and a block of its kept changes."""

    delivery_id: UUID
    route_id: UUID
    hold_id: UUID
    block_id: UUID

    def record(self, **values: object) -> dict[str, object]:
        """The values of the hold's waiting record of item 1001, kept in the block's first row."""
        return {
            "route_id": self.route_id,
            "delivery_id": self.delivery_id,
            "block_number": 0,
            "row_index": 0,
            "key": "1001",
            "waits_for": "approval",
            "hold_id": self.hold_id,
            "state": "waiting",
            "change_id": "1001#0",
            "rule": "price-jump",
            "group_digest": "9f86d081",
            "kept_block_id": self.block_id,
            "kept_row": 0,
            **values,
        }


@dataclass(frozen=True)
class _Of:
    """The route and dataset of a delivery."""

    route_id: UUID
    dataset_id: UUID


def broken_rule(error: StoreError) -> str | None:
    cause = error.__cause__
    return cause.diag.constraint_name if isinstance(cause, psycopg.Error) else None


DELIVERY_OF = "SELECT route_id, dataset_id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
KEPT = """
    SELECT rule, group_digest, change_id, kept_block_id, kept_row FROM fcon.waiting_record
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""
JUDGED = """
    SELECT verdict, verdict_policy, matched_by_rule FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def one[R](tx: Transaction, row: type[R], query: LiteralString, row_id: object) -> R:
    found = tx.fetch_one(row, query, {"id": row_id})
    assert found is not None
    return found


# Set-based, never through the store's helpers: those would copy the block into the audit log.
KEPT_ROWS = """
    CREATE TEMPORARY TABLE new_kept (
        tenant_id text NOT NULL, id uuid NOT NULL, delivery_id uuid NOT NULL, block_number integer NOT NULL,
        row_count integer NOT NULL, data bytea NOT NULL
    ) ON COMMIT DROP
"""
KEEP = """
    INSERT INTO fcon.kept_change_block
        (tenant_id, id, created_at, created_by, delivery_id, block_number, row_count, data)
    SELECT k.tenant_id, k.id, %(stamped_at)s, %(stamped_by)s, k.delivery_id, k.block_number, k.row_count, k.data
    FROM pg_temp.new_kept k WHERE k.tenant_id = %(tenant_id)s
"""


def keep_block(tx: Transaction, delivery_id: UUID) -> UUID:
    """Adds a block of the delivery's kept changes; gives its id."""
    block_id = new_id()
    tx.execute(KEPT_ROWS)
    columns = ["id", "delivery_id", "block_number", "row_count", "data"]
    tx.copy_rows("new_kept", columns, [(block_id, delivery_id, 0, 2, b"PAR1")])
    tx.execute(KEEP, tx.stamp())
    return block_id


@pytest.fixture
def held(store: Store, tenant: Context) -> Held:
    with store.transaction(tenant) as tx:
        delivery_id = a_delivery(tx)
        of = one(tx, _Of, DELIVERY_OF, delivery_id)
        hold = tx.insert(
            HOLD,
            {
                "kind": "records",
                "route_id": of.route_id,
                "dataset_id": of.dataset_id,
                "delivery_id": delivery_id,
                "state": "waiting",
            },
        )
        block_id = keep_block(tx, delivery_id)
    return Held(delivery_id, of.route_id, UUID(str(hold["id"])), block_id)


@dataclass(frozen=True)
class Kept:
    """What says where a waiting record's change is kept, and why it waits."""

    rule: str | None
    group_digest: str | None
    change_id: str | None
    kept_block_id: UUID | None
    kept_row: int | None


def test_a_waiting_record_says_why_it_waits_with_where_its_change_is_kept(store: Store, tenant: Context, held: Held):
    with store.transaction(tenant) as tx:
        record = tx.insert(WAITING_RECORD, held.record())

        kept = one(tx, Kept, KEPT, record["id"])

    assert kept == Kept("price-jump", "9f86d081", "1001#0", held.block_id, 0)


def test_a_waiting_record_outlives_its_deleted_kept_block(store: Store, tenant: Context, held: Held):
    with store.transaction(tenant) as tx:
        record = tx.insert(WAITING_RECORD, held.record(state="rejected"))
        tx.execute(
            "DELETE FROM fcon.kept_change_block WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": held.block_id}
        )

        kept = one(tx, Kept, KEPT, record["id"])

    assert (kept.kept_block_id, kept.rule) == (None, "price-jump")


def test_a_waiting_record_kept_in_a_block_names_its_row(store: Store, tenant: Context, held: Held):
    with pytest.raises(StoreError) as refused, store.transaction(tenant) as tx:
        tx.insert(WAITING_RECORD, held.record(kept_row=None))

    assert broken_rule(refused.value) == "waiting_record_kept_row"


def test_a_record_waiting_behind_an_earlier_change_names_no_hold(store: Store, tenant: Context, held: Held):
    kept_nowhere = {"hold_id": None, "change_id": None, "rule": None, "kept_block_id": None, "kept_row": None}
    with store.transaction(tenant) as tx:
        assert tx.insert(WAITING_RECORD, held.record(waits_for="earlier", **kept_nowhere))


@pytest.mark.parametrize("waits_for", ["approval", "parent"])
def test_a_record_waiting_for_an_approval_or_a_parent_names_it(
    store: Store, tenant: Context, held: Held, waits_for: str
):
    with pytest.raises(StoreError) as refused, store.transaction(tenant) as tx:
        tx.insert(WAITING_RECORD, held.record(waits_for=waits_for, hold_id=None))

    assert broken_rule(refused.value) == "waiting_record_waits_for_what"


def test_a_change_of_a_delivery_waits_once(store: Store, tenant: Context, held: Held):
    with store.transaction(tenant) as tx:
        tx.insert(WAITING_RECORD, held.record())

    with pytest.raises(AlreadyExistsError), store.transaction(tenant) as tx:
        tx.insert(WAITING_RECORD, held.record(kept_row=1))


def test_both_pieces_of_a_split_record_wait(store: Store, tenant: Context, held: Held):
    with store.transaction(tenant) as tx:
        tx.insert(WAITING_RECORD, held.record())

        assert tx.insert(WAITING_RECORD, held.record(change_id="1001#1", kept_row=1))


def test_the_kept_blocks_are_not_split_by_day(database_url: str):
    """A hold never times out, so no day of them could ever be dropped whole."""
    with psycopg.connect(database_url) as connection:
        found = connection.execute("SELECT relkind FROM pg_class WHERE oid = 'fcon.kept_change_block'::regclass")

        assert found.fetchall() == [("r",)]


@dataclass(frozen=True)
class Judged:
    """What a delivery keeps of its judging."""

    verdict: dict[str, Any] | None
    verdict_policy: str | None
    matched_by_rule: dict[str, int]


def test_a_delivery_not_judged_has_no_verdict(store: Store, tenant: Context, held: Held):
    with store.transaction(tenant) as tx:
        judged = one(tx, Judged, JUDGED, held.delivery_id)

    assert judged == Judged(None, None, {})


@pytest.mark.parametrize("values", [{"verdict": Jsonb({"holds": "delivery"})}, {"verdict_policy": "9f86d081"}])
def test_a_verdict_goes_with_the_policy_it_was_judged_under(
    store: Store, tenant: Context, held: Held, values: dict[str, object]
):
    with pytest.raises(StoreError) as refused, store.transaction(tenant) as tx:
        tx.update(DELIVERY, {"id": held.delivery_id}, values, 1)

    assert broken_rule(refused.value) == "delivery_verdict_policy"


def test_a_released_delivery_sends_kept_changes(store: Store, tenant: Context, held: Held):
    with store.transaction(tenant) as tx:
        assert tx.update(DELIVERY, {"id": held.delivery_id}, {"kind": "released", "content": "kept"}, 1) == 2


def test_an_attempt_ends_held(store: Store, tenant: Context, held: Held):
    with store.transaction(tenant) as tx:
        ended = {"state": "held", "started_at": tx.now(), "ended_at": tx.now(), "is_chargeable": False}

        assert tx.insert(DELIVERY_ATTEMPT, {"delivery_id": held.delivery_id, "number": 1, **ended})


def test_a_kept_block_is_of_a_delivery_of_its_own_tenant(store: Store, held: Held, new_tenant: Callable[[], Context]):
    with pytest.raises(StoreError) as refused, store.transaction(new_tenant()) as tx:
        keep_block(tx, held.delivery_id)

    assert broken_rule(refused.value) == "kept_change_block_of_delivery"
