"""A test database upgraded for the tests' fixed clocks, imported by name (pytest's `pythonpath`).

`upgraded_for_tests`: upgrades a database by the real clock, as production does, then by fixed clocks from the
tests' earliest, so the audit log's months run unbroken from January 2026 to 24 past today's. A test whose clock
says a month before the real one then still finds a partition for its rows, however far the real date moves on.
Production upgrades and writes only by the real clock, so it needs none of this.
"""

from datetime import UTC, datetime

from fcon_server.store.clock import FixedClock, SystemClock
from fcon_server.store.migrate import MONTHS_AHEAD, upgrade

FIXED_CLOCKS_FROM = datetime(2026, 1, 1, tzinfo=UTC)  # no test's fixed clock says an earlier month


def upgraded_for_tests(url: str) -> None:
    """Upgrades the database at `url` by the real clock, then by fixed clocks from the tests' earliest, MONTHS_AHEAD apart."""
    upgrade(url, SystemClock())
    at, now = FIXED_CLOCKS_FROM, datetime.now(UTC)
    while at < now:
        upgrade(url, FixedClock(at))
        at = at.replace(year=at.year + MONTHS_AHEAD // 12)
