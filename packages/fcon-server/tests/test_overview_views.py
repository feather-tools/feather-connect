"""What the pages under Overview print, for what a page through the app rarely shows (dashboard-pages).

A box's colour, note and shortened name; a picture too big; a budget with no limit, or whose window
used nothing; a period that started a run, for late data too; and why a search shows nothing.
"""

from datetime import UTC, datetime
from uuid import UUID

import pytest

from fcon_server.budgets.limits import ListedBudget, WindowUse
from fcon_server.dashboard.attention import Attention
from fcon_server.dashboard.budgets import BudgetShown
from fcon_server.dashboard.in_code import OpenWork
from fcon_server.dashboard.picture import ROUTES, Box, Picture
from fcon_server.dashboard.search import LONGEST_SEARCH, Found, FoundName, FoundRecord
from fcon_server.events.periods import FlowPeriod, PeriodsPage
from fcon_server.overview_views import (
    LONGEST_LABEL,
    budgets_view,
    look_lines,
    picture_view,
    readiness_view,
    search_view,
)
from fcon_server.run_views import Who
from fcon_server.users.rights import Role

NOON = datetime(2026, 12, 7, 12, tzinfo=UTC)
OLIVE = Who("staging", "olive", Role.OPERATOR)
A_RUN = UUID(int=1)


def a_route(work: OpenWork, paused_until: datetime | None = None, *, is_on: bool = True) -> Box:
    return Box(ROUTES, "route", "shop.warehouse", is_on, paused_until, work)


@pytest.mark.parametrize(
    ("box", "style", "note"),
    [
        (a_route(OpenWork(failed=1), is_on=False), "is-off", "off, 1 failed"),
        (a_route(OpenWork(failed=1204, waiting=3)), "is-failed", "on, 1,204 failed, 3 waiting"),
        (a_route(OpenWork(held=2)), "is-busy", "on, 2 held"),
        (a_route(OpenWork(), NOON), "is-busy", "paused"),
        (a_route(OpenWork(waiting=1)), "is-plain", "on, 1 waiting"),
    ],
)
def test_a_box_is_coloured_and_noted_by_its_state_and_work(box: Box, style: str, note: str):
    shown = picture_view(OLIVE, Picture((box,), (), 1040, 80, ()), None).picture

    assert shown is not None
    assert (shown.boxes[0].style, shown.boxes[0].note) == (style, note)


@pytest.mark.parametrize(
    ("work", "note"),
    [
        (OpenWork(failed=3, set_aside=1), "on, 3 failed, 1 set aside"),
        (OpenWork(failed=3, set_aside=1, waiting=2), "on, 3 failed, and more"),
        (OpenWork(failed=3, held=2, set_aside=1, waiting=2), "on, 3 failed, 2 held, and more"),
    ],
)
def test_a_note_too_long_for_its_box_keeps_whole_parts_the_most_urgent_first(work: OpenWork, note: str):
    shown = picture_view(OLIVE, Picture((a_route(work),), (), 1040, 80, ()), None).picture

    assert shown is not None
    assert shown.boxes[0].note == note
    assert all(part in shown.rows[0].note for part in ("3 failed", "1 set aside"))


def test_a_long_name_is_cut_in_its_middle_and_whole_in_the_table():
    name = "acme-wholesale.orders-to-the-warehouse-in-the-north"

    shown = picture_view(OLIVE, Picture((Box(ROUTES, "route", name),), (), 1040, 80, ()), None).picture

    assert shown is not None
    assert (shown.boxes[0].label, shown.boxes[0].name) == ("acme-wholes…n-the-north", name)
    assert len(shown.boxes[0].label) == LONGEST_LABEL
    assert shown.rows[0].link.text == name


def test_a_picture_too_big_asks_for_a_flow():
    view = picture_view(OLIVE, Picture((), (), 1040, 0, ("shop.orders",), is_too_big=True), None)

    assert (view.picture, view.nothing) == (None, "There are too many boxes to draw at once. Choose a flow.")
    assert [each.text for each in view.flows] == ["All flows", "shop.orders"]


def a_budget(per_day: int | None, used: int) -> BudgetShown:
    windows = (WindowUse("day", used, datetime(2026, 12, 7, tzinfo=UTC)),)
    return BudgetShown(ListedBudget("shop-api", None, None, None, per_day, 20, True, windows), (), (), 0)


@pytest.mark.parametrize(
    ("budget", "limits", "used", "is_free_shown"),
    [
        (a_budget(None, 7), ("no limit",), "7 today", False),
        (a_budget(1000, 0), ("1,000 a day",), "0 of 1,000 today", False),
        (a_budget(1000, 1000), ("1,000 a day",), "1,000 of 1,000 today", True),
    ],
)
def test_a_budgets_use_and_when_its_calls_are_free_again(
    budget: BudgetShown, limits: tuple[str, ...], used: str, is_free_shown: bool
):
    [line] = budgets_view(OLIVE, [budget]).lines

    assert (line.limits, line.windows[0].used, line.windows[0].free_again != "") == (limits, used, is_free_shown)


def a_period(state: str, firing: int = 1, run_id: UUID | None = None) -> FlowPeriod:
    fired_at = None if run_id is None else NOON
    return FlowPeriod(UUID(int=2), "shop.report", NOON, "north", state, False, [], firing, run_id, fired_at)


def test_a_period_leads_to_the_run_it_started():
    periods = (a_period("waiting"), a_period("fired", run_id=A_RUN), a_period("late", 2, A_RUN))

    waiting, fired, late = readiness_view(OLIVE, PeriodsPage(periods, None, ("shop.report",)), None, "").lines

    assert (waiting.run, waiting.split, waiting.state) == (None, "north", "waiting")
    assert fired.run is not None and fired.run.href == f"/runs/{A_RUN}"
    assert late.state == "late, run again for late data"


@pytest.mark.parametrize(
    ("typed", "nothing"),
    [
        (" ", "Type part of a name, or a record's whole key."),
        ("o" * (LONGEST_SEARCH + 1), "Search for 200 characters at most."),
        ("gone", "Nothing you may open is named “gone”, and no record has exactly this key."),
    ],
)
def test_a_search_says_why_it_shows_nothing(typed: str, nothing: str):
    assert search_view(OLIVE, typed, Found()).nothing == nothing


def test_a_search_says_when_there_are_more_and_escapes_a_records_key():
    record = FoundRecord("shop.orders", "10/02&x", "", None, is_present=False)

    view = search_view(OLIVE, "10/02&x", Found((FoundName("route", "shop.a/b"),), (record,), is_cut=True))

    assert (view.nothing, view.more is None) == (None, False)
    assert (view.records[0].record.href, view.records[0].state) == (
        "/data/shop.orders/record?key=10%2F02%26x",
        "deleted",
    )
    assert view.names[0].name.href == "/routes/shop.a%2Fb"


@pytest.mark.parametrize(("may_decide", "href"), [(True, "/holds"), (False, "")])
def test_the_holds_waiting_lead_only_whom_may_decide_them(may_decide: bool, href: str):
    who = Who("staging", "olive", Role.OPERATOR, may_decide_holds=may_decide)

    held = next(each for each in look_lines(who, Attention(held=2)) if each.count == 2)

    assert held.what.href == href
