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

A reason is needed to reject, and to approve a delete or what the mass-delete guard held; a protected
environment, which needs one for every change, is the API's to check.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_sdk.core.gate_judging import NOT_KNOWN_HOW_MANY
from fcon_server.delivery import behind, kept, ledger, verdicts
from fcon_server.delivery.hold_changes import Totals, totals_of
from fcon_server.delivery.kept import ChangeKind
from fcon_server.delivery.operating import catch_up_after, superseded_another, was_partly_sent
from fcon_server.delivery.order import lock_slices
from fcon_server.delivery.releasing import Waiting, release, set_aside_waiting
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


class NothingOfItWaitsError(LookupError):
    """No change of the named rule, or of one of the named keys, waits in the hold."""


class DecisionNeedsReasonError(ValueError):
    """The decision gave no reason, and this one needs it."""


@dataclass(frozen=True)
class Part:
    """Which changes of a hold of records are decided: those `rule` holds, those of `keys`, or both; of neither, all that wait."""

    rule: str | None = None
    keys: frozenset[str] = frozenset()

    @property
    def is_all(self) -> bool:
        """Whether nothing is named, so that all of the hold is decided."""
        return self.rule is None and not self.keys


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
    `NothingOfItWaitsError` and `DecisionNeedsReasonError`.
    """
    require_hold_approver(store, caller)
    decision = _Decision(approve, (reason or "").strip() or None)
    with store.transaction(replace(caller.context, reason=decision.reason)) as tx:
        hold = _locked(tx, hold_id, row_version)
        if not approve and decision.reason is None:
            raise DecisionNeedsReasonError("rejecting needs a reason")
        if hold.kind == "delivery":
            if not part.is_all:
                raise NotDecidedInPartError(f"the hold {hold_id} is of a whole delivery, which is decided whole")
            return _decide_delivery(tx, hold, decision, caller.context.actor)
        return _decide_records(tx, hold, part, decision, caller.context.actor)


def _locked(tx: Transaction, hold_id: UUID, row_version: int | None) -> _Hold:
    """The waiting hold, locked with its delivery's slice, at the row version its approver read."""
    found = tx.fetch_one(_Hold, _HOLD, {"id": hold_id})
    if found is None:
        raise NoSuchHoldError(f"no hold {hold_id}")
    if found.delivery_id is not None:
        delivery = ledger.read(tx, found.delivery_id)
        lock_slices(tx, [(delivery.route_id, delivery.partition_id)])
    hold = tx.fetch_one(_Hold, _HOLD + " FOR UPDATE", {"id": hold_id})
    if hold is None or hold.state != "waiting":
        raise HoldDecidedError(f"the hold {hold_id} is {found.state if hold is None else hold.state}")
    if row_version is not None and hold.row_version != row_version:
        raise ChangedBySomeoneElseError
    return hold


def _close(tx: Transaction, hold: _Hold, decision: _Decision, actor: str, totals: Totals) -> None:
    """Closes the hold as decided, saying who and why, and how much it decided."""
    closed = {"state": decision.state, "decided_by": actor, "decided_at": tx.now(), "reason": decision.reason}
    tx.update(HOLD, {"id": hold.id}, {**closed, "decided_totals": _recorded(totals)}, hold.row_version)


def _recorded(totals: Totals) -> Jsonb:
    """The totals as the hold's row, and so its audit record, keeps them."""
    return Jsonb({"changes": totals.changes, "new": totals.new, "updates": totals.updates, "deletes": totals.deletes})


_DELETING = "approving a delete, or what the mass-delete limits held, needs a reason"


def _decide_delivery(tx: Transaction, hold: _Hold, decision: _Decision, actor: str) -> Decided:
    """Moves the held delivery on: waiting when approved; skipped when rejected, with a catch-up when it needs one."""
    if hold.delivery_id is None:  # pragma: no cover - a delivery hold names its delivery (a CHECK)
        raise NoSuchHoldError(f"the hold {hold.id} names no delivery")
    if decision.approve and decision.reason is None and _deletes(tx, hold.delivery_id):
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


def _deletes(tx: Transaction, delivery_id: UUID) -> bool:
    """Whether the delivery held as one deletes a record, one its slice's replacement leaves out too, or may do so unseen."""
    judged = verdicts.kept_verdict(tx, delivery_id)
    if judged is not None and NOT_KNOWN_HOW_MANY in (judged.verdict.why, judged.verdict.mass_delete):
        return True
    blocks = kept.of_whole_delivery(tx, delivery_id)
    return any(change.op == "delete" and change.role != "undeleted" for block in blocks for change in block.changes)


@dataclass(frozen=True, kw_only=True)
class _Held(Waiting):
    """A change waiting in a hold of records: with the rule that holds it, and its row in the block that keeps it."""

    rule: str | None
    kept_row: int | None
    change_kind: ChangeKind | None


_WAITING_OF_HOLD = """
    SELECT w.id, w.route_id, d.id AS delivery_id, w.version_id, w.block_number, w.row_index, w.key, w.row_version,
        coalesce(v.commit_number, d.commit_number) AS commit_number, w.change_id, w.kept_block_id, w.rule, w.kept_row,
        w.change_kind
    FROM fcon.waiting_record w
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = w.version_id
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = coalesce(w.origin_delivery_id, w.delivery_id)
    WHERE w.tenant_id = %(tenant_id)s AND w.hold_id = %(hold_id)s AND w.state = 'waiting'
    ORDER BY w.id FOR UPDATE OF w
"""


def _decide_records(tx: Transaction, hold: _Hold, part: Part, decision: _Decision, actor: str) -> Decided:
    """Releases the changes decided into one delivery, or sets them aside as rejected; closes the hold when none is left."""
    waiting = tx.fetch_all(_Held, _WAITING_OF_HOLD, {"hold_id": hold.id})
    records = _named(waiting, part)
    if decision.approve and decision.reason is None and _any_delete(tx, records):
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


def _named(waiting: Sequence[_Held], part: Part) -> list[_Held]:
    """The changes the part names; raises `NothingOfItWaitsError` when the rule, or one of the keys, has none."""
    of_rule = [each for each in waiting if part.rule in (None, each.rule)]
    if part.rule is not None and not of_rule:
        raise NothingOfItWaitsError(f"nothing in the hold waits because of the rule {part.rule}")
    missing = part.keys - {each.key for each in of_rule}
    if missing:
        raise NothingOfItWaitsError(f"no change of these waits in it: {', '.join(sorted(missing))}")
    return [each for each in of_rule if not part.keys or each.key in part.keys]


def _any_delete(tx: Transaction, records: Sequence[_Held]) -> bool:
    """Whether one of the waiting changes deletes its record."""
    blocks = kept.read(tx, {each.kept_block_id for each in records if each.kept_block_id is not None})
    return any(
        blocks[each.kept_block_id][each.kept_row].op == "delete"
        for each in records
        if each.kept_block_id is not None and each.kept_row is not None
    )
