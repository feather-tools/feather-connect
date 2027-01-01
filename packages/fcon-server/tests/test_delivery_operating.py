"""An operator's moves of deliveries, and a version lost (design decision 5, as the design stands after seven rounds)."""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from uuid import UUID

import psycopg
import pytest
from server_kit import Ledger, a_catalog, an_order

from fcon_sdk.changes import ChangeBlock
from fcon_server.data.versions import check_version_blocks, lost_reason
from fcon_server.delivery import ledger, operating, order, outgoing, recording, sending, starting
from fcon_server.delivery.ledger import StateMoveError
from fcon_server.delivery.making import NewDelivery, add_delivery
from fcon_server.delivery.operating import OperationRefusedError
from fcon_server.delivery.routes import route
from fcon_server.store.context import Context
from fcon_server.store.tables import DELIVERY, DELIVERY_ATTEMPT
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database


@pytest.fixture
def reversible(store: Store, tenant: Context) -> Ledger:
    """A route whose destination can reverse."""
    dataset_id, routes = a_catalog(store, tenant, {"warehouse": {"destination": {"can_reverse": True}}})
    return Ledger(store, tenant, dataset_id, routes["warehouse"])


def failed(route: Ledger, delivery_id: UUID) -> UUID:
    attempt = route.started(delivery_id)
    route.run(lambda tx: recording.fail(tx, attempt, "lasting", "down"))
    return delivery_id


@dataclass(frozen=True)
class Shown:
    id: UUID
    kind: str
    content: str
    state: str
    commit_number: int
    reason: str | None
    replay_of_id: UUID | None
    superseded_by_id: UUID | None
    pin_id: UUID | None


def shown(route: Ledger) -> list[Shown]:
    return route.run(
        lambda tx: tx.fetch_all(
            Shown,
            "SELECT id, kind, content, state, commit_number, reason, replay_of_id, superseded_by_id, pin_id"
            " FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s"
            " ORDER BY commit_number, id",
            {"route_id": route.route_id},
        )
    )


def one(route: Ledger, delivery_id: UUID) -> Shown:
    return next(row for row in shown(route) if row.id == delivery_id)


def test_a_failed_delivery_retried_waits_again(warehouse: Ledger):
    delivery_id = failed(warehouse, warehouse.seal(an_order(1001)))

    warehouse.run(lambda tx: operating.retry(tx, delivery_id))

    assert one(warehouse, delivery_id).state == "waiting"


def test_an_applied_delivery_is_not_retried(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)

    with pytest.raises(StateMoveError):
        warehouse.run(lambda tx: operating.retry(tx, delivery_id))


def test_a_waiting_delivery_skipped_keeps_the_reason_and_needs_no_catch_up(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))

    catch_up = warehouse.run(lambda tx: operating.skip(tx, delivery_id, "not wanted"))

    assert (catch_up, one(warehouse, delivery_id).state, one(warehouse, delivery_id).reason) == (
        None,
        "skipped",
        "not wanted",
    )


def test_a_failed_delivery_skipped_is_caught_up_by_the_slices_state_at_the_last_commit(warehouse: Ledger):
    delivery_id = failed(warehouse, warehouse.seal(an_order(1001)))
    warehouse.seal(an_order(1002, day="2026-10-19"))

    catch_up = warehouse.run(lambda tx: operating.skip(tx, delivery_id, "warehouse rebuilt"))

    assert catch_up is not None
    made = one(warehouse, catch_up)
    assert (made.kind, made.content, made.state, made.commit_number, made.pin_id is not None) == (
        "catch_up",
        "state",
        "waiting",
        2,
        True,
    )


def test_a_skip_audits_the_operators_reason(warehouse: Ledger, database_url: str):
    delivery_id = warehouse.seal(an_order(1001))
    why = replace(warehouse.tenant, actor="user:7", reason="the shop asked")

    with warehouse.store.transaction(why) as tx:
        operating.skip(tx, delivery_id, "the shop asked")

    with psycopg.connect(database_url) as connection:
        reasons = connection.execute(
            b"SELECT reason FROM fcon.audit WHERE tenant_id = %s AND table_name = 'fcon.delivery' AND created_by = 'user:7'",
            [warehouse.tenant.tenant_id],
        ).fetchall()
    assert reasons == [("the shop asked",)]


def test_a_second_skip_at_a_commit_reuses_the_open_catch_up(warehouse: Ledger):
    first = failed(warehouse, warehouse.seal(an_order(1001)))
    live = warehouse.seal(an_order(1001, amount="12.00"))
    catch_up = warehouse.run(lambda tx: operating.skip(tx, first, "rebuilt"))
    failed(warehouse, live)

    again = warehouse.run(lambda tx: operating.skip(tx, live, "rebuilt again"))

    assert (again, [row.kind for row in shown(warehouse)].count("catch_up")) == (catch_up, 1)


def test_a_failed_delivery_is_superseded_by_a_later_complete_version(warehouse: Ledger):
    first = failed(warehouse, warehouse.seal(an_order(1001)))
    later = warehouse.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])

    warehouse.run(lambda tx: operating.supersede(tx, first, later))

    assert (one(warehouse, first).state, one(warehouse, first).superseded_by_id) == ("superseded", later)
    assert (one(warehouse, later).content, one(warehouse, later).pin_id is not None) == ("state", True)


def test_a_later_delivery_of_changes_only_is_refused_naming_its_version(warehouse: Ledger):
    first = failed(warehouse, warehouse.seal(an_order(1001)))
    later = warehouse.seal(an_order(1001, amount="12.00"))

    with pytest.raises(OperationRefusedError, match="version 2 holds only changes"):
        warehouse.run(lambda tx: operating.supersede(tx, first, later))


def test_a_complete_version_started_already_keeps_sending_its_changes(warehouse: Ledger):
    first = failed(warehouse, warehouse.seal(an_order(1001)))
    later = warehouse.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])

    def tried_once(tx: Transaction) -> None:
        now = tx.now()
        values = {"delivery_id": later, "number": 1, "state": "crashed", "started_at": now, "ended_at": now}
        tx.insert(DELIVERY_ATTEMPT, values)

    warehouse.run(tried_once)

    warehouse.run(lambda tx: operating.supersede(tx, first, later))

    assert one(warehouse, later).content == "changes"


def test_a_delivery_of_another_slice_supersedes_nothing(warehouse: Ledger):
    first = failed(warehouse, warehouse.seal(an_order(1001)))
    other = warehouse.seal(an_order(1002, day="2026-10-19"), slices=[{"day": "2026-10-19"}])

    with pytest.raises(OperationRefusedError, match="route and slice"):
        warehouse.run(lambda tx: operating.supersede(tx, first, other))


def test_an_earlier_delivery_supersedes_nothing(warehouse: Ledger):
    earlier = warehouse.seal(an_order(1001), slices=[{"day": "2026-10-18"}])
    later = failed(warehouse, _after(warehouse, earlier))

    with pytest.raises(OperationRefusedError, match="later one"):
        warehouse.run(lambda tx: operating.supersede(tx, later, earlier))


def _after(warehouse: Ledger, earlier: UUID) -> UUID:
    """A later delivery of the slice, which may start once `earlier` is skipped."""
    later = warehouse.seal(an_order(1001, amount="12.00"))
    warehouse.move(earlier, "skipped")
    return later


def test_a_replay_is_a_new_delivery_of_the_version(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)

    replay = warehouse.run(lambda tx: operating.replay(tx, delivery_id, "the warehouse lost it"))

    made = one(warehouse, replay)
    assert (made.kind, made.state, made.commit_number, made.replay_of_id, made.reason) == (
        "replay",
        "waiting",
        1,
        delivery_id,
        "the warehouse lost it",
    )


def test_a_replay_is_refused_naming_the_newer_version_applied(warehouse: Ledger):
    first = warehouse.seal(an_order(1001))
    warehouse.apply(first)
    warehouse.apply(warehouse.seal(an_order(1001, amount="12.00")))

    with pytest.raises(OperationRefusedError, match="version 2 of the slice is applied"):
        warehouse.run(lambda tx: operating.replay(tx, first, "again"))


def test_a_replay_of_a_lost_version_is_refused(warehouse: Ledger, database_url: str):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)
    with psycopg.connect(database_url) as connection:
        connection.execute(
            b"UPDATE fcon.version SET state = 'lost' WHERE id = %s", [warehouse.read(delivery_id).version_id]
        )

    with pytest.raises(OperationRefusedError, match="version 1 is lost"):
        warehouse.run(lambda tx: operating.replay(tx, delivery_id, "again"))


def test_a_delivery_of_a_state_is_not_replayed(store: Store, tenant: Context):
    dataset_id, routes = a_catalog(store, tenant, {"archive": {"write_mode": "replace_slice"}})
    archive = Ledger(store, tenant, dataset_id, routes["archive"])
    first = failed(archive, archive.seal(an_order(1001)))
    catch_up = archive.run(lambda tx: operating.skip(tx, first, "rebuilt"))
    assert catch_up is not None

    with pytest.raises(OperationRefusedError, match="only a delivery of a version"):
        archive.run(lambda tx: operating.replay(tx, catch_up, "again"))


def test_an_applied_delivery_is_reversed_saying_why(reversible: Ledger):
    delivery_id = reversible.seal(an_order(1001))
    reversible.apply(delivery_id)

    reversible.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))

    assert (one(reversible, delivery_id).state, one(reversible, delivery_id).reason) == ("reversing", "posted twice")


def split_into_lines(reversible: Ledger, delivery_id: UUID) -> None:
    """Sends the delivery as a route transform splitting 1001 into two lines would, one refused, and finishes it."""
    attempt = reversible.started(delivery_id)

    def send(tx: Transaction) -> None:
        (change,) = sending.block_changes(tx, attempt, 0).changes
        line_1 = recording.Answer.to(change, "applied", dest_id="W-1", payload={"line": 1})
        line_2 = recording.Answer.to(change, "applied", payload={"line": 2})
        line_3 = recording.Answer.to(change, "refused", reason="no stock", payload={"line": 3})
        gone = recording.Answer.to(change, "applied")
        answers = [
            replace(line_1, sent_key="1001-1"),
            replace(line_2, change_id="1001#1", sent_key="1001-2"),
            replace(line_3, change_id="1001#2", sent_key="1001-3"),
            replace(gone, change_id="1001#3", op="delete", payload=None),
        ]
        recording.block_done(tx, attempt, 0, answers)
        recording.finish(tx, attempt)

    reversible.run(send)


def test_a_reverse_sends_the_pieces_the_ledger_recorded_never_the_record_again(reversible: Ledger):
    delivery_id = reversible.seal(an_order(1001))
    split_into_lines(reversible, delivery_id)
    reversible.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    attempt = reversible.started(delivery_id)

    changes = reversible.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes

    assert [(each.change_id, each.key, each.sent_key, each.op, each.fields) for each in changes] == [
        ("1001#0", "1001", "1001-1", "upsert", {"line": 1}),
        ("1001#1", "1001", "1001-2", "upsert", {"line": 2}),
        ("1001#3", "1001", "1001", "delete", {}),
    ]


def test_a_reverse_sends_a_pieces_delete_as_recorded_never_with_the_keys_last_content(reversible: Ledger):
    reversible.seal(an_order(1001, amount="10.00"))
    reversible.move(reversible.deliveries()[0], "skipped")
    delivery_id = reversible.seal(an_order(1001, amount="12.00"))
    split_into_lines(reversible, delivery_id)
    reversible.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    attempt = reversible.started(delivery_id)

    changes = reversible.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes

    assert [each.fields for each in changes if each.op == "delete"] == [{}]


def test_a_reverse_sends_a_pieces_delete_without_a_record(reversible: Ledger):
    delivery_id = reversible.seal(an_order(1001))
    split_into_lines(reversible, delivery_id)
    reversible.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    attempt = reversible.started(delivery_id)

    def block(tx: Transaction) -> ChangeBlock:
        changes = sending.block_changes(tx, attempt, 0).changes
        return outgoing.change_block(tx, ledger.read(tx, delivery_id), 0, False, changes)

    sent = reversible.run(block).changes

    assert [(each.key, each.record) for each in sent] == [
        ("1001-1", {"line": 1}),
        ("1001-2", {"line": 2}),
        ("1001", None),
    ]


def test_a_destination_that_cannot_reverse_is_refused(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)

    with pytest.raises(OperationRefusedError, match="cannot reverse"):
        warehouse.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))


def test_a_delivery_not_applied_is_not_reversed(reversible: Ledger):
    delivery_id = reversible.seal(an_order(1001))

    with pytest.raises(StateMoveError):
        reversible.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))


def test_only_the_delivery_applied_last_is_reversed(reversible: Ledger):
    first = reversible.seal(an_order(1001))
    reversible.apply(first)
    later = reversible.seal(an_order(1001, amount="12.00"))
    reversible.apply(later)

    with pytest.raises(OperationRefusedError, match=f"delivery {later} \\(version 2\\) was applied after"):
        reversible.run(lambda tx: operating.reverse(tx, first, "posted twice"))


def test_a_second_reverse_in_a_row_is_refused_naming_the_reversed_delivery(reversible: Ledger):
    first = reversible.seal(an_order(1001))
    reversible.apply(first)
    later = reversible.seal(an_order(1001, amount="12.00"))
    reversible.apply(later)
    reverse_whole(reversible, later)

    with pytest.raises(OperationRefusedError, match=f"delivery {later} \\(version 2\\) was reversed after"):
        reversible.run(lambda tx: operating.reverse(tx, first, "posted twice"))


def test_a_reverse_waits_for_no_later_delivery_being_delivered(reversible: Ledger):
    first = reversible.seal(an_order(1001))
    reversible.apply(first)
    later = reversible.seal(an_order(1001, amount="12.00"))
    reversible.started(later)

    with pytest.raises(OperationRefusedError, match="is being delivered"):
        reversible.run(lambda tx: operating.reverse(tx, first, "posted twice"))


def test_a_reverse_clashing_with_an_open_delivery_of_its_kind_is_refused_naming_it(store: Store, tenant: Context):
    routes_given = {"archive": {"write_mode": "replace_slice", "destination": {"can_reverse": True}}}
    dataset_id, routes = a_catalog(store, tenant, routes_given)
    archive = Ledger(store, tenant, dataset_id, routes["archive"])
    first = failed(archive, archive.seal(an_order(1001)))
    catch_up = archive.run(lambda tx: operating.skip(tx, first, "rebuilt"))
    assert catch_up is not None
    archive.apply(catch_up)

    def another_open_at_its_commit(tx: Transaction) -> UUID:
        made = ledger.read(tx, catch_up)
        values = {
            "route_id": made.route_id,
            "dataset_id": made.dataset_id,
            "partition_id": made.partition_id,
            "commit_number": made.commit_number,
            "kind": "catch_up",
            "content": "state",
            "state": "waiting",
        }
        return UUID(str(tx.insert(DELIVERY, values)["id"]))

    open_catch_up = archive.run(another_open_at_its_commit)

    with pytest.raises(OperationRefusedError, match=f"delivery {open_catch_up} of the same kind and commit is open"):
        archive.run(lambda tx: operating.reverse(tx, catch_up, "posted twice"))


def reverse_whole(route: Ledger, delivery_id: UUID) -> None:
    route.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    attempt = route.started(delivery_id)
    route.run(lambda tx: operating.end_reverse(tx, attempt))


@dataclass(frozen=True)
class Xref:
    change_id: str
    destination_id: str | None
    delivery_id: UUID
    applied_commit: int


def xrefs(route: Ledger) -> list[tuple[str, str | None, UUID, int]]:
    found = route.run(
        lambda tx: tx.fetch_all(
            Xref,
            "SELECT change_id, destination_id, delivery_id, applied_commit FROM fcon.cross_reference"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY change_id",
            {"route_id": route.route_id},
        )
    )
    return [(row.change_id, row.destination_id, row.delivery_id, row.applied_commit) for row in found]


def test_reversing_removes_the_references_the_delivery_made(reversible: Ledger):
    delivery_id = reversible.seal(an_order(1001))
    reversible.apply(delivery_id)

    reverse_whole(reversible, delivery_id)

    assert (xrefs(reversible), one(reversible, delivery_id).state) == ([], "reversed")


def test_reversing_puts_back_the_value_the_delivery_replaced(reversible: Ledger):
    first = reversible.seal(an_order(1001))
    reversible.apply(first)
    later = reversible.seal(an_order(1001, amount="12.00"))
    reversible.apply(later)

    reverse_whole(reversible, later)

    assert xrefs(reversible) == [("1001#0", "W-1001", first, 1)]


def test_reversing_leaves_a_reference_another_delivery_set_since(reversible: Ledger):
    delivery_id = reversible.seal(an_order(1001))
    reversible.apply(delivery_id)
    reversible.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    attempt = reversible.started(delivery_id)

    def moved_on(tx: Transaction) -> None:
        other = reversible.seal(an_order(1002, day="2026-10-19"))
        tx.execute(
            "UPDATE fcon.cross_reference SET delivery_id = %(other)s WHERE tenant_id = %(tenant_id)s"
            " AND route_id = %(route_id)s",
            {"other": other, "route_id": reversible.route_id},
        )

    reversible.run(moved_on)
    reversible.run(lambda tx: operating.end_reverse(tx, attempt))

    assert len(xrefs(reversible)) == 1


def test_a_previous_value_from_a_delivery_since_reversed_is_removed(reversible: Ledger):
    first = reversible.seal(an_order(1001))
    reversible.apply(first)
    later = reversible.seal(an_order(1001, amount="12.00"))
    reversible.apply(later)
    reversible.run(
        lambda tx: tx.execute(
            "UPDATE fcon.delivery SET state = 'reversed' WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": first}
        )
    )

    reverse_whole(reversible, later)

    assert xrefs(reversible) == []


def test_a_stuck_reverse_is_tried_again_with_fresh_tries(reversible: Ledger):
    delivery_id = reversible.seal(an_order(1001))
    reversible.apply(delivery_id)
    reversible.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    attempt = reversible.started(delivery_id)
    reversible.run(lambda tx: recording.fail(tx, attempt, "lasting", "no such posting"))

    reversible.run(lambda tx: operating.reverse_again(tx, delivery_id, "fixed"))

    assert (one(reversible, delivery_id).state, one(reversible, delivery_id).reason) == ("reversing", "fixed")


def test_a_stuck_reverse_given_up_is_applied_again_saying_the_destination_may_be_half_undone(reversible: Ledger):
    delivery_id = reversible.seal(an_order(1001))
    reversible.apply(delivery_id)
    reversible.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    attempt = reversible.started(delivery_id)
    reversible.run(lambda tx: recording.fail(tx, attempt, "lasting", "no such posting"))

    reversible.run(lambda tx: operating.give_up_reverse(tx, delivery_id, "left as posted"))

    given_up = one(reversible, delivery_id)
    assert (given_up.state, given_up.reason, xrefs(reversible)[0][0]) == (
        "applied",
        operating.GAVE_UP + "left as posted",
        "1001#0",
    )


@pytest.mark.parametrize("move", [operating.reverse_again, operating.give_up_reverse], ids=["again", "give-up"])
def test_an_undo_still_to_be_tried_is_not_moved(reversible: Ledger, move: Callable[..., None]):
    delivery_id = reversible.seal(an_order(1001))
    reversible.apply(delivery_id)
    reversible.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))

    with pytest.raises(OperationRefusedError, match="is no stuck undo"):
        reversible.run(lambda tx: move(tx, delivery_id, "left as posted"))


def test_a_reverse_being_delivered_is_not_moved(reversible: Ledger):
    delivery_id = reversible.seal(an_order(1001))
    reversible.apply(delivery_id)
    reversible.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    reversible.started(delivery_id)

    with pytest.raises(OperationRefusedError, match="is being delivered"):
        reversible.run(lambda tx: operating.give_up_reverse(tx, delivery_id, "left as posted"))


def test_a_lost_versions_deliveries_are_lost(warehouse: Ledger, database_url: str):
    delivery_id = warehouse.seal(an_order(1001))
    version_id = warehouse.read(delivery_id).version_id
    assert version_id is not None
    with psycopg.connect(database_url) as connection:
        connection.execute(b"DELETE FROM fcon.record_block WHERE version_id = %s", [version_id])

    check_version_blocks(warehouse.store, warehouse.tenant, version_id)

    lost = warehouse.read(delivery_id)
    assert (lost.state, lost.reason) == ("lost", lost_reason(1))


def test_a_lost_versions_applied_delivery_stays_applied(warehouse: Ledger, database_url: str):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)
    version_id = warehouse.read(delivery_id).version_id
    assert version_id is not None
    with psycopg.connect(database_url) as connection:
        connection.execute(b"DELETE FROM fcon.record_block WHERE version_id = %s", [version_id])

    check_version_blocks(warehouse.store, warehouse.tenant, version_id)

    assert one(warehouse, delivery_id).state == "applied"  # so it still refuses an older version's replay


def test_a_lost_versions_delivery_being_sent_is_left_to_its_sender(warehouse: Ledger, database_url: str):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.started(delivery_id)
    version_id = warehouse.read(delivery_id).version_id
    assert version_id is not None
    with psycopg.connect(database_url) as connection:
        connection.execute(b"DELETE FROM fcon.record_block WHERE version_id = %s", [version_id])

    check_version_blocks(warehouse.store, warehouse.tenant, version_id)

    assert one(warehouse, delivery_id).state == "applying"  # it still holds back its slice's next delivery


def test_a_lost_versions_delivery_another_transaction_holds_is_marked_at_its_own_use(
    warehouse: Ledger, database_url: str
):
    delivery_id = warehouse.seal(an_order(1001))
    version_id = warehouse.read(delivery_id).version_id
    assert version_id is not None
    with psycopg.connect(database_url) as connection:
        connection.execute(b"DELETE FROM fcon.record_block WHERE version_id = %s", [version_id])
    with psycopg.connect(database_url) as holder:  # a worker starting it holds its row: never waited for
        holder.execute(b"SELECT id FROM fcon.delivery WHERE id = %s FOR UPDATE", [delivery_id])
        check_version_blocks(warehouse.store, warehouse.tenant, version_id)
        assert one(warehouse, delivery_id).state == "waiting"

    check_version_blocks(warehouse.store, warehouse.tenant, version_id)  # its own use marks it again

    assert one(warehouse, delivery_id).state == "lost"


def test_a_reverse_racing_the_next_deliverys_start_lets_one_go(reversible: Ledger, database_url: str):
    first = reversible.seal(an_order(1001))
    reversible.apply(first)
    later = reversible.seal(an_order(1001, amount="12.00"))
    answers: dict[str, object] = {}

    def reverse() -> None:
        try:
            reversible.run(lambda tx: operating.reverse(tx, first, "posted twice"))
            answers["reverse"] = "reversing"
        except OperationRefusedError:
            answers["reverse"] = "refused"

    def start() -> None:
        answers["start"] = type(reversible.start(later)).__name__

    with psycopg.connect(database_url) as holder:
        delivery = reversible.read(first)
        holder.execute(
            b"SELECT pg_advisory_xact_lock(%s, hashtext(%s || ':' || %s::text || ':' || %s::text))",
            [order.ORDER_LOCK_CLASS, reversible.tenant.tenant_id, delivery.route_id, delivery.partition_id],
        )
        racers = [threading.Thread(target=reverse), threading.Thread(target=start)]
        for racer in racers:
            racer.start()
        waiting_for_lock(database_url, 2)
    for racer in racers:
        racer.join()

    assert (answers["reverse"], answers["start"]) in {("reversing", "WaitingBehind"), ("refused", "Started")}


def waiting_for_lock(database_url: str, count: int) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with psycopg.connect(database_url) as connection:
            row = connection.execute(
                b"SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND classid = %s",
                [order.ORDER_LOCK_CLASS],
            ).fetchone()
        if row is not None and row[0] == count:
            return
        time.sleep(0.01)
    pytest.fail("the racers never waited for the slice's lock")


def test_a_held_delivery_that_failed_before_is_caught_up_when_skipped(warehouse: Ledger):
    delivery_id = failed(warehouse, warehouse.seal(an_order(1001)))
    warehouse.move(delivery_id, "held")

    catch_up = warehouse.run(lambda tx: operating.skip(tx, delivery_id, "not wanted"))

    assert catch_up is not None and one(warehouse, catch_up).kind == "catch_up"


def test_a_held_delivery_supersedes_nothing(warehouse: Ledger):
    first = failed(warehouse, warehouse.seal(an_order(1001)))
    later = warehouse.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])
    warehouse.move(later, "held")

    with pytest.raises(OperationRefusedError, match=f"delivery {later} is held"):
        warehouse.run(lambda tx: operating.supersede(tx, first, later))


def test_a_held_delivery_is_not_superseded_by_hand(warehouse: Ledger):
    first = warehouse.seal(an_order(1001))
    warehouse.move(first, "held")
    later = warehouse.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])

    with pytest.raises(StateMoveError, match="from held to superseded"):
        warehouse.run(lambda tx: operating.supersede(tx, first, later))


def test_a_catch_up_with_nothing_open_at_its_commit_is_reversed(store: Store, tenant: Context):
    routes_given = {"archive": {"write_mode": "replace_slice", "destination": {"can_reverse": True}}}
    dataset_id, routes = a_catalog(store, tenant, routes_given)
    archive = Ledger(store, tenant, dataset_id, routes["archive"])
    first = failed(archive, archive.seal(an_order(1001)))
    catch_up = archive.run(lambda tx: operating.skip(tx, first, "rebuilt"))
    assert catch_up is not None
    archive.apply(catch_up)

    archive.run(lambda tx: operating.reverse(tx, catch_up, "posted twice"))

    assert one(archive, catch_up).state == "reversing"


def test_skipping_a_delivery_never_tried_that_superseded_another_makes_a_catch_up(warehouse: Ledger):
    first = failed(warehouse, warehouse.seal(an_order(1001)))
    later = warehouse.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])
    warehouse.run(lambda tx: operating.supersede(tx, first, later))

    catch_up = warehouse.run(lambda tx: operating.skip(tx, later, "not this one"))

    assert catch_up is not None
    assert one(warehouse, catch_up).kind == "catch_up"


@pytest.mark.parametrize("state", ["skipped", "superseded", "lost"])
def test_a_delivery_that_will_send_nothing_supersedes_nothing(warehouse: Ledger, database_url: str, state: str):
    first = failed(warehouse, warehouse.seal(an_order(1001)))
    later = warehouse.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.delivery SET state = %s WHERE id = %s", [state, later])

    with pytest.raises(OperationRefusedError, match=f"delivery {later} is {state}"):
        warehouse.run(lambda tx: operating.supersede(tx, first, later))


def test_a_released_delivery_supersedes_nothing(warehouse: Ledger):
    first = failed(warehouse, warehouse.seal(an_order(1001)))
    partition_id = warehouse.read(first).partition_id

    def a_release(tx: Transaction) -> UUID:
        new = NewDelivery(partition_id, None, 2, "released", "records")
        made = add_delivery(tx, warehouse.dataset_id, route(tx, warehouse.route_id), new)
        assert made is not None
        return made

    released = warehouse.run(a_release)

    with pytest.raises(OperationRefusedError, match=f"delivery {released} sends only released records"):
        warehouse.run(lambda tx: operating.supersede(tx, first, released))


def test_a_reversed_state_is_pinned_until_the_reverse_ends(reversible: Ledger):
    reversible.read_in(an_order(1001))
    reversible.run(lambda tx: starting.start_route(tx, reversible.route_id, "restarted"))
    start = next(each for each in reversible.deliveries() if reversible.read(each).kind == "starting")
    reversible.apply(start)
    assert reversible.read(start).pin_id is None

    reversible.run(lambda tx: operating.reverse(tx, start, "wrong warehouse"))

    assert reversible.read(start).pin_id is not None
    attempt = reversible.started(start)
    reversible.run(lambda tx: operating.end_reverse(tx, attempt))
    assert (reversible.read(start).state, reversible.read(start).pin_id) == ("reversed", None)
