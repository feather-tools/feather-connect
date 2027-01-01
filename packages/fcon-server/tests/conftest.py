"""Fixtures of the server's tests.

`new_flow` and `new_partition`: makers of a flow in the catalog and of a partition, each of a
tenant's own, for the engine's tests, whose runs and tasks name them by foreign key; `flow_id`:
one flow of the test's tenant.
`record_package`: a recorder of a package of a test's own, from its code, as a worker hosts it.
`force_task`, `force_delivery`, `force_run`, `force_worker` and `force_test_request`: set a task's, a delivery's, a run's, a worker's or a
connection test request's columns by hand, for the engine's tests that
need a state no move makes yet, or a time the database's clock can't be moved to (ADR 0029).
`warehouse`: a route of a dataset by day, and what the ledger's tests do to it (`server_kit.Ledger`).
`new_catalog`: a maker of a dataset and its routes in a tenant's catalog, and `set_setting`, a setter of an
operator's value of an entry's setting, for the ledger's tests.
`token_server` and `token_address`: a stub token address, one per test module, set afresh for each test
(`token_address_kit`).
`opens`: an opener of a hub for the crash tests, with the flows a test names (`crash_kit`).
`api`: a client of the whole app, the environment "staging", on the session's database; `make_token`, the maker of
API tokens, is the repo's own (the root `conftest.py`).
"""

import secrets
import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from crash_kit import CrashHub, Opens, open_crash_hub
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.types.json import Jsonb
from server_kit import Ledger, a_catalog
from token_address_kit import TokenAddress, TokenHandler, TokenServer

from fcon_sdk import import_declarations
from fcon_sdk.catalog import catalog_definitions
from fcon_server.app import create_app
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.signing import SecretKeys
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CATALOG_ENTRY, OPERATOR_SETTING, PACKAGE_VERSION, PARTITION
from fcon_server.store.transaction import ConnectionSource, Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import HostedCode


@pytest.fixture
def new_flow(store: Store) -> Callable[[Context], UUID]:
    """A maker of flows in the tenant's catalog, each in a package version of its own."""

    def make(context: Context) -> UUID:
        """Records a package version declaring one flow, through the store, and gives the flow's id."""
        package = f"flows-{secrets.token_hex(3)}"
        with store.transaction(context) as tx:
            version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})
            entry = tx.insert(
                CATALOG_ENTRY,
                {
                    "kind": "flow",
                    "name": f"{package}.daily",
                    "package": package,
                    "package_version_id": version["id"],
                    "is_in_code": True,
                },
            )
        assert isinstance(entry["id"], UUID)
        return entry["id"]

    return make


@pytest.fixture
def flow_id(tenant: Context, new_flow: Callable[[Context], UUID]) -> UUID:
    """A flow in the catalog of the test's tenant."""
    return new_flow(tenant)


@pytest.fixture
def new_partition(store: Store) -> Callable[[Context], UUID]:
    """A maker of partitions of the tenant, each the one slice of a dataset of its own."""

    def make(context: Context) -> UUID:
        """Adds a partition through the store and gives its id."""
        with store.transaction(context) as tx:
            key = tx.insert(PARTITION, {"dataset_id": new_id(), "values": Jsonb({}), "values_key": "{}"})
        assert isinstance(key["id"], UUID)
        return key["id"]

    return make


type Routes = Mapping[str, Mapping[str, object]]
type NewCatalog = Callable[[Context, Routes], tuple[UUID, dict[str, UUID]]]


@pytest.fixture
def new_catalog(store: Store) -> NewCatalog:
    """A maker of a dataset and its routes, each route given as its name and its definition's own items."""
    return lambda context, routes: a_catalog(store, context, routes)


@pytest.fixture
def warehouse(store: Store, tenant: Context) -> Ledger:
    """The route `warehouse` of a dataset by day of the test's tenant, which upserts."""
    dataset_id, routes = a_catalog(store, tenant, {"warehouse": {}})
    return Ledger(store, tenant, dataset_id, routes["warehouse"])


@pytest.fixture
def set_setting(store: Store) -> Callable[[Context, UUID, str, str], None]:
    """A setter of an operator's value of one setting of a catalog entry."""

    def make(context: Context, entry_id: UUID, setting: str, value: str) -> None:
        """Gives the entry the operator's value of the setting."""
        with store.transaction(context) as tx:
            tx.insert(OPERATOR_SETTING, {"entry_id": entry_id, "setting": setting, "value": value})

    return make


@pytest.fixture
def record_package(store: Store, tenant: Context, tmp_path: Path) -> Callable[[str], HostedCode]:
    """A recorder of a package of a name of its own, in the test's tenant, from the code of its datasets module."""

    def make(code: str) -> HostedCode:
        """Writes the package's code under the test's folder, records it at version 1.0, and gives where it is."""
        package = f"shop-{secrets.token_hex(3)}"
        module = package.replace("-", "_")
        (tmp_path / module).mkdir()
        (tmp_path / module / "__init__.py").write_text('"""A test package."""' + chr(10), encoding="utf-8")
        (tmp_path / module / "datasets.py").write_text(code, encoding="utf-8")
        sys.path.insert(0, str(tmp_path))
        try:
            definitions = catalog_definitions(import_declarations(module), package=package, version="1.0")
        finally:
            sys.path.remove(str(tmp_path))
            for name in [each for each in sys.modules if each.startswith(module)]:
                del sys.modules[name]
        record(store, Caller(tenant, Role.OPERATOR), read_definitions(definitions))
        return HostedCode(Hosted(package, "1.0"), tmp_path, module)

    return make


def _forcer(database_url: str, table: str) -> Callable[..., None]:
    """A setter of one row's columns in the engine's `table`, on a connection of its own, committed at once."""

    def force(context: Context, row_id: UUID, **columns: object) -> None:
        """Sets `columns` on the row `row_id` of the context's tenant."""
        sets = sql.SQL(", ").join(
            sql.SQL("{} = {}").format(sql.Identifier(column), sql.Placeholder(column)) for column in columns
        )
        with psycopg.connect(database_url) as connection:
            connection.execute(
                sql.SQL("UPDATE {} SET {} WHERE tenant_id = %(tenant_id)s AND id = %(id)s").format(
                    sql.Identifier("fcon", table), sets
                ),
                {**columns, "tenant_id": context.tenant_id, "id": row_id},
            )

    return force


@pytest.fixture
def force_task(database_url: str) -> Callable[..., None]:
    """A setter of one task's columns, on a connection of its own, committed at once."""
    return _forcer(database_url, "task")


@pytest.fixture
def force_delivery(database_url: str) -> Callable[..., None]:
    """A setter of one delivery's columns, on a connection of its own, committed at once."""
    return _forcer(database_url, "delivery")


@pytest.fixture
def force_run(database_url: str) -> Callable[..., None]:
    """A setter of one run's columns, on a connection of its own, committed at once."""
    return _forcer(database_url, "run")


@pytest.fixture
def force_worker(database_url: str) -> Callable[..., None]:
    """A setter of one worker's columns, on a connection of its own, committed at once."""
    return _forcer(database_url, "worker")


@pytest.fixture
def force_test_request(database_url: str) -> Callable[..., None]:
    """A setter of one connection test request's columns, on a connection of its own, committed at once."""
    return _forcer(database_url, "connection_test_request")


@pytest.fixture
def empty_queue(database_url: str) -> None:
    """Cancels every queued task, and ends every open install, of every tenant, so a claim, which reads across tenants, sees only the test's own.

    Earlier tests leave their tasks queued; none of them looks at its tasks again.
    """
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.task SET state = 'cancelled' WHERE state = 'queued'")
        # And every open install, which any worker claims (package-install, design decision 2).
        connection.execute(
            "UPDATE fcon.install_request SET state = 'done', claim_token = NULL, lease_ends_at = NULL"
            " WHERE state <> 'done'"
        )


@pytest.fixture
def opens(store: Store, store_source: ConnectionSource, tenant: Context, database_url: str, tmp_path: Path) -> Opens:
    """An opener of the test's hub, its package declaring the flows named, each switched on."""

    def make(*flows: str) -> AbstractContextManager[CrashHub]:
        """Opens the hub."""
        return open_crash_hub(store, store_source, tenant, database_url, tmp_path, flows)

    return make


KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")


@pytest.fixture
def api(database_url: str) -> Iterator[TestClient]:
    """A client of the whole app, the environment "staging", on the session's database, its pool open."""
    with TestClient(create_app(database_url, keys=KEYS, environment="staging", pool_size=1)) as client:
        yield client


@pytest.fixture(scope="module")
def token_server() -> Iterator[TokenServer]:
    """One stub token address for a module's tests, each of which sets its answer afresh."""
    server = TokenServer(("127.0.0.1", 0), TokenHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def token_address(token_server: TokenServer) -> TokenAddress:
    """The stub token address, answering a plain 200, with nothing received yet."""
    token_server.reset()
    return TokenAddress(token_server)
