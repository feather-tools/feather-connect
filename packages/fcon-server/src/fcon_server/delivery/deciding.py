"""An approver decides a hold, or part of it (design decisions 7 and 9, nine rounds; approval-gate, decision 9).

Only a caller with the approver grant decides (`require_hold_approver`), at the hold's row version, so what
was held or decided since they looked is never decided unseen. The audit records say who and why:

- a delivery hold is decided whole: approved, held → waiting with full tries, and what was kept of
  it is what goes; rejected, held → skipped with the reason, and a catch-up when part of it may have
  been sent, or it superseded another, and it is not a catch-up itself (rounds 9, 10);
- a records hold is decided whole or in part (`Part`), and waits until each of its changes is:
  approved, a `released` delivery of them, each as it was kept, at the highest of their commits (with
  none left the hold closes and sends nothing); rejected, each record set aside as "rejected". What
  waited behind them goes next (`behind`).

Deletes are approved together with other changes of a hold of records only when the part names both
kinds (dashboard-pages, decision 12). A reason is needed to reject, and to approve a delete or what the mass-delete guard held; a protected
environment, which needs one for every change, is the API's to check.
"""

from collections import Counter
from dataclasses import dataclass, replace
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_sdk.core.gate_judging import NOT_KNOWN_HOW_MANY
from fcon_server.delivery import behind, kept, ledger, verdicts
from fcon_server.delivery.hold_changes import Totals, held_changes, totals_of
from fcon_server.delivery.hold_groups import MOST_READ, ChangeGroup, shown_group
from fcon_server.delivery.operating import catch_up_after, superseded_another, was_partly_sent
from fcon_server.delivery.order import lock_slices
from fcon_server.delivery.parts import CHANGES, DELETES, Part, chosen, waiting_of
from fcon_server.delivery.releasing import release, set_aside_waiting
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.tables import HOLD
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, require_hold_approver


class NoSuchHoldError(LookupError):
    """The tenant has no hold of this id."""


class HoldDecidedError(Exception):
    """The hold is no longer waiting: decided, or withdrawn."""


class NotDecidedInPartError(ValueError):
    """A rule or keys were named for a delivery held as one, which is decided whole."""


class DecisionNeedsReasonError(ValueError):
    """The decision gave no reason, and this one needs it."""


class MixedApprovalError(ValueError):
    """The approval covers deletes and other changes, and did not say that both are meant."""


_ALL = Part()


@dataclass(frozen=True)
class _Hold:
    """A hold's row, locked for its decision."""

    id: UUID
    kind: str
    route_id: UUID | None
    dataset_id: UUID
    delivery_id: UUID | None
    state: str
    row_version: int


_HOLD = """
    SELECT id, kind, route_id, dataset_id, delivery_id, state, row_version FROM fcon.hold
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


@dataclass(frozen=True)
class Decided:
    """What a decision did: the hold's state now, the delivery it made (a released one, or a catch-up), if any, and how many of its changes still wait."""

    hold_id: UUID
    state: str
    made: UUID | None
    left: int = 0
    totals: Totals | None = None  # how much it decided, in all and of each kind, as its audit record says too


@dataclass(frozen=True)
class _Decision:
    """What the approver says: whether to approve, and why, a blank reason being none."""

    approve: bool
    reason: str | None

    @property
    def state(self) -> str:
        """The state of a hold it closes."""
        return "approved" if self.approve else "rejected"


def decide(  # noqa: PLR0913  # what is decided, how, why, and what the approver had read
    store: Store,
    caller: Caller,
    hold_id: UUID,
    part: Part = _ALL,
    *,
    approve: bool,
    reason: str | None,
    row_version: int | None = None,
) -> Decided:
    """Approves or rejects the waiting hold, or the part of it named, for an approver; the audit records keep the reason.

    `row_version` is the hold's as the approver read it; None decides it as it is now. Raises
    `NotAllowedError` or `GrantMissingError` (audited), `NoSuchHoldError`, `HoldDecidedError` for a hold
    no longer waiting, `ChangedBySomeoneElseError` for one at another row version, `NotDecidedInPartError`,
    `NothingOfItWaitsError`, `MixedApprovalError` and `DecisionNeedsReasonError`.
    """
    require_hold_approver(store, caller)
    decision = _Decision(approve, (reason or "").strip() or None)
    with store.transaction(replace(caller.context, reason=decision.reason)) as tx:
        hold = _locked(tx, hold_id, row_version)
        if not approve and decision.reason is None:
            raise DecisionNeedsReasonError("rejecting needs a reason")
        if hold.kind == "delivery":
            _check_whole(hold, part)
            return _decide_delivery(tx, hold, part, decision, caller.context.actor)
        return _decide_records(tx, hold, part, decision, caller.context.actor)


@dataclass(frozen=True)
class Covered:
    """What a decision would be about: how many deletes and other changes, of how many that wait.

    `new` is how many of the `changes` are new. `may_delete_unseen` marks a delivery held as one whose
    deletes could not be counted. `group` is the group named, and `number` its place in the hold's page:
    None for another part, or in a hold too big to be grouped.
    """

    changes: int
    deletes: int
    waiting: int
    is_whole: bool = False
    may_delete_unseen: bool = False
    new: int = 0
    group: ChangeGroup | None = None
    number: int | None = None


def covered(store: Store, caller: Caller, hold_id: UUID, part: Part, row_version: int | None = None) -> Covered:
    """What deciding the part would cover as the hold is now; for an approver. Changes nothing, and locks nothing.

    Raises as `decide` does for a hold or a part it could not decide.
    """
    require_hold_approver(store, caller)
    with store.transaction(caller.context) as tx:
        hold = tx.fetch_one(_Hold, _HOLD, {"id": hold_id})
        if hold is None:
            raise NoSuchHoldError(f"no hold {hold_id}")
        _check_waiting(hold, row_version)
        if hold.kind == "delivery" and hold.delivery_id is not None:
            _check_whole(hold, part)
            totals = totals_of(tx, hold.id, hold.delivery_id, paged=False)
            unseen = may_delete_unseen(tx, hold.delivery_id)
            return Covered(totals.changes - totals.deletes, totals.deletes, totals.changes, True, unseen, totals.new)
        waiting = waiting_of(tx, hold_id, locked=False)
        named = chosen(tx, waiting, part, hold.route_id)
        found = Covered(len(named.records) - len(named.deletes), len(named.deletes), len(waiting))
        found = replace(found, new=sum(each.change_kind == "new" for each in named.records))
        if part.group is None or len(waiting) > MOST_READ:
            return found
        group, number = shown_group(held_changes(tx, hold_id, None), part.group, may_see=caller.may_see_personal_data)
        return replace(found, group=group, number=number)


def _check_waiting(hold: _Hold, row_version: int | None) -> None:
    """Refuses a hold no longer waiting, or at another row version than the approver read."""
    if hold.state != "waiting":
        raise HoldDecidedError(f"the hold {hold.id} is {hold.state}")
    if row_version is not None and hold.row_version != row_version:
        raise ChangedBySomeoneElseError


def _locked(tx: Transaction, hold_id: UUID, row_version: int | None) -> _Hold:
    """The waiting hold, locked with its delivery's slice, at the row version its approver read."""
    found = tx.fetch_one(_Hold, _HOLD, {"id": hold_id})
    if found is None:
        raise NoSuchHoldError(f"no hold {hold_id}")
    if found.delivery_id is not None:
        delivery = ledger.read(tx, found.delivery_id)
        lock_slices(tx, [(delivery.route_id, delivery.partition_id)])
    hold = tx.fetch_one(_Hold, _HOLD + " FOR UPDATE", {"id": hold_id})
    if hold is None:  # pragma: no cover - no hold is ever deleted
        raise NoSuchHoldError(f"no hold {hold_id}")
    _check_waiting(hold, row_version)
    return hold


def _close(tx: Transaction, hold: _Hold, decision: _Decision, actor: str, totals: Totals) -> None:
    """Closes the hold as decided, saying who and why, and how much it decided."""
    closed = {"state": decision.state, "decided_by": actor, "decided_at": tx.now(), "reason": decision.reason}
    tx.update(HOLD, {"id": hold.id}, {**closed, "decided_totals": _recorded(totals)}, hold.row_version)


def _recorded(totals: Totals) -> Jsonb:
    """The totals as the hold's row, and so its audit record, keeps them."""
    return Jsonb({"changes": totals.changes, "new": totals.new, "updates": totals.updates, "deletes": totals.deletes})


_DELETING = "approving a delete, or what the mass-delete limits held, needs a reason"


def _check_whole(hold: _Hold, part: Part) -> None:
    """Refuses a part of a delivery held as one: a rule's, a group's, some keys', or its deletes without the rest."""
    if not part.is_all or part.kinds == DELETES:
        raise NotDecidedInPartError(f"the hold {hold.id} is of a whole delivery, which is decided whole")


def _mixed(changes: int, deletes: int) -> str:
    """What an approval of both kinds is told: how many of each it covers."""
    covers = f"{changes} change{'' if changes == 1 else 's'} and {deletes} delete{'' if deletes == 1 else 's'}"
    return f"the approval covers {covers}, and does not say that both are meant"


def _decide_delivery(tx: Transaction, hold: _Hold, part: Part, decision: _Decision, actor: str) -> Decided:
    """Moves the held delivery on: waiting when approved; skipped when rejected, with a catch-up when it needs one."""
    if hold.delivery_id is None:  # pragma: no cover - a delivery hold names its delivery (a CHECK)
        raise NoSuchHoldError(f"the hold {hold.id} names no delivery")
    if decision.approve and (decision.reason is None or part.kinds == CHANGES) and _deletes(tx, hold.delivery_id):
        if part.kinds == CHANGES:
            raise MixedApprovalError(f"the delivery the hold {hold.id} is of deletes records too, and goes whole")
        raise DecisionNeedsReasonError(_DELETING)
    totals = totals_of(tx, hold.id, hold.delivery_id, paged=False)
    _close(tx, hold, decision, actor, totals)
    delivery = ledger.read(tx, hold.delivery_id, held=True)
    if decision.approve:
        ledger.move(tx, delivery, "waiting")
        return Decided(hold.id, decision.state, None, totals=totals)
    ledger.move(tx, delivery, "skipped", {"reason": decision.reason})
    made = None
    if delivery.kind != "catch_up" and (was_partly_sent(tx, delivery.id) or superseded_another(tx, delivery.id)):
        made = catch_up_after(tx, delivery)
    return Decided(hold.id, decision.state, made, totals=totals)


def may_delete_unseen(tx: Transaction, delivery_id: UUID) -> bool:
    """Whether how many records the delivery would delete could not be counted."""
    judged = verdicts.kept_verdict(tx, delivery_id)
    return judged is not None and NOT_KNOWN_HOW_MANY in (judged.verdict.why, judged.verdict.mass_delete)


def _deletes(tx: Transaction, delivery_id: UUID) -> bool:
    """Whether the delivery held as one deletes a record, one its slice's replacement leaves out too, or may do so unseen."""
    if may_delete_unseen(tx, delivery_id):
        return True
    blocks = kept.of_whole_delivery(tx, delivery_id)
    return any(change.op == "delete" and change.role != "undeleted" for block in blocks for change in block.changes)


def _decide_records(tx: Transaction, hold: _Hold, part: Part, decision: _Decision, actor: str) -> Decided:
    """Releases the changes decided into one delivery, or sets them aside as rejected; closes the hold when none is left."""
    waiting = waiting_of(tx, hold.id, locked=True)
    named = chosen(tx, waiting, part, hold.route_id)
    records = named.records
    if decision.approve and named.deletes:
        if part.kinds is None and len(named.deletes) < len(records):
            raise MixedApprovalError(_mixed(len(records) - len(named.deletes), len(named.deletes)))
        if decision.reason is None:
            raise DecisionNeedsReasonError(_DELETING)
    left = len(waiting) - len(records)
    kinds = Counter(record.change_kind for record in records)
    totals = Totals.of(len(records), kinds["new"], kinds["delete"])
    if left:
        # Whoever read it before looks again; the audit record says how much of it was decided.
        tx.update(HOLD, {"id": hold.id}, {"state": "waiting", "decided_totals": _recorded(totals)}, hold.row_version)
    else:
        _close(tx, hold, decision, actor, totals)
    made = None
    if records and hold.delivery_id is not None:
        if decision.approve:
            delivery = ledger.read(tx, hold.delivery_id)
            made = release(tx, delivery.dataset_id, delivery.partition_id, records, "kept")
        else:
            for record in records:
                set_aside_waiting(tx, hold.dataset_id, record, "rejected", decision.reason or "")
            kept.drop_decided(tx, [record.kept_block_id for record in records])
    if hold.route_id is not None:
        behind.release_freed(tx, hold.route_id)
    return Decided(hold.id, "waiting" if left else decision.state, made, left, totals)
