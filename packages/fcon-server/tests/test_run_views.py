"""How the run pages say times, durations and task names (basic-dashboard)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from fcon_server.dashboard.runs import RunRow
from fcon_server.run_views import Who, address, lasted, run_line, sentence, shell, task_name, when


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
