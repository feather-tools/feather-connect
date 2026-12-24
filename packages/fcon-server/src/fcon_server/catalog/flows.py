"""The flows as the dashboard's Flows pages show them (packages-flows-workers-pages; spec: catalog-and-settings).

Every flow the code declares now, with its settings in force and their sources, as `fcon settings`
gives them (`operator_settings`), and its last run. Who set a value shows by name.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fcon_server.catalog.in_force import entries_by_name
from fcon_server.catalog.known_settings import Kind
from fcon_server.catalog.operator_settings import EntrySettings, InForce
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require


@dataclass(frozen=True)
class LastRun:
    """A flow's newest run: when it started and its state now."""

    flow: str
    id: UUID
    started_at: datetime
    state: str


@dataclass(frozen=True)
class ShownFlow:
    """A flow as its page shows it: its package version, its settings in force, and its last run, if it ever ran.

    `has_package`: the registry holds its package; one recorded without publishing it has no page.
    """

    entry: EntrySettings
    last_run: LastRun | None
    has_package: bool = True

    def setting(self, name: str) -> InForce:
        """The flow's setting `name` in force."""
        return next(each for each in self.entry.settings if each.setting == name)

    @property
    def is_on(self) -> bool:
        """Whether the flow is switched on."""
        return self.setting("on").value == "on"


# Each flow's newest run, by the index run_flow_created_at.
_LAST_RUNS = """
    SELECT e.name AS flow, r.id, r.created_at AS started_at, r.state
    FROM fcon.catalog_entry e
    CROSS JOIN LATERAL (
        SELECT run.id, run.created_at, run.state FROM fcon.run AS run
        WHERE run.tenant_id = %(tenant_id)s AND run.flow_id = e.id
        ORDER BY run.created_at DESC, run.id DESC LIMIT 1
    ) AS r
    WHERE e.tenant_id = %(tenant_id)s AND e.kind = 'flow' AND e.is_in_code
        AND (%(name)s::text IS NULL OR e.name = %(name)s)
"""
_PACKAGES = "SELECT name FROM fcon.package WHERE tenant_id = %(tenant_id)s"


@dataclass(frozen=True)
class _Package:
    """A package of the registry."""

    name: str


def _flows(store: Store, caller: Caller, name: str | None) -> list[ShownFlow]:
    """Every flow the code declares now, or the one named `name`, sorted by name; for an operator or above."""
    require(store, caller, Action.SEE_FLOWS)
    with store.transaction(caller.context) as tx:
        entries = entries_by_name(tx, Kind.FLOW, None if name is None else [name])
        runs = {run.flow: run for run in tx.fetch_all(LastRun, _LAST_RUNS, {"name": name})}
        packages = {package.name for package in tx.fetch_all(_Package, _PACKAGES)}
    return [ShownFlow(entry, runs.get(entry.name), entry.package in packages) for entry in entries]


def list_flows(store: Store, caller: Caller) -> list[ShownFlow]:
    """Every flow the code declares now, sorted by name; for an operator or above."""
    return _flows(store, caller, None)


def show_flow(store: Store, caller: Caller, name: str) -> ShownFlow:
    """The flow `name`; for an operator or above. Raises `NotFoundError` when the code declares no such flow."""
    found = _flows(store, caller, name)
    if not found:
        raise NotFoundError
    return found[0]
