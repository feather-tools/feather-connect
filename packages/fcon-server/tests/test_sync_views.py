"""What the Sync by ID form prints (sync-by-id, design decision 5; issue 208).

Every route ticked on a form drawn anew, only those ticked on a form sent back, and the hints
beside the ids and the reason; a line of "Recent syncs"; and a sync's answers page: its facts,
each id's answer and where it was sent, and its refresh while an id waits.
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from fcon_server.data.browsing import DatasetHead
from fcon_server.run_views import Link, Who
from fcon_server.sync_views import AnswerRow, Typed, recent_sync_line, sync_answers_view, sync_form_view
from fcon_server.syncing.answers import AnswerKind, IdAnswer, RecentSync, RouteAnswer, SyncAnswers
from fcon_server.syncing.form import RouteToPush, SyncForm

WHO = Who("staging", "olive", "operator")
FORM = SyncForm(
    DatasetHead(uuid4(), "shop.orders", [], None, ["shop.crm", "shop.warehouse"], "order_id"),
    (RouteToPush("shop.crm", None), RouteToPush("shop.warehouse", datetime(2099, 1, 1, tzinfo=UTC))),
)


def test_a_form_drawn_anew_ticks_every_route():
    view = sync_form_view(WHO, FORM, Typed(uuid4()))

    assert [box.is_ticked for box in view.routes] == [True, True]


def test_a_form_sent_back_ticks_only_the_routes_ticked():
    view = sync_form_view(WHO, FORM, Typed(uuid4(), routes=("shop.warehouse",)))

    assert [(box.value, box.is_ticked) for box in view.routes] == [("shop.crm", False), ("shop.warehouse", True)]


def test_the_hints_say_how_many_ids_and_why_a_reason():
    view = sync_form_view(WHO, FORM, Typed(uuid4()))

    assert (view.ids_hint, view.reason_hint) == (
        "At most 100, one per line or separated by spaces or commas.",
        "Needed for a force push. It is kept in the audit log.",
    )


# -- the recent syncs ---------------------------------------------------------------------------

ASKED_AT = datetime(2026, 12, 28, 9, 30, tzinfo=UTC)


def a_recent_sync(
    ids: tuple[str, ...] = ("1001",),
    routes: tuple[str, ...] = (),
    counts: tuple[tuple[AnswerKind, int], ...] = (("changed", 1),),
) -> RecentSync:
    return RecentSync(uuid4(), ASKED_AT, "olive", ids, bool(routes), routes, counts)


def test_a_recent_sync_links_its_time_to_its_answers():
    sync = a_recent_sync()

    line = recent_sync_line("shop.orders", sync)

    assert line.asked == Link("2026-12-28 09:30:00 UTC", f"/data/shop.orders/syncs/{sync.id}")


def test_a_recent_sync_names_who_asked():
    assert recent_sync_line("shop.orders", a_recent_sync()).by == "olive"


@pytest.mark.parametrize(
    ("ids", "said"),
    [
        (("1001",), "1001"),
        (("1001", "1002", "1003"), "1001, 1002, 1003"),
        (("1", "2", "3", "4", "5"), "1, 2, 3 and 2 more"),
    ],
    ids=["one", "three", "five"],
)
def test_a_recent_sync_names_its_first_ids(ids: tuple[str, ...], said: str):
    assert recent_sync_line("shop.orders", a_recent_sync(ids=ids)).ids == said


@pytest.mark.parametrize(
    ("routes", "said"), [((), "no"), (("warehouse", "crm"), "yes: warehouse, crm")], ids=["no-force", "force"]
)
def test_a_recent_sync_says_where_it_force_pushed(routes: tuple[str, ...], said: str):
    assert recent_sync_line("shop.orders", a_recent_sync(routes=routes)).force == said


def test_a_recent_sync_counts_its_answers():
    counts: tuple[tuple[AnswerKind, int], ...] = (
        ("changed", 1), ("unchanged", 2), ("deleted", 1), ("not_found", 1), ("waiting", 3), ("set_aside", 1),
    )  # fmt: skip

    line = recent_sync_line("shop.orders", a_recent_sync(counts=counts))

    assert line.answers == "1 changed, 2 no change, 1 deleted, 1 not found, 3 waiting, 1 set aside"


# -- a sync's answers ---------------------------------------------------------------------------


def an_answer(answer: AnswerKind = "changed", *, version: int | None = None, why: str | None = None,
              is_forced: bool = False, routes: tuple[RouteAnswer, ...] = ()) -> IdAnswer:  # fmt: skip
    return IdAnswer("1001", answer, version, why, is_forced, routes)


def a_sync(*answers: IdAnswer, routes: tuple[str, ...] = (), reason: str | None = None) -> SyncAnswers:
    return SyncAnswers(uuid4(), "shop.orders", ASKED_AT, "olive", bool(routes), routes, reason, answers)


def facts_of(sync: SyncAnswers) -> dict[str, str]:
    return {fact.name: fact.value for fact in sync_answers_view(WHO, "shop.orders", sync).facts}


def rows_of(*answers: IdAnswer) -> list[AnswerRow]:
    return list(sync_answers_view(WHO, "shop.orders", a_sync(*answers)).rows)


def test_the_answers_page_is_headed_with_when_the_sync_was_asked():
    view = sync_answers_view(WHO, "shop.orders", a_sync(an_answer()))

    assert view.shell.heading == "Sync of 2026-12-28 09:30:00 UTC"


def test_the_facts_name_who_asked_without_a_force_push():
    assert facts_of(a_sync(an_answer())) == {"Asked by": "olive", "Force push": "no", "Answered": "1 of 1 id"}


def test_the_facts_name_a_force_push_its_routes_and_its_reason():
    sync = a_sync(an_answer(), an_answer("waiting"), routes=("crm", "warehouse"), reason="the warehouse lost it")

    assert facts_of(sync) == {
        "Asked by": "olive",
        "Force push": "yes, to crm and warehouse",
        "Reason": "the warehouse lost it",
        "Answered": "1 of 2 ids",
    }


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (an_answer("changed", version=45), "Changed and sent in version 45"),
        (an_answer("unchanged"), "No change"),
        (an_answer("unchanged", is_forced=True), "No change, sent again"),
        (an_answer("deleted", version=46), "Not found: it was here before, so it's now deleted in version 46"),
        (an_answer("not_found"), "Not found"),
        (an_answer("waiting", why="the source is being asked"), "Waiting: the source is being asked"),
        (an_answer("set_aside", why="the shop's system is down"), "Set aside: the shop's system is down"),
    ],
    ids=["changed", "unchanged", "sent-again", "deleted", "not-found", "waiting", "set-aside"],
)
def test_an_answer_says_what_the_id_came_to(answer: IdAnswer, said: str):
    [row] = rows_of(answer)

    assert row.answer == said


def test_sent_to_says_a_route_whose_check_left_the_id_out_did_not_get_it():
    [row] = rows_of(an_answer(routes=(RouteAnswer("crm", "left_out"),)))

    assert row.sent_to == "crm: not sent: the route holds it newer, or sent nothing of it"


def test_sent_to_says_how_far_each_route_got():
    paused = datetime(2099, 1, 1, tzinfo=UTC)
    routes = (
        RouteAnswer("crm", "sent"), RouteAnswer("erp", "waiting"), RouteAnswer("shop", "held"),
        RouteAnswer("warehouse", "paused", paused), RouteAnswer("web", "failed"),
    )  # fmt: skip

    [row] = rows_of(an_answer(routes=routes))

    assert row.sent_to == (
        "crm: sent; erp: waiting; shop: waits for approval; warehouse: waits, paused until 2099-01-01 00:00:00 UTC; web: failed"
    )


@pytest.mark.parametrize("answer", ["changed", "unchanged"])
def test_an_id_the_hub_holds_links_to_its_record(answer: AnswerKind):
    [row] = rows_of(an_answer(answer))

    assert row.id == Link("1001", "/data/shop.orders/record?key=1001")


@pytest.mark.parametrize("answer", ["deleted", "not_found", "waiting", "set_aside"])
def test_an_id_the_hub_does_not_hold_is_only_text(answer: AnswerKind):
    [row] = rows_of(an_answer(answer))

    assert row.id == Link("1001", "")


def test_the_page_refreshes_while_an_id_waits():
    assert sync_answers_view(WHO, "shop.orders", a_sync(an_answer("waiting"))).refresh == 2


def test_the_page_stays_once_every_id_is_answered():
    assert sync_answers_view(WHO, "shop.orders", a_sync(an_answer())).refresh is None
