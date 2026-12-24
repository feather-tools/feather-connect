"""What working one route's deliveries needs in one run, and what it reports: shared by `delivering` and `gate`."""

from dataclasses import dataclass, field
from datetime import timedelta

from fcon_sdk.changes import Change
from fcon_sdk.connectors import Context, Destination
from fcon_sdk.core.gate_policy import Policy
from fcon_sdk.core.route_pieces import RouteShaping
from fcon_sdk.declarations import Route
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.engine.results import LedgerEntry, SetAside
from fcon_sdk.engine.store import RouteId, Store


@dataclass(frozen=True)
class RetryPolicy:
    """How a delivery retries: its tries, the first wait (doubled each time) and the cap on a destination's own wait.

    Issue 42's defaults: six tries over about half an hour; not randomised here (design decision 4).
    """

    tries: int = 6
    first_wait: timedelta = timedelta(minutes=1)
    longest_asked_wait: timedelta = timedelta(hours=1)

    def wait(self, tries_spent: int, asked: timedelta | None) -> timedelta:
        """The wait before the next try: the destination's, capped, else the first wait doubled for each try spent."""
        if asked is not None:
            return min(asked, self.longest_asked_wait)
        return self.first_wait * 2 ** (tries_spent - 1)


@dataclass
class RouteReport:
    """What one run did on one route: the changes its destination took, the records set aside, the ledger."""

    received: list[Change] = field(default_factory=list[Change])
    set_aside: list[SetAside] = field(default_factory=list[SetAside])
    ledger: list[LedgerEntry] = field(default_factory=list[LedgerEntry])


@dataclass(frozen=True)
class Sending:
    """Everything one route's sending needs in one run.

    The store, the route, how it shapes what it sends, what of it waits for a person (`approval`),
    its destination and `ctx`, the clock, how it retries, and the report it fills.
    """

    store: Store
    route_id: RouteId
    route: Route
    shaping: RouteShaping
    approval: Policy
    destination: Destination
    ctx: Context
    clock: ControlledClock
    retry: RetryPolicy
    report: RouteReport

    @property
    def replaces_slices(self) -> bool:
        """Whether each delivery replaces its slice whole."""
        return self.route.write_mode == "replace_slice"


@dataclass(frozen=True)
class ToSend:
    """What of a block goes now: its pieces, the source keys whose delete the destination skips, and what it already has."""

    pieces: tuple[Change, ...]
    undeleted: tuple[str, ...] = ()
    already_there: tuple[Change, ...] = ()
