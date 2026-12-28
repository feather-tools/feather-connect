"""What the ledger shows of a route: its deliveries, a record followed, its cross-references, set-aside and waiting records.

What `fcon data deliveries`, `follow`, `xref`, `set-aside` and `waiting` print (the command
contract of issue 36); what a delivery waits behind is computed when shown, never stored.
"""

from collections.abc import Callable
from uuid import UUID

import psycopg
import pytest
from gate_kit import Shop, approve, deliver, new_route
from server_kit import Ledger, a_catalog, an_order

from fcon_server.data.snapshot import SnapshotError
from fcon_server.delivery import listing, recording, sending
from fcon_server.delivery.listing import Counts, Followed, SentAnswer
from fcon_server.delivery.order import Started
from fcon_server.delivery.recording import Answer
from fcon_server.store.context import Context
from fcon_server.store.tables import HOLD, ROUTE_START, SET_ASIDE_RECORD, WAITING_RECORD
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database


def name_of(warehouse: Ledger) -> str:
    return warehouse.run(lambda tx: listing.route_name(tx, warehouse.route_id))


def send_all(warehouse: Ledger, attempt: Started, outcome: recording.Outcome = "applied") -> None:
    def work(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            changes = sending.block_changes(tx, attempt, block.number).changes
            recording.block_done(
                tx, attempt, block.number, [Answer.to(change, outcome, dest_id="W-1") for change in changes]
            )
        recording.finish(tx, attempt)

    warehouse.run(work)


def test_a_routes_deliveries_show_their_slice_version_state_and_counts(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001), an_order(1002))
    send_all(warehouse, warehouse.started(delivery_id))

    [shown] = warehouse.run(lambda tx: listing.deliveries(tx, name_of(warehouse))).deliveries

    assert (shown.id, shown.slice, shown.version, shown.commit_number, shown.kind, shown.content, shown.state) == (
        delivery_id,
        "18 Oct 2026",
        1,
        1,
        "live",
        "changes",
        "applied",
    )
    assert shown.counts == Counts(applied=2)
    assert (shown.counts.waiting_approval, shown.counts.waiting_parent, shown.replay_of) == (0, 0, None)
    assert [(attempt.number, attempt.state) for attempt in shown.attempts] == [(1, "succeeded")]


def test_a_routes_deliveries_go_by_slice_then_commit(warehouse: Ledger):
    later_slice = warehouse.seal(an_order(1002, day="2026-10-19"))
    first = warehouse.seal(an_order(1001))
    second = warehouse.seal(an_order(1001, amount="12.00"))

    shown = warehouse.run(lambda tx: listing.deliveries(tx, name_of(warehouse))).deliveries

    assert [delivery.id for delivery in shown] == [first, second, later_slice]


def test_a_waiting_delivery_shows_the_version_it_waits_behind(warehouse: Ledger):
    first = warehouse.seal(an_order(1001))
    warehouse.move(first, "applying", "failed")
    warehouse.seal(an_order(1001, amount="12.00"))

    shown = warehouse.run(lambda tx: listing.deliveries(tx, name_of(warehouse))).deliveries

    assert [delivery.waits_behind for delivery in shown] == [None, 1]


def test_a_moved_records_delivery_names_the_slice_of_the_one_it_waits_behind(warehouse: Ledger):
    """Order 1001 moved from 18 to 19 October: its delivery waits behind the failed one of its old slice (#207)."""
    old_slice = warehouse.seal(an_order(1001))
    warehouse.move(old_slice, "applying", "failed")
    warehouse.seal(an_order(1001, day="2026-10-19", amount="12.00"))

    shown = warehouse.run(lambda tx: listing.deliveries(tx, name_of(warehouse))).deliveries

    assert [(each.waits_behind, each.waits_behind_slice) for each in shown] == [(None, None), (1, "18 Oct 2026")]


def test_a_delivery_waiting_in_its_own_slice_names_no_other(warehouse: Ledger):
    first = warehouse.seal(an_order(1001))
    warehouse.move(first, "applying", "failed")
    warehouse.seal(an_order(1001, amount="12.00"))

    shown = warehouse.run(lambda tx: listing.deliveries(tx, name_of(warehouse))).deliveries

    assert shown[1].waits_behind_slice is None


def test_a_superseded_delivery_shows_the_version_that_superseded_it(
    warehouse: Ledger, set_setting: Callable[..., None]
):
    set_setting(warehouse.tenant, warehouse.route_id, "supersede-automatically", "on")
    first = warehouse.seal(an_order(1001))
    warehouse.move(first, "applying", "failed")
    warehouse.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])

    shown = warehouse.run(lambda tx: listing.deliveries(tx, name_of(warehouse))).deliveries

    assert [(delivery.state, delivery.superseded_by) for delivery in shown] == [("superseded", 2), ("waiting", None)]


def test_a_delivery_of_a_slices_state_shows_how_many_records_it_sends(store: Store, tenant: Context):
    dataset_id, routes = a_catalog(store, tenant, {"archive": {"write_mode": "replace_slice"}})
    archive = Ledger(store, tenant, dataset_id, routes["archive"])
    archive.seal(an_order(1001), an_order(1002))

    [shown] = archive.run(lambda tx: listing.deliveries(tx, name_of(archive))).deliveries

    assert (shown.content, shown.records) == ("state", 2)


def test_a_routes_starting_points_are_shown(warehouse: Ledger):
    def started_from_commit_3(tx: Transaction) -> None:
        values = {"route_id": warehouse.route_id, "dataset_id": warehouse.dataset_id}
        tx.insert(ROUTE_START, {**values, "as_of_commit": 3, "reason": "added"})

    warehouse.run(started_from_commit_3)

    [start] = warehouse.run(lambda tx: listing.deliveries(tx, name_of(warehouse))).starts

    assert (start.as_of_commit, start.reason) == (3, "added")


def test_a_route_not_in_the_catalog_is_not_found(warehouse: Ledger):
    with pytest.raises(LookupError, match="no route named shop.nowhere"):
        warehouse.run(lambda tx: listing.deliveries(tx, "shop.nowhere"))


def test_another_tenants_route_is_not_found(warehouse: Ledger, new_tenant: Callable[[], Context]):
    name = name_of(warehouse)

    with pytest.raises(LookupError), warehouse.store.transaction(new_tenant()) as tx:
        listing.deliveries(tx, name)


def test_a_record_followed_shows_what_was_received_sent_and_answered(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    send_all(warehouse, warehouse.started(delivery_id))

    followed = warehouse.run(lambda tx: listing.follow(tx, name_of(warehouse), "1001", may_see_personal_data=True))

    assert followed == Followed("1001", an_order(1001), an_order(1001), SentAnswer("applied", "W-1", None), delivery_id)


def test_a_record_followed_by_a_caller_without_personal_data_shows_no_payload(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    send_all(warehouse, warehouse.started(delivery_id))

    followed = warehouse.run(lambda tx: listing.follow(tx, name_of(warehouse), "1001", may_see_personal_data=False))

    assert (followed.received, followed.sent, followed.answer) == (None, None, SentAnswer("applied", "W-1", None))


def test_a_record_never_sent_is_followed_to_nothing(warehouse: Ledger):
    warehouse.seal(an_order(1001))

    followed = warehouse.run(lambda tx: listing.follow(tx, name_of(warehouse), "1001", may_see_personal_data=True))

    assert followed == Followed("1001", None, None, None, None)


def test_a_keys_cross_references_are_shown(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    send_all(warehouse, warehouse.started(delivery_id))

    shown = warehouse.run(lambda tx: listing.cross_references(tx, name_of(warehouse), "1001"))

    assert [(xref.key, xref.change_id, xref.dest_id, xref.delivery_id) for xref in shown] == [
        ("1001", "1001#0", "W-1", delivery_id)
    ]


def test_a_routes_set_aside_records_include_those_set_aside_at_read(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    send_all(warehouse, warehouse.started(delivery_id), "refused")

    def invalid_at_read(tx: Transaction) -> None:
        tx.insert(
            SET_ASIDE_RECORD,
            {
                "dataset_id": warehouse.dataset_id,
                "block_number": 1,
                "row_index": 0,
                "key": "1009",
                "reason_kind": "invalid",
                "reason": "no amount",
                "state": "open",
            },
        )

    warehouse.run(invalid_at_read)

    shown = warehouse.run(lambda tx: listing.set_aside(tx, name_of(warehouse)))

    assert [(row.key, row.reason_kind, row.reason, row.state) for row in shown] == [
        ("1001", "refused", "refused by the destination", "open"),
        ("1009", "invalid", "no amount", "open"),
    ]
    assert all(isinstance(row.id, UUID) for row in shown)


def test_a_routes_waiting_records_are_shown(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))

    def waits_for_approval(tx: Transaction) -> None:
        values = {"route_id": warehouse.route_id, "delivery_id": delivery_id}
        hold = tx.insert(HOLD, {**values, "kind": "records", "dataset_id": warehouse.dataset_id, "state": "waiting"})
        tx.insert(
            WAITING_RECORD,
            {
                **values,
                "block_number": 1,
                "row_index": 0,
                "key": "1001",
                "waits_for": "approval",
                "hold_id": hold["id"],
                "state": "waiting",
            },
        )

    warehouse.run(waits_for_approval)

    shown = warehouse.run(lambda tx: listing.waiting(tx, name_of(warehouse)))

    assert [(row.key, row.waits_for, row.parent_key, row.state) for row in shown] == [
        ("1001", "approval", None, "waiting")
    ]
    assert all(isinstance(row.id, UUID) for row in shown)


def test_a_delivery_of_a_state_that_cannot_be_read_shows_no_count(store: Store, tenant: Context, database_url: str):
    dataset_id, routes = a_catalog(store, tenant, {"archive": {"write_mode": "replace_slice"}})
    archive = Ledger(store, tenant, dataset_id, routes["archive"])
    delivery_id = archive.seal(an_order(1001))
    with psycopg.connect(database_url) as connection:
        connection.execute(
            b"UPDATE fcon.version SET state = 'lost' WHERE id = %s", [archive.read(delivery_id).version_id]
        )

    [shown] = archive.run(lambda tx: listing.deliveries(tx, name_of(archive))).deliveries

    assert shown.records is None


def test_a_record_is_followed_past_newer_deliveries_of_other_records(warehouse: Ledger):
    first = warehouse.seal(an_order(1001))
    send_all(warehouse, warehouse.started(first))
    send_all(warehouse, warehouse.started(warehouse.seal(an_order(1002))))

    followed = warehouse.run(lambda tx: listing.follow(tx, name_of(warehouse), "1001", may_see_personal_data=False))

    assert followed.delivery_id == first


def test_a_route_id_not_in_the_catalog_has_no_name(warehouse: Ledger):
    with pytest.raises(LookupError):
        warehouse.run(lambda tx: listing.route_name(tx, warehouse.dataset_id))


def test_a_record_whose_state_can_no_longer_be_read_is_followed_without_it(
    warehouse: Ledger, monkeypatch: pytest.MonkeyPatch
):
    delivery_id = warehouse.seal(an_order(1001))
    send_all(warehouse, warehouse.started(delivery_id))

    def expired(*_: object) -> None:
        raise SnapshotError("the base of commit 1 expired")

    monkeypatch.setattr("fcon_server.delivery.listing.content_as_of", expired)

    followed = warehouse.run(lambda tx: listing.follow(tx, name_of(warehouse), "1001", may_see_personal_data=True))

    assert (followed.received, followed.sent, followed.delivery_id) == (None, an_order(1001), delivery_id)


def test_a_record_is_followed_to_its_latest_sent_delivery_whatever_its_commit(warehouse: Ledger, database_url: str):
    first = warehouse.seal(an_order(1001))
    send_all(warehouse, warehouse.started(first))
    later = warehouse.seal(an_order(1001, amount="12.00"))
    send_all(warehouse, warehouse.started(later))
    with psycopg.connect(database_url) as connection:  # as a resend at an older commit stands
        connection.execute("UPDATE fcon.delivery SET commit_number = 0 WHERE id = %s", [later])

    followed = warehouse.run(lambda tx: listing.follow(tx, name_of(warehouse), "1001", may_see_personal_data=False))

    assert followed.delivery_id == later


def test_what_waits_for_approval_is_what_still_does(store: Store, tenant: Context):
    """A change taken out, and a delivery held whole, wait until they are decided."""
    for approval in ("every-record", "every-delivery"):
        orders = new_route(store, tenant)({"approval": approval})
        deliver(orders, Shop(), an_order(1001), an_order(1002))

        def waiting(route: Ledger = orders) -> int:
            shown = route.run(lambda tx: listing.deliveries(tx, name_of(route))).deliveries
            return shown[0].counts.waiting_approval

        assert waiting() == 2
        approve(orders)
        assert waiting() == 0
