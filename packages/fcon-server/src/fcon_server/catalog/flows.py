"""The flows as the dashboard's Flows pages show them (packages-flows-workers-pages; spec: catalog-and-settings).

Every flow the code declares now, with its settings in force and their sources, as `fcon settings`
gives them (`operator_settings`), and its last run. Who set a value shows by name.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from fcon_server.catalog.operator_settings import EntrySettings, InForce, flows_in_force
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store
from fcon_server.users.names import names_of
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


def _by_name(entry: EntrySettings, names: Mapping[str, str]) -> EntrySettings:
    """The entry with who set each operator's value shown by name."""

    def named(each: InForce) -> InForce:
        """One setting, who set it shown by name."""
        return each if each.changed_by is None else replace(each, changed_by=names[each.changed_by])

    return replace(entry, settings=tuple(map(named, entry.settings)), slices=tuple(map(named, entry.slices)))


def _flows(store: Store, caller: Caller, name: str | None) -> list[ShownFlow]:
    """Every flow the code declares now, or the one named `name`, sorted by name; for an operator or above."""
    require(store, caller, Action.SEE_FLOWS)
    with store.transaction(caller.context) as tx:
        entries = flows_in_force(tx, name)
        runs = {run.flow: run for run in tx.fetch_all(LastRun, _LAST_RUNS, {"name": name})}
        packages = {package.name for package in tx.fetch_all(_Package, _PACKAGES)}
        names = names_of(tx, {str(each.changed_by) for entry in entries for each in entry.settings if each.changed_by})
    return [ShownFlow(_by_name(entry, names), runs.get(entry.name), entry.package in packages) for entry in entries]


def list_flows(store: Store, caller: Caller) -> list[ShownFlow]:
    """Every flow the code declares now, sorted by name; for an operator or above."""
    return _flows(store, caller, None)


def show_flow(store: Store, caller: Caller, name: str) -> ShownFlow:
    """The flow `name`; for an operator or above. Raises `NotFoundError` when the code declares no such flow."""
    found = _flows(store, caller, name)
    if not found:
        raise NotFoundError
    return found[0]
