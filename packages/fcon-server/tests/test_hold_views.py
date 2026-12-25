"""What the Holds pages say in the cases a delivered hold seldom meets: no route or slice, a whole delivery, many records."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from fcon_server.dashboard.hold_list import STATES, HoldLine, HoldsFilter, HoldsPage
from fcon_server.dashboard.hold_review import HoldReview
from fcon_server.delivery.deciding import Covered
from fcon_server.delivery.hold_changes import Place, Totals
from fcon_server.delivery.hold_facts import DecidedInAll
from fcon_server.delivery.hold_groups import ChangeGroup
from fcon_server.delivery.holds import HoldShown
from fcon_server.delivery.parts import Group, Part
from fcon_server.hold_views import Asking, ConfirmView, confirm_view, hold_view, holds_view
from fcon_server.run_views import Who, when

BAKERY = Group("department", Place(0, UUID(int=7), 3))
NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
OPERATOR = Who("staging", "olive", "operator", may_decide_holds=True)


def a_hold(**values: Any) -> HoldShown:
    given: dict[str, Any] = {
        "id": UUID(int=1),
        "kind": "records",
        "route": "shop-flows.tills",
        "slice": "store-12",
        "version": 3,
        "state": "waiting",
        "decided_by": None,
        "reason": None,
        "row_version": 7,
        "waiting_too_long": False,
        **values,
    }
    return HoldShown(**given)


def confirming(covered: Covered, *, approve: bool = True, part: Part | None = None, **hold: Any) -> ConfirmView:
    return confirm_view(OPERATOR, a_hold(**hold), Asking(approve, part or Part(), 7), covered)


def test_a_hold_of_no_route_slice_or_delivery_links_to_none():
    review = HoldReview(a_hold(route=None, slice=None, version=None), None, NOW, None, 0, Totals(0, 0, 0, 0))

    view = hold_view(OPERATOR, review, NOW)

    assert (view.route, view.delivery) == (None, None)
    assert view.shell.heading == "Hold of the whole dataset"
    assert [name for name, _ in view.facts] == ["Slice", "Held at", "Waiting for"]


@pytest.mark.parametrize("state", STATES)
def test_every_state_a_hold_can_be_in_has_a_name_and_a_page(state: str):
    hold, decided_at = a_hold(state=state, decided_by="olive"), None if state == "waiting" else NOW
    line = HoldLine(hold, (), 1, NOW, decided_at, "Olive Grant")
    review = HoldReview(hold, UUID(int=2), NOW, decided_at, 0, Totals(1, 1, 0, 0))

    listed = holds_view(OPERATOR, HoldsPage((line,), None, 0, ()), NOW, HoldsFilter(state=state), "")
    shown = hold_view(OPERATOR, review, NOW)

    assert [badge.text for badge in listed.holds[0].badges] == [state.capitalize()]
    assert [choice.text for choice in listed.states if choice.is_chosen] == [state.capitalize()]
    assert shown.opening


def test_a_withdrawn_hold_says_nobody_decided_it():
    hold = a_hold(state="withdrawn", decided_by="system:fcon-ledger", reason="restarted")

    view = hold_view(OPERATOR, HoldReview(hold, None, NOW, NOW, 0, Totals(0, 0, 0, 0)), NOW)

    assert (view.opening, view.decided) == ("Withdrawn: nobody decided it.", when(NOW))


@pytest.mark.parametrize(
    ("decided", "says"),
    [
        (DecidedInAll(1, 0), "Approved: 1 change."),
        (DecidedInAll(4, 0), "Approved: 4 changes."),
        (DecidedInAll(4, 1), "Decided in parts: 4 changes approved, 1 rejected."),
        (None, "Approved: 1 change by its last decision."),
    ],
    ids=["at-once", "in-parts", "both-ways", "not-known"],
)
def test_a_decided_hold_says_what_its_decisions_came_to(decided: DecidedInAll | None, says: str):
    review = HoldReview(a_hold(state="approved", decided=decided), None, NOW, NOW, 0, Totals(1, 1, 0, 0))

    assert hold_view(OPERATOR, review, NOW).opening == says


@pytest.mark.parametrize(
    ("unkept", "opening", "note"),
    [
        (2, "2 changes wait to go to shop-flows.tills.", "What 2 changes would do was not kept"),
        (None, "The delivery waits to go to shop-flows.tills.", "What the delivery would do was not kept"),
    ],
)
def test_a_hold_whose_changes_were_not_kept_says_so(unkept: int | None, opening: str, note: str):
    review = HoldReview(a_hold(), UUID(int=2), NOW, None, 0, Totals(0, 0, 0, 0, 0), unkept=unkept)

    view = hold_view(OPERATOR, review, NOW)

    assert view.opening == opening
    assert view.notes[0].startswith(note)


@pytest.mark.parametrize(
    ("part", "covered", "facts"),
    [
        (
            Part(group=BAKERY),
            Covered(3, 1, 401, new=2, group=ChangeGroup(None, BAKERY.text, "bakery", 4, 1), number=2),
            [
                ("Group by department", "bakery"),
                ("To decide", "2 new, 1 update, 1 delete"),
                ("The whole hold", "401 changes on 3 pages"),
            ],
        ),
        (
            Part(group=BAKERY),
            Covered(1, 0, 1, group=ChangeGroup(None, BAKERY.text, None, 1, 0), number=2),
            [
                ("Group by department", "department 2"),
                ("To decide", "1 update"),
                ("The whole hold", "1 change on 1 page"),
            ],
        ),
        (
            Part(group=BAKERY, rule="low"),
            Covered(1, 0, 6000),
            [
                ("Group by department", "one of its groups"),
                ("Held because", "low"),
                ("To decide", "1 update"),
                ("The whole hold", "6,000 changes on 30 pages"),
            ],
        ),
        (Part(rule="-"), Covered(0, 0, 0), [("Held because", "Every change waits for a person")]),
    ],
    ids=["named", "numbered", "too-big", "none"],
)
def test_the_confirmation_names_the_part_its_kinds_and_the_whole_holds_pages(
    part: Part, covered: Covered, facts: list[tuple[str, str]]
):
    assert list(confirming(covered, part=part).facts) == facts


def test_what_waits_behind_a_hold_is_counted():
    review = HoldReview(a_hold(), UUID(int=2), NOW, None, 4, Totals(2, 1, 1, 0), behind=1)

    view = hold_view(OPERATOR, review, NOW)

    assert view.notes == ("1 later change waits behind it.",)
    assert ("Changes", "1 new, 1 update") in view.facts
    assert view.went == "4 others of the delivery already went."


def test_deletes_alone_have_one_form():
    [form] = confirming(Covered(changes=0, deletes=40, waiting=41)).forms

    assert (form.button, form.says) == ("Delete 40 records", "40 records are deleted at shop-flows.tills.")
    assert form.needs_reason
    assert ("kinds", "deletes") in form.fields


@pytest.mark.parametrize(
    ("covered", "says"),
    [
        (Covered(3, 0, 3, is_whole=True), "The whole delivery goes to shop-flows.tills, exactly as shown: 3 changes."),
        (
            Covered(0, 0, 0, is_whole=True),
            "The whole delivery goes to shop-flows.tills, exactly as shown: the delivery.",
        ),
    ],
    ids=["changes", "nothing-kept"],
)
def test_a_whole_delivery_that_deletes_nothing_has_no_box(covered: Covered, says: str):
    [form] = confirming(covered, kind="delivery").forms

    assert (form.says, form.tick, form.needs_reason) == (says, None, False)


def test_many_named_records_are_named_in_part():
    part = Part(keys=frozenset(f"{1000 + each}" for each in range(13)))

    view = confirming(Covered(13, 0, 13), part=part)

    assert view.names is not None
    assert view.names.startswith("Records 1000, 1001,")
    assert view.names.endswith("1009 and 3 others.")


def test_a_hold_of_a_group_names_it_and_the_whole_dataset_too():
    hold = a_hold(slice=None, group="department dairy")

    view = hold_view(OPERATOR, HoldReview(hold, None, NOW, None, 0, Totals(1, 1, 0, 0)), NOW)

    assert view.shell.heading == "Hold of the whole dataset, department dairy"
    assert ("Group", "department dairy") in view.facts
    assert "dairy" not in repr(hold)


@pytest.mark.parametrize(
    ("decided", "before"),
    [
        (DecidedInAll(0, 0), None),
        (DecidedInAll(1, 0), "Of this hold, 1 change was approved before."),
        (DecidedInAll(0, 1), "Of this hold, 1 was rejected before."),
        (DecidedInAll(2, 2), "Of this hold, 2 changes were approved and 2 were rejected before."),
        (None, None),
    ],
)
def test_a_waiting_hold_says_what_of_it_was_decided_already(decided: DecidedInAll | None, before: str | None):
    review = HoldReview(a_hold(decided=decided), None, NOW, None, 0, Totals(1, 1, 0, 0))

    assert hold_view(OPERATOR, review, NOW).before == before


@pytest.mark.parametrize(
    ("done", "last", "state", "notice"),
    [
        (
            "approve",
            Totals(2, 0, 1, 1),
            "waiting",
            "Approved 2 changes of the hold: 1 update, 1 delete. 1 change still waits.",
        ),
        ("reject", Totals(1, 1, 0, 0), "waiting", "Rejected 1 change of the hold: 1 new. 1 change still waits."),
        ("", Totals(1, 1, 0, 0), "waiting", None),
        ("nonsense", Totals(1, 1, 0, 0), "waiting", None),
        ("approve", None, "waiting", None),
        ("approve", Totals(1, 1, 0, 0), "approved", None),
    ],
)
def test_a_decision_on_a_part_is_told_once_it_is_made(done: str, last: Totals | None, state: str, notice: str | None):
    review = HoldReview(a_hold(state=state), None, NOW, None, 0, Totals(1, 1, 0, 0), last=last)

    assert hold_view(OPERATOR, review, NOW, done=done).notice == notice
