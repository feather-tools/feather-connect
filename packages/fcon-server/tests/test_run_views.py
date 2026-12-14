"""How the run pages say times, durations and task names (basic-dashboard)."""

from datetime import UTC, datetime, timedelta

from fcon_server.run_views import address, lasted, task_name, when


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
