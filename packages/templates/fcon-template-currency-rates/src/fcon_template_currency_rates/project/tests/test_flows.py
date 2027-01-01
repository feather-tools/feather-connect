"""The tests of the currency rates flow, with a stand-in for the rates API on this machine: `fcon test` runs them.

The stand-in answers `/v2/rates` in the shape Frankfurter documents, with made-up rates. The
database is a memory destination, keeping each key's latest row as the Postgres package's `upsert` does.
"""

import json
import threading
from collections.abc import Generator
from datetime import date, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from urllib.parse import parse_qs, urlsplit

import pytest
from currency_rates.flows import FIRST_DAY, RATES_TO_TABLE, rates, rates_to_postgres

import fcon_sdk as fc
from fcon_sdk.boundary.signing_in import OpenSide
from fcon_sdk.engine import EngineSettings, MemoryEngine, RunResult
from fcon_sdk.testing import MemoryDestination


class RatesApi(ThreadingHTTPServer):
    """The stand-in: the rupee rates it holds by day, and the query of each call it was sent."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Answers)
        self.rupees = {"2026-12-29": 85.4, "2026-12-30": 85.52}
        self.status = 200
        self.asked: list[dict[str, list[str]]] = []


class _Answers(BaseHTTPRequestHandler):
    """Answers each call from the stand-in's rates."""

    def do_GET(self) -> None:
        """The rates from the day asked for on, as a JSON list; the stand-in's own status when it is not 200."""
        api = cast(RatesApi, self.server)
        address = urlsplit(self.path)
        query = parse_qs(address.query)
        api.asked.append(query)
        rates = [
            {"date": day, "base": "USD", "quote": "INR", "rate": rate}
            for day, rate in api.rupees.items()
            if day >= query["from"][0]
        ]
        body = json.dumps(rates if api.status == 200 else {"status": api.status}).encode()
        self.send_response(api.status if address.path == "/v2/rates" else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Prints nothing."""


@pytest.fixture
def api() -> Generator[RatesApi]:
    """The stand-in, answering until the test ends."""
    with RatesApi() as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def engine(api: RatesApi) -> MemoryEngine:
    """An engine whose connection to the rates API is set to the stand-in, with no sign-in."""
    address = f"http://127.0.0.1:{api.server_address[1]}"
    return MemoryEngine(
        settings=EngineSettings(values={"rates": {"base_url": address}}, sign_ins={"rates": OpenSide(origin=address)})
    )


def run_once(engine: MemoryEngine) -> RunResult:
    """One run of the flow, into a memory destination."""
    return engine.run(rates_to_postgres, destinations={RATES_TO_TABLE: MemoryDestination(RATES_TO_TABLE)})


def days_sent(result: RunResult) -> list[object]:
    """The day of each rate the run sent the table."""
    return [change.record and change.record["rate_date"] for change in result.received(RATES_TO_TABLE)]


def test_a_rate_reaches_the_table_with_its_day_a_date_and_its_rate_exact(engine: MemoryEngine) -> None:
    assert run_once(engine).received(RATES_TO_TABLE)[0].record == {
        "rate_id": "USD-INR-2026-12-29",
        "rate_date": date(2026, 12, 29),
        "base": "USD",
        "quote": "INR",
        "rate": Decimal("85.4"),
    }


def test_the_first_read_asks_from_the_first_day_and_the_next_from_the_newest_it_saw(
    engine: MemoryEngine, api: RatesApi
) -> None:
    run_once(engine)
    run_once(engine)
    assert [each["from"] for each in api.asked] == [[FIRST_DAY], ["2026-12-30"]]


def test_on_the_hub_each_read_starts_7_days_earlier_still() -> None:
    assert rates.change == fc.Cursor(
        "date", overlap=timedelta(days=7)
    )  # the hub goes back by it; the test's engine doesn't


def test_a_rate_that_did_not_change_is_not_sent_again(engine: MemoryEngine) -> None:
    run_once(engine)
    result = run_once(engine)
    assert (result.counts.read, result.counts.unchanged, days_sent(result)) == (1, 1, [])


def test_a_new_day_and_a_corrected_rate_are_both_sent(engine: MemoryEngine, api: RatesApi) -> None:
    run_once(engine)
    api.rupees |= {"2026-12-30": 85.53, "2026-12-31": 85.6}
    result = run_once(engine)
    assert (result.counts.added, result.counts.changed) == (1, 1)
    assert days_sent(result) == [date(2026, 12, 30), date(2026, 12, 31)]


def test_an_answer_that_is_an_error_sends_nothing_and_the_next_run_goes_on(engine: MemoryEngine, api: RatesApi) -> None:
    run_once(engine)
    api.rupees["2026-12-31"] = 85.6
    api.status = 422
    assert days_sent(run_once(engine)) == []
    api.status = 200
    assert days_sent(run_once(engine)) == [date(2026, 12, 31)]


def test_the_flow_runs_every_6_hours_unless_an_operator_says_otherwise() -> None:
    assert rates_to_postgres.schedule == "every 6h"
