"""A test database upgraded for the tests' fixed clocks, imported by name (pytest's `pythonpath`).

`upgraded_for_tests`: upgrades a database by the real clock, as production does, then adds the audit log's months
from January 2026 up to the real one, which that upgrade no longer makes. A test whose clock says a month before
the real one then still finds a partition for its audit rows, however far the real date moves on. Production
upgrades and writes only by the real clock, so it needs none of this.

`free_the_scheduler`: ends the scheduler's lease, as its running out does, so a test's server takes the turn at
once although an earlier test's leader was frozen, broke off or was taken over (#257).
"""

from datetime import UTC, date, datetime

import psycopg
from psycopg import sql

from fcon_server.store.clock import SystemClock
from fcon_server.store.migrate import upgrade

FIXED_CLOCKS_FROM = date(2026, 1, 1)  # no test's fixed clock says an earlier month


def _next_month(month: date) -> date:
    """The first day of the month after `month`."""
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def upgraded_for_tests(url: str) -> None:
    """Upgrades the database at `url` by the real clock, then adds the audit log's months from January 2026 on."""
    upgrade(url, SystemClock())
    this_month = datetime.now(UTC).date().replace(day=1)
    month = FIXED_CLOCKS_FROM
    with psycopg.connect(url, autocommit=True) as connection:
        while month < this_month:
            connection.execute(
                sql.SQL("CREATE TABLE IF NOT EXISTS {} PARTITION OF fcon.audit FOR VALUES FROM ({}) TO ({})").format(
                    sql.Identifier("fcon", f"audit_{month:%Y_%m}"),
                    sql.Literal(f"{month.isoformat()} 00:00:00+00"),
                    sql.Literal(f"{_next_month(month).isoformat()} 00:00:00+00"),
                )
            )
            month = _next_month(month)


def free_the_scheduler(url: str) -> None:
    """Ends the scheduler's lease, as its running out does: the next server to try takes the turn."""
    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute("UPDATE fcon.scheduler_leader SET lease_ends_at = NULL")
