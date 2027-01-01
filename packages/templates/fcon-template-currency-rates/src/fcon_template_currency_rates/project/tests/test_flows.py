"""The tests of the currency rates flow, with made-up rates and the flow library's test kit: `fcon test` runs them.

The answers are shaped as Frankfurter documents them; the API itself is never called. A memory source
gives what the flow makes of an answer, and the database is a memory destination, keeping each key's
latest row as the Postgres package's `upsert` does.
"""

from datetime import date, timedelta
from decimal import Decimal

from currency_rates.flows import FIRST_DAY, RATES_TO_TABLE, rates, rates_in, rates_to_postgres

import fcon_connector_http as http
import fcon_sdk as fc
from fcon_sdk.engine import MemoryEngine
from fcon_sdk.testing import MemoryDestination, MemorySource, RunResult


def rupees(day: str, rate: float) -> dict[str, object]:
    """What 1 dollar is worth in rupees on a day, as the flow makes it of the API's answer."""
    answer = http.Answer(200, {}, [{"date": day, "base": "USD", "quote": "INR", "rate": rate}])
    return rates_in(answer)[0]


def two_days() -> MemorySource:
    """The rates of 29 and 30 December."""
    return MemorySource([rupees("2026-12-29", 85.4), rupees("2026-12-30", 85.52)], key="rate_id", cursor="date")


def run_once(engine: MemoryEngine, source: MemorySource) -> RunResult:
    """One run of the flow, from the memory source into a memory destination."""
    table = {RATES_TO_TABLE: MemoryDestination(RATES_TO_TABLE)}
    return engine.run(rates_to_postgres, sources={"rates": source}, destinations=table)


def days_sent(result: RunResult) -> list[object]:
    """The day of each rate the run sent the table."""
    return [change.record and change.record["rate_date"] for change in result.received(RATES_TO_TABLE)]


def test_a_rate_is_named_by_its_two_currencies_and_its_day() -> None:
    assert rupees("2026-12-29", 85.4)["rate_id"] == "USD-INR-2026-12-29"


def test_a_day_before_the_first_is_left_out_as_a_read_goes_back_a_week() -> None:
    day_before = (date.fromisoformat(FIRST_DAY) - timedelta(days=1)).isoformat()
    body = [{"date": each, "base": "USD", "quote": "INR", "rate": 85.4} for each in (day_before, FIRST_DAY)]
    assert [each["date"] for each in rates_in(http.Answer(200, {}, body))] == [FIRST_DAY]


def test_a_rate_reaches_the_table_with_its_day_a_date_and_its_rate_exact(fcon_engine: MemoryEngine) -> None:
    assert run_once(fcon_engine, two_days()).received(RATES_TO_TABLE)[0].record == {
        "rate_id": "USD-INR-2026-12-29",
        "rate_date": date(2026, 12, 29),
        "base": "USD",
        "quote": "INR",
        "rate": Decimal("85.4"),
    }


def test_rates_that_did_not_change_are_not_sent_again(fcon_engine: MemoryEngine) -> None:
    source = two_days()
    run_once(fcon_engine, source)
    assert days_sent(run_once(fcon_engine, source)) == []


def test_a_new_day_and_a_corrected_rate_are_sent(fcon_engine: MemoryEngine) -> None:
    source = two_days()
    run_once(fcon_engine, source)
    source.put(rupees("2026-12-30", 85.53))
    source.put(rupees("2026-12-31", 85.6))
    result = run_once(fcon_engine, source)
    assert (result.counts.added, result.counts.changed) == (1, 1)
    assert days_sent(result) == [date(2026, 12, 30), date(2026, 12, 31)]


def test_each_read_on_the_hub_goes_back_a_week_to_find_corrected_rates() -> None:
    assert rates.change == fc.Cursor("date", overlap=timedelta(days=7))


def test_the_flow_runs_every_6_hours_unless_an_operator_says_otherwise() -> None:
    assert rates_to_postgres.schedule == "every 6h"
