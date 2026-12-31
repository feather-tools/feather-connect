"""The in-memory engine: runs a flow once, in one process, with what it read kept for its next run (R1.4; #49 point 6).

`MemoryEngine.run(flow)` reads the dataset (`reading.py`), seals what changed (`sealing.py`) and
delivers every waiting version to each route (`delivering.py`), then gives the run's result. A
test replaces the flow's connectors by name for the run (design decision 2); a dataset read from a
table reads each row through its own source (#94). There are no
budgets, leases, workers or cancel flags (#49 round 3). The engine is called by a flow's tests
(`fcon_sdk.testing`); outside them a flow runs through a hub (ADR 0065). It never touches a database or the network
beyond what the connectors do.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from fcon_sdk.boundary.signing_in import TaskSignIn
from fcon_sdk.connectors import Destination, Source
from fcon_sdk.core.gate_policy import policy_in_force
from fcon_sdk.core.route_pieces import RouteShaping
from fcon_sdk.declarations import Dataset, Flow, Route
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.engine.context import Datasets, RunContext, context_for, pinned
from fcon_sdk.engine.deciding import approve, reject
from fcon_sdk.engine.delivering import add_deliveries, deliver_route
from fcon_sdk.engine.reading import Readers, read_dataset
from fcon_sdk.engine.results import Counts, DeliveryView, RunResult
from fcon_sdk.engine.route_work import RetryPolicy, RouteReport, Sending
from fcon_sdk.engine.sealing import SealOutcome, seal
from fcon_sdk.engine.store import RouteId, Store
from fcon_sdk.engine.waiting import holds_of
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import Partition

LOCAL_TENANT = "local"  # the one tenant of a developer's own runs
BLOCK_SIZE = 500  # changes per sealed block, the engine's default (#49 round 2: a setting)


@dataclass(frozen=True)
class EngineSettings:
    """How the engine runs: its tenant, block size and retries, and connectors' setting values, secrets and sign-ins.

    `values` are the project layer of each connector's settings, by dataset or route name;
    `sign_ins` the sign-in of each connector whose connection signs in, by the same names.
    """

    tenant: str = LOCAL_TENANT
    block_size: int = BLOCK_SIZE
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    values: Mapping[str, Mapping[str, object]] = field(default_factory=dict[str, Mapping[str, object]])
    secrets: Mapping[str, str] = field(default_factory=dict[str, str])
    sign_ins: Mapping[str, TaskSignIn] = field(default_factory=dict[str, TaskSignIn])


def _checked_names(flow: Flow, sources: Mapping[str, Source], destinations: Mapping[str, Destination]) -> None:
    """Refuses a replacement for a dataset or a route the flow does not have."""
    if unknown := sorted(set(sources) - {flow.dataset.name}):
        raise FlowCodeError(
            "no-such-dataset",
            f"flow {flow.name}",
            f"the flow has no dataset {unknown[0]} to give a source",
            f"Give sources={{{flow.dataset.name!r}: ...}}.",
        )
    _check_routes(flow, destinations)


def _check_routes(flow: Flow, names: Iterable[str]) -> None:
    """Refuses a route's name the flow does not have."""
    routes = [route.local_name for route in flow.routes]
    if unknown := sorted(set(names) - set(routes)):
        raise FlowCodeError(
            "no-such-route",
            f"flow {flow.name}",
            f"the flow has no route {unknown[0]}",
            f"Use one of: {', '.join(routes)}.",
        )


class MemoryEngine:
    """Runs flows in memory, one run at a time, keeping their state between runs; a new engine starts empty."""

    def __init__(self, clock: ControlledClock | None = None, settings: EngineSettings | None = None) -> None:
        self.clock = clock if clock is not None else ControlledClock()
        self.settings = settings if settings is not None else EngineSettings()
        self.store = Store(self.settings.tenant)

    def run(
        self,
        flow: Flow,
        *,
        sources: Mapping[str, Source] | None = None,
        destinations: Mapping[str, Destination] | None = None,
        lookups: Datasets | None = None,
    ) -> RunResult:
        """Runs the flow once: reads, seals what changed, and delivers to each route.

        `sources` replaces the dataset's source and `destinations` routes' destinations, by
        name, for this run. `lookups` gives other datasets' records (dataset name -> key ->
        record) that transforms read through `ctx.lookup`, as they are when the run starts. Raises `FlowCodeError` for a name the flow does not have, or a
        connector's setting that has no value or the wrong type.
        """
        sources = sources or {}
        destinations = destinations or {}
        _checked_names(flow, sources, destinations)
        dataset = flow.dataset
        datasets = pinned(lookups or {})
        readers, transforms_ctx = self._readers(dataset, sources.get(dataset.name), datasets)
        # Every connector's settings are resolved before anything is read, so a missing value
        # stops the run before it seals a version some routes would never get.
        writers = {
            route.local_name: self._writer(route, destinations.get(route.local_name, route.connector), datasets)
            for route in flow.routes
        }
        read = read_dataset(self.store, dataset, readers, transforms_ctx)
        sealed = (
            SealOutcome(failure=read.failure)
            if read.failure
            else seal(self.store, dataset, read, self.settings.block_size)
        )
        reports = {
            route.local_name: self._deliver(flow, route, writers[route.local_name], sealed) for route in flow.routes
        }
        counts = Counts(
            read=read.read_count,
            added=sealed.added,
            changed=sealed.changed,
            unchanged=sealed.unchanged,
            deleted=sealed.deleted,
            set_aside=len(read.set_aside),
            held=len(sealed.held),
        )
        return RunResult(
            counts=counts,
            read_failure=sealed.failure,
            by_route_received={name: report.received for name, report in reports.items()},
            by_route_set_aside={name: [*read.set_aside, *report.set_aside] for name, report in reports.items()},
            by_route_holds={name: holds_of(self.store, (flow.name, name)) for name in reports},
            by_route_ledger={name: report.ledger for name, report in reports.items()},
            by_route_deliveries={name: self._views((flow.name, name)) for name in reports},
        )

    def approve(self, flow: Flow, route: str, *keys: str) -> None:
        """Approves what waits on the route of the records `keys`, or all of it: the next run sends it as it was shown.

        As an approver does on the server, in a flow's test, which asks for no reason. Raises
        `FlowCodeError` for a key nothing waits of, or for part of a delivery that waits whole.
        """
        approve(self.store, self._route_id(flow, route), keys, self.settings.block_size)

    def reject(self, flow: Flow, route: str, *keys: str, reason: str) -> None:
        """Rejects what waits on the route of the records `keys`, or all of it: it is never sent.

        The next run's result has the records in `set_aside`, with the reason; a delivery that
        waited whole is skipped instead. Raises `FlowCodeError` as `approve` does, and for no reason.
        """
        reject(self.store, self._route_id(flow, route), keys, reason, self.settings.block_size)

    @staticmethod
    def _route_id(flow: Flow, route: str) -> RouteId:
        """The flow's route of that name in the store; refused when it has none."""
        _check_routes(flow, {route})
        return flow.name, route

    def _readers(self, dataset: Dataset, given: Source | None, datasets: Datasets) -> tuple[Readers, RunContext]:
        """The source each slice is read through with its context, made now; and the dataset transforms' context.

        A source given to the run reads every slice; a dataset read from a table reads each row
        through the row's source. The transforms get the first source's context.
        """
        table = dataset.table
        names = [None] if table is None else [row.name for row in table.rows]
        made: dict[object, tuple[Source, RunContext]] = {}
        for name in names:
            source = given or dataset.source_of(None if table is None else Partition({table.field: name}))
            made[name] = (source, self._context(source, dataset.name, datasets))

        def readers(partition: Partition | None) -> tuple[Source, RunContext]:
            return made[None if table is None or partition is None else partition.values[table.field]]

        return readers, made[names[0]][1]

    def _context(self, connector: Source | Destination, name: str, datasets: Datasets) -> RunContext:
        """The context of one connector for this run, its lookups answered from the run's copy of `datasets`."""
        settings = self.settings
        ctx = context_for(connector, name, self.clock, settings.values, settings.secrets, settings.sign_ins.get(name))
        return ctx.looking_up(datasets)

    def _writer(self, route: Route, destination: Destination, datasets: Datasets) -> tuple[Destination, RunContext]:
        """The destination a route writes to in this run, with its context."""
        return destination, self._context(destination, route.local_name, datasets)

    def _deliver(
        self, flow: Flow, route: Route, writer: tuple[Destination, RunContext], sealed: SealOutcome
    ) -> RouteReport:
        """Adds the new versions' deliveries and the held deletes to the route, and works its waiting deliveries."""
        route_id: RouteId = (flow.name, route.local_name)
        holds = self.store.holds.setdefault(route_id, [])
        holds += [hold for hold in sealed.held if hold not in holds]
        add_deliveries(self.store, route_id, route, sealed.versions, self.settings.block_size)
        report = RouteReport(set_aside=self.store.rejected.pop(route_id, []))
        destination, ctx = writer
        shaping = RouteShaping.of(route, destination, flow.dataset.key_field)
        approval = policy_in_force(route.approval_settings, {}, route.approval_required)
        retry = self.settings.retry
        work = Sending(self.store, route_id, route, shaping, approval, destination, ctx, self.clock, retry, report)
        deliver_route(work)
        return report

    def _views(self, route_id: RouteId) -> list[DeliveryView]:
        """The route's deliveries as the result shows them."""
        return [
            DeliveryView(
                each.id, each.version.partition_key, each.version.number, each.state, each.reason, dict(each.matched)
            )
            for each in self.store.deliveries.get(route_id, [])
        ]
