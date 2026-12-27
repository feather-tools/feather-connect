"""What one run of a flow gives back: counts, and per route what was received, set aside, held and attempted (R1.6).

`RunResult` is plain data, so another engine (the Postgres engine's adapter, issue 54) can build
the same result and the contract scenarios compare the two. Everything in it is about this run,
except `holds`, which lists every hold still waiting for a person when the run ended, and
`deliveries`, which lists the route's deliveries as they stand.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from fcon_sdk.changes import Change, Op, Record

type LedgerStatus = str
"""What one change's attempt came to: applied, already_current, refused, skipped (a delete the
destination does not apply) or unanswered (the attempt ended with no outcome: a retry, an error,
a crash)."""


type CurrentIs = Literal["read", "last sent"]
"""How what the destination has of a waiting change is known: read from it, or taken from what the route last sent."""


@dataclass(frozen=True)
class Counts:
    """How many records the run read, and what it found: added, changed, unchanged, deleted, set aside, held."""

    read: int = 0
    added: int = 0
    changed: int = 0
    unchanged: int = 0
    deleted: int = 0
    set_aside: int = 0
    held: int = 0


@dataclass(frozen=True)
class SetAside:
    """A record left out with its reason: when read (`route` None, for every route) or by one route's destination."""

    key: str
    reason: str
    route: str | None = None


@dataclass(frozen=True)
class Hold:
    """A change waiting for a person, as an approver is shown it: the source record's key, what would be done, and why it waits.

    `rule` is the rule that holds it, None when it waits only with others or because every change
    does. `change_id` tells the pieces of a split record apart. `record` is what would be sent, None
    for a delete; `current` what the destination has, None when it lacks it, and `current_is` how
    that is known. `behind` counts the later changes of its record, its group or its slice that
    wait behind it. A delete held as the dataset was read, over its `delete_cap`, has only the first three.
    """

    key: str
    op: Op
    reason: str
    rule: str | None = None
    change_id: str | None = None
    record: Record | None = None
    current: Record | None = None
    current_is: CurrentIs | None = None
    behind: int = 0


@dataclass(frozen=True)
class LedgerEntry:
    """One change in one attempt of a delivery: the keys it was sent with, and what came of it.

    `found` is true when the outcome came from the destination's `find()`, not from `write`.
    """

    tenant: str
    route: str
    delivery_id: str
    block_no: int
    block_key: str
    attempt: int
    change_id: str
    key: str
    op: Op
    idem_key: str
    maybe_sent: bool
    status: LedgerStatus
    at: datetime
    dest_id: str | None = None
    reason: str | None = None
    found: bool = False


@dataclass(frozen=True)
class DeliveryView:
    """A delivery of one version to one route: its slice, the version's number there, its state and why.

    `matched` counts its changes each approval rule matched, held or, on a route that watches, only counted.
    """

    delivery_id: str
    partition_key: str
    version_no: int
    state: str
    reason: str | None = None
    matched: Mapping[str, int] = field(default_factory=dict[str, int])


@dataclass(frozen=True)
class RunResult:
    """One run's result: its counts, why its read failed (None when it did not), and each route's lists by name."""

    counts: Counts = Counts()
    read_failure: str | None = None
    by_route_received: Mapping[str, Sequence[Change]] = field(default_factory=dict[str, Sequence[Change]])
    by_route_set_aside: Mapping[str, Sequence[SetAside]] = field(default_factory=dict[str, Sequence[SetAside]])
    by_route_holds: Mapping[str, Sequence[Hold]] = field(default_factory=dict[str, Sequence[Hold]])
    by_route_ledger: Mapping[str, Sequence[LedgerEntry]] = field(default_factory=dict[str, Sequence[LedgerEntry]])
    by_route_deliveries: Mapping[str, Sequence[DeliveryView]] = field(default_factory=dict[str, Sequence[DeliveryView]])

    def received(self, route: str) -> list[Change]:
        """The changes the route's destination took in this run (applied or already current), in the order sent."""
        return list(self.by_route_received.get(route, ()))

    def set_aside(self, route: str) -> list[SetAside]:
        """The records this run set aside for the route: those set aside when read, then those its destination refused."""
        return list(self.by_route_set_aside.get(route, ()))

    def holds(self, route: str) -> list[Hold]:
        """The holds waiting on the route when the run ended."""
        return list(self.by_route_holds.get(route, ()))

    def ledger(self, route: str) -> list[LedgerEntry]:
        """Every change of every attempt this run made on the route, in the order they ended."""
        return list(self.by_route_ledger.get(route, ()))

    def deliveries(self, route: str) -> list[DeliveryView]:
        """The route's deliveries as they stand after the run, oldest first."""
        return list(self.by_route_deliveries.get(route, ()))
