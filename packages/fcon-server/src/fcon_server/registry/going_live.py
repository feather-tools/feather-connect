"""A worker's writes on a switch in progress (package-switch, design decisions 1, 3 and 4; #64 rounds 1 and 2).

`take_live` is called by the first worker whose host of the target has started: in one
transaction, at the state row's version it read, the target becomes the switched-on version and
the switch ends; the catalog's entries move to the target (`fcon_server.catalog.recording`), the
unstarted tasks of each flow it no longer has are cancelled (`fcon_server.engine.operators`), but
for its deliver tasks, which go on with the target or end with their deliveries
(`fcon_server.delivery.left_behind`), and it is marked as having served. A worker that lost the race finds the row changed and carries on.
`count_failed_start` counts a start that failed, from any worker, with its error; the tenth marks
the switch failed, and the version before it stays on. A target the catalog refuses as its entries
move (a webhook secret another package's dataset in the code names, `SharedWebhookSecretError`; a
pushed dataset's `fetch` taken away since the switch-on check, `FetchTakenAwayError`) fails the switch at once, with why, since another try would be refused the same. Both write as the
worker (`system:worker`), audited; neither is a person's edit, so neither is refused for a reason.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fcon_server.catalog.fetch_kept import FetchTakenAwayError
from fcon_server.catalog.recording import SharedWebhookSecretError, move_entries
from fcon_server.delivery.left_behind import Settled, settle_dropped_flows
from fcon_server.engine.operators import cancel_task
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.tables import PACKAGE_STATE, PUBLISHED_VERSION
from fcon_server.store.transaction import Store, Transaction

log = logging.getLogger("fcon.worker")

MOST_FAILED_STARTS = 10  # #64 round 1: the switch fails after 10 failed starts in total
LONGEST_ERROR = 500  # characters of a failed start's error kept on the state row
_TRIES = 3  # reads again when a failed start's count lost a race with another worker's


@dataclass(frozen=True)
class _State:
    """A package's state row as a worker reads it, without a lock."""

    id: UUID
    target_version_id: UUID | None
    state: str
    failed_starts: int
    row_version: int


@dataclass(frozen=True)
class _Target:
    """The target version: its package, number, catalog version and whether it has served."""

    package: str
    version: str
    kept_id: UUID
    first_served_at: datetime | None
    row_version: int


@dataclass(frozen=True)
class _Task:
    """An unstarted plan, read or seal task, as cancelling it reads it."""

    id: UUID
    row_version: int


_STATE = """
    SELECT id, target_version_id, state, failed_starts, row_version FROM fcon.package_state
    WHERE tenant_id = %(tenant_id)s AND package_id = %(package_id)s
"""
_TARGET = """
    SELECT package.name AS package, version.version, kept.id AS kept_id, version.first_served_at, version.row_version
    FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    JOIN fcon.package_version AS kept
        ON kept.tenant_id = version.tenant_id AND kept.package = package.name AND kept.version = version.version
    WHERE version.tenant_id = %(tenant_id)s AND package.tenant_id = %(tenant_id)s AND kept.tenant_id = %(tenant_id)s
        AND version.id = %(id)s
    FOR UPDATE OF version
"""
_UNSTARTED = """
    SELECT id, row_version FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND flow_id = ANY(%(flows)s::uuid[]) AND kind <> 'deliver'
        AND state IN ('queued', 'waiting')
    ORDER BY id
"""
# One of them read again just before it is cancelled, if still unstarted: cancelling another may
# have ended its run, and a run that ends wakes the next one's plan, a new row version (#160
# review, finding 12); a worker may have claimed it since, and started work is left to finish.
_STILL_UNSTARTED = """
    SELECT id, row_version FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state IN ('queued', 'waiting')
"""


def _switching_to(tx: Transaction, package_id: UUID, version_id: UUID) -> _State | None:
    """The package's state row, when it is switching to `version_id`; None otherwise."""
    state = tx.fetch_one(_State, _STATE, {"package_id": package_id})
    return state if state is not None and state.state == "switching" and state.target_version_id == version_id else None


def _went_live(tx: Transaction, state: _State, version_id: UUID) -> tuple[_Target, Settled]:
    """In `tx`: the state row at its version read, the catalog moved, dropped flows' work settled, the version served."""
    target = tx.fetch_one(_Target, _TARGET, {"id": version_id})  # the version locked first, as a switch locks it
    assert target is not None  # noqa: S101 - a switch's target is installed, so its definitions are kept
    values = {"live_version_id": version_id, "target_version_id": None, "state": "none", "started_at": None}
    tx.update(PACKAGE_STATE, {"id": state.id}, values | {"failed_starts": 0, "last_error": None}, state.row_version)
    moved = move_entries(tx, target.package, target.kept_id)
    settled = settle_dropped_flows(tx, moved.dropped_flows)
    for found in tx.fetch_all(_Task, _UNSTARTED, {"flows": list(moved.dropped_flows)}):
        for task in tx.fetch_all(_Task, _STILL_UNSTARTED, {"id": found.id}):  # none, or the task as it is now
            cancel_task(tx, task.id, task.row_version)
    if target.first_served_at is None:
        tx.update(PUBLISHED_VERSION, {"id": version_id}, {"first_served_at": tx.now()}, target.row_version)
    return target, settled


def take_live(store: Store, context: Context, package_id: UUID, version_id: UUID) -> bool:
    """Makes `version_id` the package's switched-on version, if it is still the switch's target; whether it did.

    Run in the package's tenant (`context`) by a worker whose host of the version has started.
    False when the switch was taken live, cancelled or replaced meanwhile, by a person or another
    worker: nothing is written then. False too when the catalog refuses the target: the switch is
    then marked failed, with why, and the version before it stays on.
    """
    try:
        with store.transaction(context) as tx:
            state = _switching_to(tx, package_id, version_id)
            if state is None:
                return False
            target, settled = _went_live(tx, state, version_id)
    except ChangedBySomeoneElseError:
        return False
    except (SharedWebhookSecretError, FetchTakenAwayError) as err:
        error = f"the switch could not be taken live: {err}"
        _count(store, context, package_id, version_id, error, fails=True)
        log.warning("tenant %s: %s", context.tenant_id, error)
        return False
    log.info("tenant %s: %s %s is switched on", context.tenant_id, target.package, target.version)
    if settled.moved or settled.ended:
        log.info(
            "tenant %s: of the flows %s %s no longer has, %d deliveries go on with it, %d ended with their route",
            context.tenant_id,
            target.package,
            target.version,
            settled.moved,
            settled.ended,
        )
    return True


def _counted(tx: Transaction, state: _State, error: str, *, fails: bool) -> int:
    """Counts one failed start on the state row at its version read, failing the switch at the tenth, or now if `fails`; the count."""
    count = state.failed_starts + 1
    values: dict[str, object] = {"failed_starts": count, "last_error": error[:LONGEST_ERROR]}
    if fails or count >= MOST_FAILED_STARTS:
        values["state"] = "failed"
    tx.update(PACKAGE_STATE, {"id": state.id}, values, state.row_version)
    return count


def _count(  # noqa: PLR0913  # the store, the tenant, the switch's package and target, its error, and whether it ends it
    store: Store, context: Context, package_id: UUID, version_id: UUID, error: str, *, fails: bool
) -> int | None:
    """Counts a failed start of the switch to `version_id`, failing it now if `fails`; the count, or None when it is no longer switching.

    A count that lost a race with another worker's write is read and tried again, up to `_TRIES` times.
    """
    for _ in range(_TRIES):
        try:
            with store.transaction(context) as tx:
                state = _switching_to(tx, package_id, version_id)
                return None if state is None else _counted(tx, state, error, fails=fails)
        except ChangedBySomeoneElseError:
            continue
    return None


def count_failed_start(store: Store, context: Context, package_id: UUID, version_id: UUID, error: str) -> int | None:
    """Counts a failed start of the switch to `version_id`, with its error; the count, or None when it is no longer switching.

    A count that lost a race with another worker's write is read and tried again, up to `_TRIES` times.
    """
    return _count(store, context, package_id, version_id, error, fails=False)
