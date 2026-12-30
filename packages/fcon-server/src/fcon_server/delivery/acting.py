"""An operator's moves of a set-aside record from its route's page: sent again, or dismissed (dashboard-pages, decision 8).

Each takes the caller, checks `ACT_ON_SET_ASIDE` and then makes the command line's own move
(`fcon_server.delivery.resending`), once: at the row version the page read, and writing nothing
for a second press, when the record is already being sent again or already dismissed. Dismissing
always needs a reason, kept on the record; sending again needs one where the environment does.
"""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from fcon_server.api.environment import Environment, require_a_reason
from fcon_server.delivery import resending
from fcon_server.delivery.browsing import route_in_code
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.store.tables import SET_ASIDE_RECORD
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require


class NeedsWhyError(Exception):
    """A move that always needs a reason was asked without one: `what` names it, such as dismissing a set-aside record."""

    def __init__(self, what: str = "dismissing a set-aside record") -> None:
        super().__init__(f"{what} needs a reason")


@dataclass(frozen=True)
class SetAsideRead:
    """A set-aside record as the page of the route `route` read it: its id, and its row version."""

    route: str
    id: UUID
    row_version: int


@dataclass(frozen=True)
class _Now:
    """The record as it is now."""

    state: str
    row_version: int


# The route's own record, or one set aside as it was read, for every route of the dataset.
_LOCKED = """
    SELECT state, row_version FROM fcon.set_aside_record
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
        AND (route_id = %(route_id)s OR (route_id IS NULL AND dataset_id = %(dataset_id)s))
    FOR UPDATE
"""


def _once(store: Store, caller: Caller, read: SetAsideRead, state: str, move: Callable[[Transaction], object]) -> None:
    """Makes the `move` that takes the record to `state`, unless it is there already.

    Raises `NotFoundError` for a route the code does not declare or a record that is not on its
    page, and `ChangedBySomeoneElseError` for one no longer at the version read.
    """
    with store.transaction(caller.context) as tx:
        route = route_in_code(tx, read.route)
        ids = {"id": read.id, "route_id": route.id, "dataset_id": route.dataset_id}
        now = tx.fetch_one(_Now, _LOCKED, ids)
        if now is None:
            raise NotFoundError
        if now.state == state:
            return
        if now.row_version != read.row_version:
            raise ChangedBySomeoneElseError
        move(tx)


def send_again(store: Store, caller: Caller, environment: Environment, read: SetAsideRead) -> None:
    """Sends the open set-aside record again, in a delivery of its own; for an operator or above.

    Raises as `_once` does, `NeedsAReasonError` in a protected environment when the caller's
    context gives no reason (audited), and `OperationRefusedError` for a record that is closed, or
    that was set aside as it was read and has no route to go to.
    """
    require(store, caller, Action.ACT_ON_SET_ASIDE)
    require_a_reason(store, caller, environment, (SET_ASIDE_RECORD, str(read.id)))
    _once(store, caller, read, "retrying", lambda tx: resending.resend(tx, read.id))


def dismiss(store: Store, caller: Caller, read: SetAsideRead) -> None:
    """Closes the open set-aside record for the reason in the caller's context; for an operator or above.

    Raises as `_once` does, `NeedsWhyError` without a reason, in every environment (audited), and
    `OperationRefusedError` for a record that is closed.
    """
    require(store, caller, Action.ACT_ON_SET_ASIDE)
    why = (caller.context.reason or "").strip()
    if not why:
        refused = NeedsWhyError()
        with store.transaction(caller.context) as tx:
            tx.refuse(SET_ASIDE_RECORD, str(read.id), f"{refused}.")
        raise refused
    _once(store, caller, read, "dismissed", lambda tx: resending.dismiss(tx, read.id, why))
