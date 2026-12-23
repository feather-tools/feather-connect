"""What the switch tests build, imported by name (pytest's `pythonpath`).

`definitions_of`: a load check's answer for a version of a package, its flows, datasets and
routes given. `installed`: a version published, installed and finished with that answer, its
definitions kept in the catalog. `switched_on`: a version switched on, the switch taken live as a
worker takes it. `state_of`: the package's state row as the tests read it. `WAITING`: a flow of
shop-flows waiting for the data of `STOCK`'s, of stock-flows; `switch_on_flow`: a flow on, whatever it waits for.
"""

import json
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from install_kit import a_version, answered

from fcon_server.registry.going_live import take_live
from fcon_server.registry.installing import InstallAsked, finish_install, install
from fcon_server.registry.switching import switch
from fcon_server.store.context import Context
from fcon_server.store.tables import OPERATOR_SETTING
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role


def operator(context: Context) -> Caller:
    return Caller(replace(context, actor="user:7"), Role.OPERATOR)


def definitions_of(
    version: str,
    *,
    package: str = "shop-flows",
    flows: list[dict[str, Any]] | None = None,
    datasets: list[dict[str, Any]] | None = None,
    routes: list[dict[str, Any]] | None = None,
) -> bytes:
    """A load check's answer for `package` `version`: by default one flow, `<package>.orders-sync`."""
    declared = {
        "package": package,
        "version": version,
        "flows": [{"name": f"{package}.orders-sync"}] if flows is None else flows,
        "datasets": datasets or [],
        "routes": routes or [],
    }
    return json.dumps(declared).encode()


def installed(
    store: Store, context: Context, version: str, answer: bytes | None = None, *, package: str = "shop-flows"
) -> UUID:
    """The version installed, its definitions (`answer`, by default `definitions_of(version)`) kept; its id."""
    version_id = a_version(store, context, version, package=package)
    install(store, operator(context), InstallAsked(package, version))
    request_id = answered(store, context, version_id, answer=answer or definitions_of(version, package=package))
    assert finish_install(store, context, request_id)
    return version_id


@dataclass(frozen=True)
class State:
    """A package's state row as the tests read it."""

    id: UUID
    package_id: UUID
    live_version_id: UUID | None
    target_version_id: UUID | None
    state: str
    started_at: datetime | None
    failed_starts: int
    last_error: str | None
    row_version: int


def state_of(store: Store, context: Context, package: str = "shop-flows") -> State:
    """The package's state row."""
    with store.transaction(context) as tx:
        found = tx.fetch_one(
            State,
            "SELECT s.id, s.package_id, s.live_version_id, s.target_version_id, s.state, s.started_at,"
            " s.failed_starts, s.last_error, s.row_version FROM fcon.package_state s"
            " JOIN fcon.package p ON p.tenant_id = s.tenant_id AND p.id = s.package_id"
            " WHERE s.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s AND p.name = %(package)s",
            {"package": package},
        )
    assert found is not None
    return found


def switched_on(store: Store, context: Context, version: str, *, package: str = "shop-flows") -> None:
    """The package switched to its installed `version`, the switch taken live as a worker takes it."""
    switch(store, operator(context), package, version)
    state = state_of(store, context, package)
    assert state.target_version_id is not None
    assert take_live(store, context, state.package_id, state.target_version_id)


@dataclass(frozen=True)
class _Id:
    id: UUID


STOCK = [{"name": "stock-flows.stock-feed", "dataset": "stock-flows.stock"}]
WAITING = [
    {
        "name": "shop-flows.orders-sync",
        "dataset": "shop-flows.orders",
        "ready": {"datasets": [{"dataset": "stock-flows.stock", "route": None}], "period": "day"},
    }
]


def switch_on_flow(store: Store, context: Context, flow: str) -> None:
    """The operator's value `on` for the flow, written through the store as the settings service writes it."""
    with store.transaction(context) as tx:
        entry = tx.fetch_one(
            _Id, "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s", {"name": flow}
        )
        assert entry is not None
        tx.insert(OPERATOR_SETTING, {"entry_id": entry.id, "setting": "on", "value": "on"})
