"""The run actions of the dashboard's run pages (run-actions, design decision 1): Run now and Cancel run.

Run now starts a run by hand of a flow in the code, a full read with the settings in force: the
engine's run by hand (`add_run`, `started_by = hand`, a start key of its own, audited) with its
plan task at the flow's package version in the catalog, as the scheduler adds one. A flow over a
table of slices (#94) gets a run per row, as a scheduled start does. A run of the flow (and
slice) still queued or running is never cancelled or skipped for it: the new run's plan waits
behind it, in the overlap queue. The flow's catalog row is locked first, for the transaction, so
two presses at once decide one after the other and the second sees the first's run. Cancel cancels a run at the row version the page read
(`cancel_run`). Each needs the operator's right, and a reason in a protected environment
(`require_a_reason`), which its audit record keeps. Retry is `fcon_server.api.runs.retry`, the
service `fcon retry` calls.
"""

from dataclasses import dataclass
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_server.api.environment import Environment, require_a_reason
from fcon_server.engine.runs import NewRun, add_run, cancel_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.errors import AlreadyExistsError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CATALOG_ENTRY, RUN
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require


class NoSuchFlowError(Exception):
    """Run now named a flow the code does not declare."""

    def __init__(self, flow: str) -> None:
        super().__init__(f"no flow {flow} is in the code: pick one from the runs' list of flows")


@dataclass(frozen=True)
class _Flow:
    """A flow in the code: its id, its package version in the catalog, and its table's rows' values, if any."""

    id: UUID
    package_version: str
    slices: list[dict[str, str]] | None


# The flow's rows, when its definition has a table of slices: each row's values, in the table's order.
_FLOW = """
    SELECT flow.id, version.version AS package_version,
        (SELECT jsonb_agg(row_.value -> 'values' ORDER BY row_.ordinality)
            FROM jsonb_array_elements(
                CASE WHEN jsonb_typeof(code.definition -> 'slices') = 'array' THEN code.definition -> 'slices' END
            ) WITH ORDINALITY AS row_ (value, ordinality)) AS slices
    FROM fcon.catalog_entry AS flow
    JOIN fcon.package_version AS version
        ON version.tenant_id = %(tenant_id)s AND version.id = flow.package_version_id
    LEFT JOIN fcon.catalog_definition AS code
        ON code.tenant_id = %(tenant_id)s AND code.package_version_id = flow.package_version_id
            AND code.entry_id = flow.id
    WHERE flow.tenant_id = %(tenant_id)s AND flow.kind = 'flow' AND flow.is_in_code AND flow.name = %(flow)s
"""


# Held until the transaction ends: two Run nows of one flow decide in turn (convention 13).
_LOCK_FLOW = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR UPDATE"


@dataclass(frozen=True)
class _Found:
    """A row a query found."""

    found: int


# A run of the flow and slice still queued or running; a day's run waits for its close, so never
# counts, and a comparison's neither: a run by hand is a poll, counted apart (several-triggers, decision 2).
_GOING = """
    SELECT 1 AS found FROM fcon.run
    WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s AND state IN ('queued', 'running')
        AND started_by <> 'day' AND NOT is_comparison AND coalesce(slice, '{}'::jsonb) = %(slice)s
    LIMIT 1
"""


def _start(tx: Transaction, flow: _Flow, slice_: dict[str, str] | None) -> UUID:
    """Adds a run by hand of the flow (of one row, given its slice) and its plan task; gives the run's id."""
    going = tx.fetch_one(_Found, _GOING, {"flow_id": flow.id, "slice": Jsonb(slice_ or {})})
    run_id = add_run(tx, NewRun(flow.id, "hand", start_key=str(new_id()), slice=slice_))
    if run_id is None:  # pragma: no cover - a start key of its own is never found there already
        raise AlreadyExistsError
    waiting = "predecessor" if going else None
    add_task(tx, NewTask("plan", flow.id, flow.package_version, run_id=run_id, waiting_reason=waiting))
    return run_id


def run_now(store: Store, caller: Caller, environment: Environment, flow: str) -> tuple[UUID, ...]:
    """Starts a run by hand of the flow named `flow`, one per row of its table of slices; gives the runs' ids.

    Raises `NotAllowedError` below an operator, `NoSuchFlowError` for a flow the code does not
    declare, and `NeedsAReasonError` in a protected environment when the caller gives no reason.
    """
    require(store, caller, Action.RUN_FLOWS)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_one(_Flow, _FLOW, {"flow": flow})
    if found is None:
        raise NoSuchFlowError(flow)
    require_a_reason(store, caller, environment, (CATALOG_ENTRY, str(found.id)))
    with store.transaction(caller.context) as tx:
        tx.execute(_LOCK_FLOW, {"id": found.id})
        return tuple(_start(tx, found, slice_) for slice_ in found.slices or [None])


def cancel(store: Store, caller: Caller, environment: Environment, run_id: UUID, row_version: int) -> None:
    """Cancels the run `run_id` at `row_version`, with its plan, read and seal tasks.

    Raises `NotAllowedError` below an operator, `NeedsAReasonError` in a protected environment
    when the caller gives no reason, and the engine's refusals: `NotFoundError`,
    `ChangedBySomeoneElseError` when the run is no longer at `row_version`, `StateMoveError` for
    a run that has ended or a day's run.
    """
    require(store, caller, Action.RUN_FLOWS)
    require_a_reason(store, caller, environment, (RUN, str(run_id)))
    with store.transaction(caller.context) as tx:
        cancel_run(tx, run_id, row_version)
