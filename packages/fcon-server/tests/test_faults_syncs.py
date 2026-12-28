"""Fault tests of a sync by id and a force push (sync-by-id, design § "Where this meets the newest-version rule").

Against the real Postgres, through the worker's own entry points (`fault_kit`) and the approval
gate's sender (`gate_kit`): a sync whose fetch overlaps a comparison that saw other content never
lets the older copy win; a force pushed copy of an older commit than the route holds is left out; a
force push sent after the record changed again sends the newest copy; a record the source fails on
is never deleted: its answer waits, then it is set aside once its retry-for has passed.
"""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import UUID

import pytest
from fault_kit import Background, Hub, open_hub, order
from gate_kit import NO_LIMITS, Shop, deliver, deliver_all, new_route, resend_all
from server_kit import Ledger, an_order

from fcon_server.delivery import forcing
from fcon_server.delivery.routes import route
from fcon_server.store.context import Context
from fcon_server.store.tables import SYNC_REQUEST
from fcon_server.store.transaction import ConnectionSource, Store, Transaction
from fcon_server.syncing import SyncAsked, sync_records
from fcon_server.syncing.answers import sync_answers
from fcon_server.users.rights import Caller, Role

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

ORDER = 1001


@pytest.fixture
def hub(
    store: Store, store_source: ConnectionSource, tenant: Context, database_url: str, tmp_path: Path
) -> Iterator[Hub]:
    """The package recorded, its flows on, its till taking any change, and order 1001 held as "new" at 100.00."""
    with open_hub(store, store_source, tenant, database_url, tmp_path) as opened:
        for setting, value in NO_LIMITS.items():
            opened.set("till", setting, value)
        opened.seal_order(ORDER, "new", amount="100.00")
        yield opened


def operator(hub: Hub) -> Caller:
    return Caller(replace(hub.tenant, reason="the till lost it"), Role.OPERATOR)


def synced(hub: Hub, *, force: bool = False) -> UUID:
    """An operator syncs order 1001, or force pushes it to every route."""
    asked = SyncAsked(f"{hub.package}.orders", [str(ORDER)], force=force)
    return sync_records(hub.store, operator(hub), asked).id


def answer(hub: Hub, request_id: UUID) -> str:
    [found] = sync_answers(hub.store, operator(hub), f"{hub.package}.orders", request_id).answers
    return found.answer


def statuses(hub: Hub) -> list[object]:
    """Each status order 1001 had in the hub, oldest first."""
    return [each and each["status"] for each in hub.history(ORDER)]


def amounts(till: Shop) -> list[object]:
    """The amount of each change of order 1001 the till was written, in order."""
    return [(each.record or {}).get("amount") for block in till.written for each in block.changes]


# (a) A sync's fetch seals "shipped" while a comparison that listed "paid" is reading; the comparison seals.


def test_a_a_comparisons_older_copy_never_wins_over_a_syncs_fetch(hub: Hub):
    hub.shop.has({str(ORDER): order(ORDER, "paid", amount="100.00")})
    hub.shop.hold("list")
    hub.start_comparison()
    hub.run_next(hub.worker(), "plan")
    reading: Background = hub.background(lambda: hub.run_next(hub.worker(), "read"))
    hub.shop.wait_asked("list")
    hub.shop.has({str(ORDER): order(ORDER, "shipped", amount="100.00")})
    request_id = synced(hub)
    hub.run_next(hub.worker(), "event-seal")

    hub.shop.let_go("list")
    reading.join()
    hub.run_until_quiet(hub.worker())

    assert (statuses(hub), answer(hub, request_id)) == (["new", "shipped"], "changed")


# (b) A force pushed copy of commit 1, refused and sent again once the route holds commit 2: left out.


def test_b_a_force_pushed_copy_older_than_the_routes_is_left_out(store: Store, tenant: Context):
    till, prices_out = Shop(), new_route(store, tenant)(NO_LIMITS)
    deliver(prices_out, till, an_order(ORDER, amount="100.00"))  # commit 1
    force_push(prices_out, str(ORDER))
    till.refuses = {str(ORDER)}
    deliver_all(prices_out, till)  # the forced copy of commit 1 is refused: set aside on the route
    till.refuses = set()
    deliver(prices_out, till, an_order(ORDER, amount="200.00"))  # the route holds commit 2

    resend_all(prices_out)
    deliver_all(prices_out, till)

    assert amounts(till) == ["100.00", "100.00", "200.00"]  # the forced copy went once, and never again


def force_push(prices_out: Ledger, key: str) -> None:
    """A force push of the key to the route, as the event seal makes it when the seal found the record unchanged."""

    def make(tx: Transaction) -> None:
        values = {"dataset_id": prices_out.dataset_id, "keys": [key], "is_force": True, "reason": "the till lost it"}
        request_id = UUID(str(tx.insert(SYNC_REQUEST, values)["id"]))
        partition_id = forcing_slice(tx, prices_out, key)
        forcing.add_forced(tx, request_id, prices_out.dataset_id, [route(tx, prices_out.route_id)], partition_id, [key])

    prices_out.run(make)


def forcing_slice(tx: Transaction, prices_out: Ledger, key: str) -> UUID:
    [copy] = forcing.current_copies(tx, prices_out.dataset_id, [key])
    found = tx.fetch_one(
        _Slice,
        "SELECT partition_id FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
        {"id": copy.version_id},
    )
    assert found is not None
    return found.partition_id


@dataclass(frozen=True)
class _Slice:
    partition_id: UUID


# (c) A force push found 1001 unchanged; it changed again before the forced delivery went: the newest copy goes.


def test_c_a_force_push_sent_after_the_record_changed_again_sends_the_newest_copy(hub: Hub):
    till_route = Ledger(hub.store, hub.tenant, hub.entry("orders"), hub.entry("till"))
    till = Shop(has={f"{ORDER}#0": {"amount": "100.00"}})
    deliver_all(till_route, till)
    request_id = synced(hub, force=True)
    hub.run_next(hub.worker(), "event-seal")

    hub.seal_order(ORDER, "new", amount="110.00")
    deliver_all(till_route, till)

    assert (answer(hub, request_id), amounts(till)) == ("unchanged", ["100.00", "110.00", "110.00"])


# (d) The source fails on 1001: the sync never deletes it; its answer waits, then it is set aside.


def test_d_a_record_the_source_fails_on_is_never_deleted_its_answer_waiting(hub: Hub):
    hub.shop.has({str(ORDER): "busy"})
    request_id = synced(hub)

    hub.run_next(hub.worker(), "event-seal")

    assert (statuses(hub), answer(hub, request_id)) == (["new"], "waiting")


def test_d_a_record_the_source_fails_on_is_set_aside_once_its_retry_for_has_passed(hub: Hub):
    hub.shop.has({str(ORDER): "busy"})
    request_id = synced(hub)
    hub.run_next(hub.worker(), "event-seal")
    hub.set("orders", "retry-for", "0s")

    hub.run_next(hub.worker(), "event-seal")

    assert (statuses(hub), answer(hub, request_id)) == (["new"], "set_aside")
