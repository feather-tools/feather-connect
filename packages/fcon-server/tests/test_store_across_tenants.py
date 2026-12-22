"""The store's one way across tenants (engine-core design decision 2, ADR 0030).

`tx.fetch_across_tenants` runs only the engine's claim and the sweeper's scans, named; any other
statement is refused, so no other code reads across tenants through it. Each of the sweeper's
scans reads a partial index of its own rows, not every task or run.
"""

from datetime import UTC, datetime

import psycopg
import pytest

from fcon_server.store.across_tenants import STATEMENTS, AcrossTenants
from fcon_server.store.context import Context
from fcon_server.store.errors import UnscopedQueryError
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database


class TenantId:
    tenant_id: str


@pytest.mark.parametrize(
    "statement",
    ["SELECT tenant_id FROM fcon.user", "DELETE FROM fcon.task", "", "Claim"],
    ids=repr,
)
def test_a_statement_other_than_the_engines_claim_and_scans_is_refused(store: Store, tenant: Context, statement: str):
    with store.transaction(tenant) as tx, pytest.raises(UnscopedQueryError):
        tx.fetch_across_tenants(TenantId, statement)  # pyright: ignore[reportArgumentType]


# The partial index each scan reads (review round 1): only the rows its predicate keeps, so a scan
# costs what there is to sweep, not every task or run ever made.
SCAN_INDEXES: dict[AcrossTenants, str] = {
    "expired_leases": "task_claimed",
    "missed_task_wakes": "task_waiting_for_predecessor",
    "missed_run_wakes": "task_waiting_for_predecessor",
    "ended_day_runs": "run_day_running",
    "due_budget_waits": "task_waiting_for_budget",
    "incomplete_versions": "published_version_incomplete",
    "incomplete_files": "stored_file_incomplete",
    "answered_installs": "install_request_open",
}


@pytest.mark.parametrize(("statement", "index"), SCAN_INDEXES.items())
def test_each_sweeper_scan_reads_its_partial_index(database_url: str, statement: AcrossTenants, index: str):
    """Sequential scans off: the test database is too small for the planner to choose an index on its own."""
    with psycopg.connect(database_url) as connection:
        connection.execute("SET enable_seqscan = off")
        plan = connection.execute("EXPLAIN " + STATEMENTS[statement], {"now": datetime.now(UTC)}).fetchall()

    assert index in " ".join(str(line) for (line,) in plan)
