"""How the run pages say times, durations and task names (basic-dashboard)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from fcon_server.dashboard.runs import RunRow, TaskRow
from fcon_server.run_views import (
    ADMINISTRATION_TABS,
    Who,
    address,
    lasted,
    run_facts,
    run_line,
    sentence,
    shell,
    task_line,
    task_name,
    waiting_for,
    when,
)


def test_a_duration_is_said_in_hours_minutes_or_seconds() -> None:
    assert lasted(timedelta(hours=1, minutes=2, seconds=3)) == "1 h 2 min"
    assert lasted(timedelta(minutes=2, seconds=5)) == "2 min 5 s"
    assert lasted(timedelta(seconds=45)) == "45 s"
    assert lasted(timedelta(seconds=-3)) == "0 s"


def test_a_time_is_said_in_utc() -> None:
    assert when(datetime(2026, 12, 14, 9, 0, 12, tzinfo=UTC)) == "2026-12-14 09:00:12 UTC"


def test_a_task_is_named_by_its_kind_slice_and_route() -> None:
    assert task_name("plan", None, None) == "Plan"
    assert task_name("read", "2026-12-14", None) == "Read 2026-12-14"
    assert task_name("deliver", "2026-12-14", "shop.warehouse") == "Deliver to shop.warehouse, 2026-12-14"
    assert task_name("deliver", None, "shop.warehouse") == "Deliver to shop.warehouse"


def test_an_address_leaves_out_empty_fields() -> None:
    assert address("/runs", (("flow", ""), ("state", "failed"))) == "/runs?state=failed"
    assert address("/runs", (("flow", ""),)) == "/runs"


def test_a_running_run_s_duration_says_it_is_not_over() -> None:
    started = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)

    def row(state: str) -> RunRow:
        return RunRow(uuid4(), "orders", started, started + timedelta(minutes=1), "schedule", state, None, 0, 0, 1)

    now = started + timedelta(minutes=3)
    assert run_line(row("running"), now).took == "3 min 0 s so far"
    assert run_line(row("succeeded"), now).took == "1 min 0 s"


def a_comparison(started_by: str = "schedule") -> RunRow:
    started = datetime(2026, 12, 28, 2, 0, tzinfo=UTC)
    return RunRow(uuid4(), "orders", started, started, started_by, "running", None, 0, 0, 1, is_comparison=True)


def test_a_comparison_run_is_marked_so_in_the_runs_list() -> None:
    assert run_line(a_comparison(), a_comparison().started_at).started_by == "the schedule, a full comparison"


def test_a_comparison_queued_by_hand_is_marked_so_too() -> None:
    assert run_line(a_comparison("hand"), a_comparison().started_at).started_by == "hand, a full comparison"


def test_a_comparison_run_says_so_on_its_page() -> None:
    facts = {fact.name: fact.value for fact in run_facts(a_comparison(), a_comparison().started_at)}

    assert facts["Started by"] == "the schedule, a full comparison"


def a_task(state: str, budget: str | None = None, until: datetime | None = None) -> TaskRow:
    return TaskRow(uuid4(), uuid4(), "read", state, None, None, None, 1, None, None, 1, budget, until)


def test_a_task_waiting_for_a_budget_says_which_and_until_when() -> None:
    task = a_task("waiting", "shop-api", datetime(2026, 12, 21, 14, 5, tzinfo=UTC))

    assert waiting_for(task) == "waiting for budget shop-api until 2026-12-21 14:05:00 UTC"


def test_a_task_waiting_for_anything_else_says_nothing_more() -> None:
    assert waiting_for(a_task("waiting", until=datetime(2026, 12, 21, 14, 5, tzinfo=UTC))) is None
    assert waiting_for(a_task("queued", until=datetime(2026, 12, 21, 14, 5, tzinfo=UTC))) is None


def test_a_runs_page_says_what_a_task_waits_for() -> None:
    task = a_task("waiting", "shop-api", datetime(2026, 12, 21, 14, 5, tzinfo=UTC))

    assert task_line(task, uuid4()).waiting == "waiting for budget shop-api until 2026-12-21 14:05:00 UTC"


def test_the_shell_warns_when_package_hosts_run_unisolated_and_only_then() -> None:
    warned = shell(Who("staging", "ann", "operator", unisolated=True), current="/", heading="Overview", path="/")
    quiet = shell(Who("staging", "ann", "operator"), current="/", heading="Overview", path="/")

    assert warned.warning == "Package code is not isolated: it can read the worker's database password."
    assert quiet.warning is None


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("the run is over", "The run is over."),
        ("shop-flows.orders waits for stock.", "shop-flows.orders waits for stock."),
    ],
    ids=["words", "a-name"],
)
def test_a_refusal_reads_as_a_sentence_and_keeps_a_name_as_it_is(text: str, said: str):
    assert sentence(text) == said


def test_the_tabs_beside_a_page_mark_it() -> None:
    """The page's own address is the one marked; a page with none has no tabs."""
    who = Who("staging", "ann", "administrator")
    users = shell(who, current="/users", heading="API tokens", path="/tokens", tabs=ADMINISTRATION_TABS)

    assert [(tab.text, tab.is_current) for tab in users.tabs] == [
        ("Users", False),
        ("API tokens", True),
        ("Audit log", False),
        ("Registry", False),
    ]
    assert shell(who, current="/runs", heading="Runs", path="/runs").tabs == ()
