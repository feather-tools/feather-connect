"""What needs a look, for the overview (R7.1; dashboard-pages): failed deliveries, records set aside, holds and flows that wait.

Counted now, whatever made them and whenever.
"""

from dataclasses import dataclass

from fcon_server.dashboard.in_code import OpenWork, open_work
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require


@dataclass(frozen=True)
class Attention:
    """How many deliveries failed, records are set aside, holds wait for a person, and flows wait for their data."""

    failed: int = 0
    set_aside: int = 0
    held: int = 0
    flows_waiting: int = 0


@dataclass(frozen=True)
class _Count:
    """A count."""

    count: int


# The flows with a period that waits for its data.
_FLOWS_WAITING = """
    SELECT count(DISTINCT p.flow_id) AS count
    FROM fcon.readiness_period p
    JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = p.flow_id
    WHERE p.tenant_id = %(tenant_id)s AND p.state = 'waiting' AND e.is_in_code
"""


def attention(store: Store, caller: Caller) -> Attention:
    """What needs a look now, for anyone who may see the overview."""
    require(store, caller, Action.SEE_OVERVIEW)
    with store.transaction(caller.context) as tx:
        work = OpenWork()
        for each in open_work(tx).values():
            work = work.plus(each)
        waiting = tx.fetch_one(_Count, _FLOWS_WAITING)
    return Attention(work.failed, work.set_aside, work.held, waiting.count if waiting else 0)
