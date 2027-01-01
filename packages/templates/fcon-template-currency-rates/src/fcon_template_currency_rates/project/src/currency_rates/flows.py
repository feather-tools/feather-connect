"""Currency rates: daily rates from a public web API, each kept in a Postgres table.

One flow, `rates-to-postgres`, every 6 hours unless an operator sets another, reads the dataset
`rates`: what one unit of `BASE` is worth in each currency of `QUOTES`, for each day since
`FIRST_DAY`. The first read asks for all of them, and each later one only from 7 days before the
newest day it saw, so a rate corrected after its day is still found. It writes each rate into the
table `currency_rate` by its `rate_id`, through the route `rates-to-table`, which makes the day a date
and the rate an exact number (`rate_row`).

The connections are "rates-api" (read; Frankfurter, https://api.frankfurter.dev, with no sign-in) and
"rates-db" (write; a Postgres database): an operator sets their values on the hub. To follow other
currencies, change `BASE`, `QUOTES` or `FIRST_DAY`: the next read then asks for everything again.
"""

from collections.abc import Mapping
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import fcon_connector_http as http
import fcon_sdk as fc
from fcon_connector_postgres import package as postgres

RATES_CONNECTION, DATABASE_CONNECTION = "rates-api", "rates-db"
BASE = "USD"
QUOTES = ("INR", "EUR", "GBP", "AED", "JPY")
FIRST_DAY = "2026-12-01"
LOOK_BACK = timedelta(days=7)  # each read starts again this long before the newest day it saw
SCHEDULE = "every 6h"  # the code's default: an operator changes it, and clears it back, in the catalog
RATES_TO_TABLE = "rates-to-table"


def rates_in(answer: http.Answer) -> list[dict[str, object]]:
    """The API's rates since `FIRST_DAY`, each with a `rate_id` such as "USD-INR-2026-12-30".

    None of the API's own fields names a rate. A later read goes back a week, which may be before `FIRST_DAY`.
    """
    return [
        {**rate, "rate_id": f"{rate['base']}-{rate['quote']}-{rate['date']}"}
        for rate in answer.body
        if rate["date"] >= FIRST_DAY
    ]


rates = fc.Dataset(
    "rates",
    source=http.package.stream(
        "records",
        connection=RATES_CONNECTION,
        path="/v2/rates",
        params={"base": BASE, "quotes": ",".join(QUOTES), "from": FIRST_DAY},
        records=rates_in,
        key="rate_id",
        changed=http.ChangedSince("from", field="date"),  # takes the place of the first day, once a read has ended
        overlap=LOOK_BACK,
    ),
)

rates_to_table = fc.Route(
    postgres.operation("upsert", connection=DATABASE_CONNECTION, table="currency_rate", key="rate_id"),
    name=RATES_TO_TABLE,
)

rates_to_postgres = fc.Flow("rates-to-postgres", rates, to=[rates_to_table], schedule=SCHEDULE)


def rate_row(rate: Mapping[str, object]) -> dict[str, object]:
    """The API's rate as a row of the table `currency_rate`: its day a date, its rate an exact number."""
    return {
        "rate_id": rate["rate_id"],
        "rate_date": date.fromisoformat(str(rate["date"])),
        "base": rate["base"],
        "quote": rate["quote"],
        "rate": Decimal(str(rate["rate"])),
    }


@rates_to_table.transform
def _send_row(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """The rate as the table's row; a delete as it is."""
    if change.record is None:
        return change
    return replace(change, record=rate_row(change.record))
