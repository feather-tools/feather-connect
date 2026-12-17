"""Tests of `fcon readiness <flow> [--json]` and `fcon readiness close` (events-and-readiness, design decision 8).

They act as `system:cli` in the tenant `default`, on a database of the test's own where a package
with the flow `shop-flows.report`, waiting for its orders by day and split by shop, is recorded.
Every refusal goes through the error helper, exit code 2.
"""

import json
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from fcon_cli.main import main
from fcon_server.store.clock import SystemClock
from fcon_server.store.migrate import upgrade

pytestmark = pytest.mark.database

REPORT = "shop-flows.report"
READY = {
    "datasets": [{"dataset": "shop-flows.orders", "route": None}],
    "period": "day",
    "time_zone": "UTC",
    "split": "shop",
    "quiet": None,
}


@pytest.fixture
def database(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    """An upgraded database of the test's own, named by FCON_DATABASE_URL, where the report is recorded."""
    upgrade(empty_database_url, SystemClock())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    package = {
        "package": "shop-flows",
        "version": "1.0",
        "flows": [
            {"name": REPORT, "dataset": "shop-flows.orders", "ready": READY},
            {"name": "shop-flows.daily", "dataset": "shop-flows.orders"},
        ],
        "datasets": [{"name": "shop-flows.orders", "key": ["order_id"]}],
        "routes": [],
    }
    Path("shop.json").write_text(json.dumps(package), encoding="utf-8")
    assert main(["catalog", "record", "shop.json"]) == 0
    yield empty_database_url


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = main(["readiness", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def close_shop_13(capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    return run(capsys, "close", REPORT, "2026-10-18", "--split", "13", "--reason", "shop closed for the holiday")


def test_a_flow_with_no_period_says_so(database: str, capsys: pytest.CaptureFixture[str]):
    assert run(capsys, REPORT) == (0, f"no periods of {REPORT} yet.\n", "")


def test_close_says_the_period_is_closed(database: str, capsys: pytest.CaptureFixture[str]):
    assert close_shop_13(capsys) == (0, f"closed the period 2026-10-18 of {REPORT} for split value 13.\n", "")


def test_closing_a_closed_period_says_it_was_closed_already(database: str, capsys: pytest.CaptureFixture[str]):
    close_shop_13(capsys)

    assert close_shop_13(capsys)[1] == f"the period 2026-10-18 of {REPORT} for split value 13 is closed already.\n"


def test_the_periods_print_as_json(database: str, capsys: pytest.CaptureFixture[str]):
    close_shop_13(capsys)

    code, out, _ = run(capsys, REPORT, "--json")

    period: dict[str, object] = {
        "starts_at": "2026-10-18T00:00:00+00:00",
        "split": "13",
        "state": "waiting",
        "closed": True,
        "waiting_for": [],
        "firing": 1,
    }
    assert (code, json.loads(out)) == (0, {"periods": [period]})


def test_the_periods_print_as_a_table(database: str, capsys: pytest.CaptureFixture[str]):
    close_shop_13(capsys)

    _, out, _ = run(capsys, REPORT)

    assert out.splitlines() == [
        "PERIOD                     SPLIT  STATE    CLOSED  FIRING  WAITING FOR",
        "2026-10-18T00:00:00+00:00  13     waiting  yes     1",
    ]


def test_a_close_is_audited_with_its_reason_by_the_command_line(database: str, capsys: pytest.CaptureFixture[str]):
    close_shop_13(capsys)

    with psycopg.connect(database) as connection:
        found = connection.execute(
            "SELECT created_by, reason FROM fcon.audit WHERE table_name = 'fcon.readiness_period'"
        ).fetchall()
    assert found == [("system:cli", "shop closed for the holiday")]


def test_a_close_needs_a_reason(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "close", REPORT, "2026-10-18", "--split", "13")

    assert (code, err.splitlines()[0]) == (2, "error: closing a period needs a reason.")


def test_a_flow_not_in_the_code_is_refused(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "shop-flows.nothing")

    assert (code, err.splitlines()[0]) == (2, "error: no flow, dataset or route is named shop-flows.nothing.")


def test_a_flow_that_does_not_wait_is_refused(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "shop-flows.daily")

    assert (code, err.splitlines()[0]) == (2, "error: the flow shop-flows.daily does not wait for its data.")


def test_a_close_of_no_period_of_the_flow_is_refused(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "close", REPORT, "2026-10-18", "--reason", "why")

    assert (code, err.splitlines()[0]) == (2, f"error: {REPORT} is split by shop: give the value to close.")


def test_the_readiness_command_takes_a_flow_or_close(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "close", REPORT)

    assert (code, err.splitlines()[0]) == (2, "error: give a flow, or close <flow> <period start>.")
