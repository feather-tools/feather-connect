"""What a sync by id keeps, as its migration makes it (sync-by-id, design § Data; ADR 0060).

A sync request and the routes it ticks, each inbox event's sync and answer, and a forced delivery
with its keys. The keys, the who-and-when columns and the indexes are checked for every table by
`test_tables`; these are the rules particular to these.
"""

from dataclasses import dataclass
from uuid import UUID

import psycopg
import pytest
from server_kit import a_delivery

from fcon_server.store.context import Context
from fcon_server.store.tables import DELIVERY, FORCED_RECORD, SYNC_REQUEST, SYNC_ROUTE
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database


@dataclass(frozen=True)
class _Of:
    route_id: UUID
    dataset_id: UUID
    partition_id: UUID


def of_delivery(tx: Transaction, delivery_id: UUID) -> _Of:
    found = tx.fetch_one(
        _Of,
        "SELECT route_id, dataset_id, partition_id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
        {"id": delivery_id},
    )
    assert found is not None
    return found


@dataclass(frozen=True)
class _Request:
    keys: list[str]
    is_force: bool
    reason: str | None


def test_a_sync_request_keeps_its_ids_in_order(store: Store, tenant: Context):
    with store.transaction(tenant) as tx:
        of = of_delivery(tx, a_delivery(tx))
        request = tx.insert(
            SYNC_REQUEST,
            {"dataset_id": of.dataset_id, "keys": ["1003", "1001"], "is_force": True, "reason": "lost"},
        )
        tx.insert(SYNC_ROUTE, {"sync_request_id": request["id"], "route_id": of.route_id})
        kept = tx.fetch_one(
            _Request,
            "SELECT keys, is_force, reason FROM fcon.sync_request WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": request["id"]},
        )

    assert kept == _Request(["1003", "1001"], True, "lost")


def test_a_delivery_may_be_forced_with_its_keys(store: Store, tenant: Context):
    with store.transaction(tenant) as tx:
        of = of_delivery(tx, a_delivery(tx))
        forced = tx.insert(
            DELIVERY,
            {
                "route_id": of.route_id,
                "dataset_id": of.dataset_id,
                "partition_id": of.partition_id,
                "commit_number": 1,
                "kind": "forced",
                "content": "records",
                "state": "waiting",
            },
        )
        values = {"dataset_id": of.dataset_id, "keys": ["1001"], "is_force": True, "reason": "lost"}
        request = tx.insert(SYNC_REQUEST, values)
        tx.insert(FORCED_RECORD, {"delivery_id": forced["id"], "sync_request_id": request["id"], "key": "1001"})


def test_an_inbox_events_answer_is_one_of_four(store: Store, tenant: Context, database_url: str):
    with store.transaction(tenant) as tx:
        of = of_delivery(tx, a_delivery(tx))

    with pytest.raises(psycopg.errors.CheckViolation, match="inbox_event_outcome"), psycopg.connect(database_url) as db:
        db.execute(
            "INSERT INTO fcon.inbox_event (tenant_id, id, created_at, created_by, updated_at, updated_by,"
            " row_version, dataset_id, partition_id, kind, key, event_id, state, outcome)"
            " VALUES (%s, gen_random_uuid(), now(), 'system:test', now(), 'system:test', 1, %s, %s, 'trigger',"
            " '1001', 'e-1', 'done', 'maybe')",
            (tenant.tenant_id, of.dataset_id, of.partition_id),
        )
