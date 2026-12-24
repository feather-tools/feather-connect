"""What the Holds pages say in the cases a delivered hold seldom meets: no route or slice, a whole delivery, many records."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from fcon_server.dashboard.hold_review import HoldReview
from fcon_server.delivery.deciding import Covered
from fcon_server.delivery.hold_changes import Totals
from fcon_server.delivery.holds import HoldShown
from fcon_server.delivery.parts import Part
from fcon_server.hold_views import Asking, ConfirmView, confirm_view, hold_view
from fcon_server.run_views import Who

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
