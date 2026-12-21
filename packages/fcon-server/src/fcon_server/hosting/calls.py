"""A budgeted task's calls, from the supervisor's side (call-budgets, design decisions 5, 6 and 7).

The host of a task whose dataset or route names a budget asks for calls mid-block with a `calls`
frame, as it asks for a lookup: a block of up to 50 calls, naming the asking call's cost and the
calls spent since it last reported any; or, before a read's first call, the source's estimate. The
supervisor takes the block for the claimed task's own budget, read from the catalog and never from
the frame, and answers `granted` with the calls and the seconds they last, `wait` with the budget
and the end of the full window in UTC, or `never` with the reason. It keeps the task's one block,
and gives back what the block did not spend (granted less the calls reported since it was taken)
when the host asks again or the task, or the delivery's block, ends saying how. A host that went
without saying spent calls it never reported: its block is dropped, giving nothing back (slight
under-use, never over-use). Every take and give-back is a short transaction of the budget service's
own, none held across a call to the host (convention 13).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from typing import Protocol, cast

from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.values import JsonValue, is_count
from fcon_server import budgets
from fcon_server.budgets import Block, Granted, MustWait, NeverFits, TaskBudget
from fcon_server.store.transaction import Store

LONGEST_WANT = 50  # calls: a block is never bigger (design decision 5), so a want over it is taken as it
MOST_COST = (
    1_000_000  # calls one call may count as: past it, the host broke the protocol (a window's count stays small)
)


class Budgets(Protocol):
    """The budget service as one task's calls use it: the task's tenant, budget and priority bound in (`TaskBudgets`)."""

    @property
    def budget(self) -> str:
        """The budget's name."""
        ...

    def take(self, want: int, cost: int) -> Granted | MustWait | NeverFits:
        """Takes a block of `want` calls for a call counting `cost` (`budgets.take`)."""
        ...

    def give_back(self, block: Block, unused: int) -> None:
        """Gives back the block's `unused` calls (`budgets.give_back`)."""
        ...

    def estimate_fits(self, estimate: int) -> NeverFits | None:
        """Whether a read estimated at `estimate` calls could ever finish (`budgets.estimate_fits`)."""
        ...


@dataclass(frozen=True)
class TaskBudgets:
    """The budget service bound to one claimed task: its tenant, and the budget and priority its catalog entry gives."""

    store: Store
    tenant_id: str
    task_budget: TaskBudget

    @property
    def budget(self) -> str:
        """The budget's name."""
        return self.task_budget.name

    def take(self, want: int, cost: int) -> Granted | MustWait | NeverFits:
        """Takes a block of `want` calls for a call counting `cost`, at the task's priority."""
        found = self.task_budget
        return budgets.take(self.store, self.tenant_id, found.name, found.priority, want, cost)

    def give_back(self, block: Block, unused: int) -> None:
        """Gives back the block's `unused` calls."""
        budgets.give_back(self.store, self.tenant_id, block, unused)

    def estimate_fits(self, estimate: int) -> NeverFits | None:
        """Whether a read estimated at `estimate` calls could ever finish at the task's priority."""
        found = self.task_budget
        return budgets.estimate_fits(self.store, self.tenant_id, found.name, found.priority, estimate)


@dataclass(frozen=True)
class _Ask:
    """A `calls` frame, checked: the calls wanted, the asking call's cost, the calls spent since the last report, an estimate."""

    want: int
    cost: int
    calls: int
    estimate: int | None


def _asked(header: Mapping[str, JsonValue]) -> _Ask:
    """The ask a `calls` frame makes; raises `ProtocolError` for one spelled wrong.

    A block: a whole number of calls wanted, a cost of at least one and at most what it wants
    (and `MOST_COST`). An estimate: no calls wanted, the estimate a whole number. Either reports
    the calls spent since the last report, a whole number.
    """
    want, cost, calls, estimate = (header.get(name) for name in ("want", "cost", "calls", "estimate"))
    if not is_count(want, 0) or not is_count(calls, 0):
        raise ProtocolError("a calls ask wants a whole number of calls and reports the calls spent")
    if want == 0:
        if not is_count(estimate, 0):
            raise ProtocolError("a calls ask that wants no calls gives a read's estimate, a whole number")
        return _Ask(0, 0, cast(int, calls), cast(int, estimate))
    if estimate is not None or not is_count(cost, 1) or cast(int, cost) > min(cast(int, want), MOST_COST):
        raise ProtocolError("a calls ask names the asking call's cost, at least one and at most the calls it wants")
    return _Ask(cast(int, want), cast(int, cost), cast(int, calls), None)


class Calls:
    """One budgeted task's calls: its asks answered, its current block kept, what a block did not spend given back.

    `count` adds calls the host reported with a block, its outcomes or its end; `settle` gives
    back the current block's unspent calls once the host has dropped it; `drop` lets it go when
    the host went without reporting; `waiting` gives the wait the supervisor answered, for a
    host ending `waiting`.
    """

    def __init__(self, service: Budgets) -> None:
        self.service = service
        self.block: Block | None = None
        self.spent = 0  # calls reported since the block was taken
        self.waited: MustWait | None = None

    @property
    def budget(self) -> str:
        """The task's budget, for its frames."""
        return self.service.budget

    def answer(self, header: Mapping[str, JsonValue]) -> dict[str, object]:
        """The fields that answer the host's `calls` frame; raises `ProtocolError` for an ask spelled wrong.

        The block it replaces is settled first: the host drops what it had left when it asks again.
        """
        ask = _asked(header)
        self.settle(ask.calls)
        if ask.estimate is not None:
            refused = self.service.estimate_fits(ask.estimate)
            return {"granted": 0, "for_s": 0.0} if refused is None else {"never": refused.reason}
        taken = self.service.take(min(ask.want, LONGEST_WANT), ask.cost)
        if isinstance(taken, Granted):
            self.block = taken.block
            return {"granted": taken.block.calls, "for_s": taken.block.lasts_s}
        if isinstance(taken, MustWait):
            self.waited = taken
            return {"wait": taken.budget, "until": taken.until.astimezone(UTC).isoformat()}
        return {"never": taken.reason}

    def count(self, calls: int) -> None:
        """Adds calls the host reported spending from its block."""
        self.spent += calls

    def settle(self, calls: int) -> None:
        """Adds the `calls` reported last and gives back what the current block did not spend; the block is gone after."""
        self.count(calls)
        block, unused = self.block, 0 if self.block is None else self.block.calls - self.spent
        self.drop()
        if block is not None and unused > 0:
            self.service.give_back(block, unused)

    def drop(self) -> None:
        """Lets the current block go, giving nothing back: the host went without reporting what it spent."""
        self.block, self.spent = None, 0

    def waiting(self) -> MustWait:
        """The wait the supervisor answered, for a host ending `waiting`; raises `ProtocolError` when it answered none."""
        if self.waited is None:
            raise ProtocolError("the host ended waiting for a budget it was never told to wait for")
        return self.waited
