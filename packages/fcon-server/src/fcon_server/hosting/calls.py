"""A budgeted task's calls, from the supervisor's side (call-budgets, design decisions 5, 6 and 7).

The host of a task whose dataset or route names a budget asks for calls mid-block with a `calls`
frame, as it asks for a lookup: a block of up to 50 calls, naming the asking call's cost and the
calls spent since it last reported any. The supervisor takes the block for the claimed task's own budget, read from the catalog and never from
the frame, and answers `granted` with the calls and the seconds they last, `wait` with the budget
and the end of the full window in UTC, or `never` with the reason. It keeps the task's one block,
and gives back what the block did not spend (granted less the calls reported since it was taken)
when the host asks again or the task, or the delivery's block, ends saying how. A host that went
without saying spent calls it never reported: its block is dropped, giving nothing back (slight
under-use, never over-use). Every take and give-back is a short transaction of the budget service's
own, none held across a call to the host (convention 13).
"""

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Protocol, cast

from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.values import JsonValue, is_count
from fcon_server import budgets
from fcon_server.budgets import Block, Granted, MustWait, NeverFits, TaskBudget
from fcon_server.budgets.limits import MOST_CALLS
from fcon_server.budgets.rules import SHORT_WAIT_S, Length
from fcon_server.store.transaction import Store

LONGEST_WANT = 50  # calls: a block is never bigger (design decision 5), so a want over it is taken as it
SHORT_WAIT_TRIES = 3  # short waits slept through for one ask before it is answered with the wait
MOST_COST = MOST_CALLS  # calls one call may count as: no limit is higher, so past it the host broke the protocol
MOST_WAITS_WITHOUT_PROGRESS = 3  # a task that waited this often in a row without progress is stopped (convention 19)


def cursor_key(cursor: JsonValue) -> str:
    """A read cursor as a short key, the same for the same cursor: what a task keeps of the cursors it was at."""
    spelled = json.dumps(cursor, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(spelled.encode()).hexdigest()[:32]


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
        return budgets.take(
            self.store, self.tenant_id, found.name, found.priority, want, cost, is_urgent=found.is_urgent
        )

    def give_back(self, block: Block, unused: int) -> None:
        """Gives back the block's `unused` calls."""
        budgets.give_back(self.store, self.tenant_id, block, unused)


@dataclass(frozen=True)
class _Ask:
    """A `calls` frame, checked: the calls wanted, the asking call's cost, the calls spent since the last report."""

    want: int
    cost: int
    calls: int


def _asked(header: Mapping[str, JsonValue]) -> _Ask:
    """The ask a `calls` frame makes; raises `ProtocolError` for one spelled wrong.

    A whole number of calls wanted, at least one; a cost of at least one and at most what it wants
    (and `MOST_COST`); the calls spent since the last report, a whole number.
    """
    want, cost, calls = (header.get(name) for name in ("want", "cost", "calls"))
    if not is_count(want, 1) or not is_count(calls, 0):
        raise ProtocolError("a calls ask wants a whole number of calls and reports the calls spent")
    if not is_count(cost, 1) or cast(int, cost) > min(cast(int, want), MOST_COST):
        raise ProtocolError("a calls ask names the asking call's cost, at least one and at most the calls it wants")
    return _Ask(cast(int, want), cast(int, cost), cast(int, calls))


class Calls:
    """One budgeted task's calls: its asks answered, its current block kept, what a block did not spend given back.

    `count` adds calls the host reported with a block, its outcomes or its end; `settle` gives
    back the current block's unspent calls once the host has dropped it; `drop` lets it go when
    the host went without reporting; `waiting` gives the wait the supervisor answered, for a
    host ending `waiting`.
    """

    def __init__(
        self,
        service: Budgets,
        sleep: Callable[[float], None] = time.sleep,
        *,
        waits_without_progress: int = 0,
        waited_until: datetime | None = None,
        cursors_seen: AbstractSet[str] = frozenset(),
    ) -> None:
        self.service = service
        self.sleep = sleep
        self.block: Block | None = None
        self.spent = 0  # calls reported since the block was taken
        self.is_spent_unknown = False  # a count reported wrong: the block's spending is unknown, so none goes back
        self.since_progress = 0  # calls reported since the work last made progress that a wait keeps
        self.spent_from: dict[Length, datetime] = {}  # the windows the first block since that progress was counted in
        self.made_progress = False  # since the task was claimed
        self.waits_without_progress = waits_without_progress  # the task's parks in a row before this claim
        self.waited_until = waited_until  # the end its last park waited for: woken early, it is the same wait
        self.cursors_seen = cursors_seen  # the keys of cursors earlier claims of the read were at (`cursor_key`)
        self.cursors_now: set[str] = set()  # this claim's: where it started, and each cursor it wrote
        self.waited: MustWait | None = None
        self.batch: int | None = None  # keys per batch of a complete read's checks, once they started (decision 7)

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
        taken = self._taken(min(ask.want, LONGEST_WANT), ask.cost)
        if isinstance(taken, Granted):
            self.block = taken.block
            if not self.spent_from:
                self.spent_from = dict(taken.block.windows)
            return {"granted": taken.block.calls, "for_s": taken.block.lasts_s}
        if isinstance(taken, MustWait):
            never = self._never_finishes(taken, ask.cost) or self._stuck(taken)
            if never is not None:
                return {"never": never}
            self.waited = replace(taken, progressed=self.made_progress, cursors=tuple(sorted(self.cursors_now)))
            return {"wait": taken.budget, "until": taken.until.astimezone(UTC).isoformat()}
        return {"never": taken.reason}

    def _never_finishes(self, waited: MustWait, cost: int) -> str | None:
        """Why the work never finishes in a window (`MustWait.never_finishes`); for a check's batch, saying what to lower."""
        never = waited.never_finishes(self.since_progress, cost, self.spent_from)
        if never is None or self.batch is None:
            return never
        return (
            f"a batch of {self.batch} needs more calls than budget {waited.budget} allows in a window: raise the limit,"
            " or lower `fetch-batch-size`"
        )

    def _stuck(self, waited: MustWait) -> str | None:
        """Why the task is stopped instead of waiting once more: it waited too often in a row without progress; else None.

        However it loses its turn, other work taking the calls or each try replaying the same
        ones, it is told what to do instead of waiting for ever (convention 19). A wait until the
        same end as its last is that same wait, woken early by calls given back (adversarial round 4).
        """
        budget = waited.budget
        if self.made_progress or self.waits_after(waited.until) <= MOST_WAITS_WITHOUT_PROGRESS:
            return None
        return (
            f"made no progress through budget {budget} in {self.waits_without_progress} waits: other work takes "
            "its calls, or each try replays the same calls; raise the limit, give this work a reserved share, or retry"
        )

    def waits_after(self, until: datetime) -> int:
        """The task's waits without progress in a row once it parks until `until`, as the budget service counts them.

        A wait until the same end as its last is that wait, woken early by calls given back: not
        one more (`fcon_server.engine.waits`).
        """
        return self.waits_without_progress + (until != self.waited_until)

    def _taken(self, want: int, cost: int) -> Granted | MustWait | NeverFits:
        """A take, a short wait (a second's window, say) slept through and tried again, up to `SHORT_WAIT_TRIES` times.

        Waiting in place keeps a page or a block under way from being replayed after a park,
        and costs the worker a second or two; no transaction is open meanwhile (convention 13).
        """
        taken = self.service.take(want, cost)
        for _ in range(SHORT_WAIT_TRIES):
            if not isinstance(taken, MustWait) or taken.waits_s > SHORT_WAIT_S:
                break
            self.sleep(max(0.0, taken.waits_s))
            taken = self.service.take(want, cost)
        return taken

    def count(self, calls: int) -> None:
        """Adds calls the host reported spending from its block."""
        self.spent += calls
        self.since_progress += calls

    def count_reported(self, reported: JsonValue) -> None:
        """Adds calls a frame reported mid-block; one spelled wrong makes the block's spending unknown, so it gives nothing back."""
        if is_count(reported, 0):
            self.count(cast(int, reported))
        else:
            self.is_spent_unknown = True

    def begin_at(self, position: JsonValue) -> None:
        """Notes where the read's claim starts: back at it later, the claim made no progress."""
        self.cursors_now.add(cursor_key(position))

    def wrote_cursor(self, cursor: JsonValue) -> bool:
        """Notes a cursor the read wrote; whether it is new: never one this read was at, in this claim or an earlier one.

        A source whose cursor alternates (A, B, A) would else make progress at every claim and
        replay for ever (the owner, 23-Dec-2026, R5-1).
        """
        key = cursor_key(cursor)
        is_new = key not in self.cursors_seen and key not in self.cursors_now
        self.cursors_now.add(key)
        return is_new

    def progressed(self, *, has_moved: bool = True) -> None:
        """Marks progress a wait keeps (a read's block written, a delivery's block done): calls before it are never replayed.

        `has_moved` False when the work is back where its claim started (a read's cursor cycling
        back): a try after a wait would replay from there, so the claim made no progress (round 4).
        """
        self.since_progress, self.spent_from = 0, {}
        self.made_progress = has_moved

    def settle(self, calls: int) -> None:
        """Adds the `calls` reported last and gives back what the current block did not spend; the block is gone after."""
        self.count(calls)
        block, unused = self.block, 0 if self.block is None or self.is_spent_unknown else self.block.calls - self.spent
        self.drop()
        if block is not None and unused > 0:
            self.service.give_back(block, unused)

    def settle_reported(self, reported: JsonValue) -> None:
        """Settles the block with the calls a frame reported spent; one that reported none, or one spelled wrong, gives nothing back.

        Calls spent but not reported must never go back for another worker to spend (the
        limit would be passed), so an unknown count drops the block as a crash does.
        """
        if is_count(reported, 0):
            self.settle(cast(int, reported))
        else:
            self.drop()

    def drop(self) -> None:
        """Lets the current block go, giving nothing back: the host went without reporting what it spent."""
        self.block, self.spent, self.is_spent_unknown = None, 0, False

    def waiting(self) -> MustWait:
        """The wait the supervisor answered, for a host ending `waiting`; raises `ProtocolError` when it answered none."""
        if self.waited is None:
            raise ProtocolError("the host ended waiting for a budget it was never told to wait for")
        return self.waited
