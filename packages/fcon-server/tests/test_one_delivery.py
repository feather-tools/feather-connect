"""One delivery as its page shows it: its counts, its attempts, and what the destination answered (dashboard-pages, #174)."""

from collections.abc import Callable
from uuid import UUID, uuid4

import pytest
from server_kit import Ledger, an_order

from fcon_server.delivery import listing, one_delivery, recording, resending, sending
from fcon_server.delivery.one_delivery import AnswersWanted, Place, place_of
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.tables import DELIVERY
from fcon_server.store.transaction import Transaction
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database


def operator(warehouse: Ledger) -> Caller:
    return Caller(warehouse.tenant, Role.OPERATOR)


def answer(warehouse: Ledger, delivery_id: UUID, *refused: str) -> None:
    """Sends the delivery, the destination refusing the records of these keys."""
    attempt = warehouse.started(delivery_id)

    def send(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            answers = [
                recording.Answer.to(each, "refused", reason="unknown product")
                if each.key in refused
                else recording.Answer.to(each, "applied", dest_id=f"W-{each.key}")
                for each in sending.block_changes(tx, attempt, block.number).changes
            ]
            recording.block_done(tx, attempt, block.number, answers)
        recording.finish(tx, attempt)

    warehouse.run(send)


def fail(warehouse: Ledger, delivery_id: UUID) -> None:
    attempt = warehouse.started(delivery_id)
    warehouse.run(lambda tx: recording.fail(tx, attempt, "lasting", "no answer"))


def answers(warehouse: Ledger, delivery_id: UUID, wanted: AnswersWanted | None = None) -> one_delivery.AnswersPage:
    return one_delivery.delivery_answers(warehouse.store, operator(warehouse), delivery_id, wanted or AnswersWanted())


def test_a_delivery_shows_where_it_went_its_counts_and_its_attempts(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001), an_order(1002))
    answer(warehouse, delivery_id, "1002")

    shown = one_delivery.show_delivery(warehouse.store, operator(warehouse), delivery_id)

    name = warehouse.run(lambda tx: listing.route_name(tx, warehouse.route_id))
    package = name.split(".")[0]
    assert (shown.route, shown.dataset, shown.is_route_in_code) == (name, f"{package}.orders", True)
    assert (shown.slice, shown.version, shown.kind, shown.state) == ("18 Oct 2026", 1, "live", "applied")
    assert (shown.counts.applied, shown.counts.refused, shown.counts.set_aside) == (1, 1, 1)
    [attempt] = shown.attempts
    assert (attempt.number, attempt.state, attempt.error) == (1, "succeeded", None)
    assert attempt.ended_at is not None and attempt.ended_at >= attempt.started_at
    assert (shown.failed_task, shown.waits_behind, shown.superseded_by, shown.replay_of) == (None, None, None, None)


def test_a_waiting_delivery_names_the_one_it_waits_behind(warehouse: Ledger):
    first = warehouse.seal(an_order(1001))
    fail(warehouse, first)
    second = warehouse.seal(an_order(1001, amount="12.00"))

    shown = one_delivery.show_delivery(warehouse.store, operator(warehouse), second)

    assert shown.waits_behind is not None
    assert (shown.waits_behind.id, shown.waits_behind.version) == (first, 1)


def test_a_superseded_delivery_names_the_one_that_superseded_it(warehouse: Ledger):
    first = warehouse.seal(an_order(1001))
    fail(warehouse, first)
    second = warehouse.seal(an_order(1001, amount="12.00"))
    warehouse.run(
        lambda tx: tx.update(
            DELIVERY,
            {"id": first},
            {"state": "superseded", "superseded_by_id": second},
            warehouse.read(first).row_version,
        )
    )

    shown = one_delivery.show_delivery(warehouse.store, operator(warehouse), first)

    assert shown.superseded_by is not None
    assert (shown.superseded_by.id, shown.superseded_by.version) == (second, 2)


def test_a_failed_delivery_names_its_failed_task_to_retry(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    fail(warehouse, delivery_id)

    def give_up(tx: Transaction) -> None:
        tx.execute(
            "UPDATE fcon.task SET state = 'failed' WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": delivery_id},
        )

    before = one_delivery.show_delivery(warehouse.store, operator(warehouse), delivery_id)
    warehouse.run(give_up)
    after = one_delivery.show_delivery(warehouse.store, operator(warehouse), delivery_id)

    assert before.failed_task is None
    assert after.failed_task is not None and after.failed_task.row_version == 1


def test_the_answers_show_each_records_outcome_and_never_what_was_sent(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001, amount="77.77"), an_order(1002))
    answer(warehouse, delivery_id, "1002")

    found = answers(warehouse, delivery_id)

    assert [(each.key, each.op, each.outcome, each.destination_id, each.reason) for each in found.answers] == [
        ("1001", "upsert", "applied", "W-1001", None),
        ("1002", "upsert", "refused", None, "unknown product"),
    ]
    assert found.next is None
    assert "77.77" not in repr(found)


def test_the_answers_narrow_to_an_outcome_or_a_key(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001), an_order(1002), an_order(1003))
    answer(warehouse, delivery_id, "1002")

    refused = answers(warehouse, delivery_id, AnswersWanted(outcome="refused"))
    of_1003 = answers(warehouse, delivery_id, AnswersWanted(key="1003"))

    assert [each.key for each in refused.answers] == ["1002"]
    assert [each.key for each in of_1003.answers] == ["1003"]


def test_the_answers_come_a_page_at_a_time_across_blocks(warehouse: Ledger, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(one_delivery, "ANSWERS_PAGE", 2)
    delivery_id = warehouse.seal(*(an_order(number) for number in range(1001, 1006)), block_size=2)
    answer(warehouse, delivery_id)

    first = answers(warehouse, delivery_id)
    second = answers(warehouse, delivery_id, AnswersWanted(start=place_of(first.next)))
    third = answers(warehouse, delivery_id, AnswersWanted(start=place_of(second.next)))

    pages = [[each.key for each in found.answers] for found in (first, second, third)]
    assert (pages, third.next) == ([["1001", "1002"], ["1003", "1004"], ["1005"]], None)


def test_a_look_for_a_key_reads_so_many_blocks_and_says_where_to_go_on(
    warehouse: Ledger, monkeypatch: pytest.MonkeyPatch, set_setting: Callable[[Context, UUID, str, str], None]
):
    """A delivery of a million records is not read whole for one page."""
    monkeypatch.setattr(one_delivery, "BLOCKS_READ", 1)
    set_setting(warehouse.tenant, warehouse.route_id, "batch-size", "1")
    delivery_id = warehouse.seal(an_order(1001), an_order(1002))
    answer(warehouse, delivery_id)

    first = answers(warehouse, delivery_id, AnswersWanted(key="1002"))
    second = answers(warehouse, delivery_id, AnswersWanted(key="1002", start=place_of(first.next)))

    assert (first.answers, first.next is None) == ((), False)
    assert [each.key for each in second.answers] == ["1002"]


@pytest.mark.parametrize(
    "text", [None, "", "1", "x.y.z", f"1.{UUID(int=0)}.x", f"-1.{UUID(int=0)}.0", "9" * 40 + ".a.0", "1.a.0"]
)
def test_a_place_that_does_not_read_back_is_the_first(text: str | None):
    assert place_of(text) == Place()


def test_a_released_delivery_sends_records_and_has_no_version(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    answer(warehouse, delivery_id, "1001")

    def again(tx: Transaction) -> UUID:
        [record] = listing.set_aside(tx, listing.route_name(tx, warehouse.route_id))
        return resending.resend(tx, record.id)

    shown = one_delivery.show_delivery(warehouse.store, operator(warehouse), warehouse.run(again))

    assert (shown.kind, shown.version, shown.attempts) == ("released", None, ())


def test_a_viewer_is_refused_a_delivery_and_its_answers(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    viewer = Caller(warehouse.tenant, Role.VIEWER)

    with pytest.raises(NotAllowedError):
        one_delivery.show_delivery(warehouse.store, viewer, delivery_id)
    with pytest.raises(NotAllowedError):
        one_delivery.delivery_answers(warehouse.store, viewer, delivery_id, AnswersWanted())


def test_no_delivery_or_another_tenants_is_not_found(warehouse: Ledger, new_tenant: Callable[[], Context]):
    delivery_id = warehouse.seal(an_order(1001))
    other = Caller(new_tenant(), Role.OPERATOR)

    for caller, each in ((other, delivery_id), (operator(warehouse), uuid4())):
        with pytest.raises(NotFoundError):
            one_delivery.show_delivery(warehouse.store, caller, each)
        with pytest.raises(NotFoundError):
            one_delivery.delivery_answers(warehouse.store, caller, each, AnswersWanted())
