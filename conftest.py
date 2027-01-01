"""Fixtures every package's tests share.

`database_url`: a throwaway database, made once per test session on the
Postgres server FCON_DATABASE_URL names (from the environment, else from
.env at the repo root), upgraded once by the runner, so the migrations are
tested on every run, and dropped at the end. `empty_database_url`: one more,
new for each test that asks, for tests of the upgrades themselves. A test that
needs either carries the `database` mark. With no database running it fails,
and says how to start one: it never skips.

`store`: the store on the session's database. `tenant`: the context of a
tenant of the test's own, `test-<6 hex>` (design decision 7), made through the
store, so no clean-up is needed. `new_tenant`: makes one more, for a
cross-tenant test.

`add_api_user`: adds a user, straight through the store with no password typed, for API tokens to
belong to; `make_token`: a maker of API tokens in the tenant `default`, where the API's requests
work, each named of its own and belonging to an operator of its own, who may see personal data when
the token may (server-commands, design decision 1).

`app_role`: a login role of the session's own, `fcon_test_app_<6 hex>`, for
the tests of the rights an upgrade grants (design point 17); roles belong to
the whole server, so it is dropped at the end.

The flow library's test kit (`fcon_clock`, `fcon_engine`) is turned on here as a
project's own `conftest.py` turns it on (ADR 0026).
"""

import os
import secrets
import socket
import uuid
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from psycopg import conninfo, sql

from fcon_cli.settings import ENV_FILE, read_env_file
from fcon_server.store.clock import FixedClock, SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.tables import TENANT, USER
from fcon_server.store.transaction import ConnectionSource, Store
from fcon_server.users.rights import Caller, Role
from fcon_server.users.tenant import request_tenant
from fcon_server.users.tokens import NewToken
from fcon_server.users.tokens import make_token as make_api_token

pytest_plugins = ["fcon_sdk.testing.plugin"]  # the flow library's test kit (ADR 0026)

REPO_ROOT = Path(__file__).resolve().parent
START_IT = "start the database: docker compose up -d"


def _server_url() -> str:
    """The address of the test database server, from FCON_DATABASE_URL; fails the test, saying how, when it is unset."""
    variables = {**read_env_file(REPO_ROOT / ENV_FILE), **os.environ}
    if url := variables.get("FCON_DATABASE_URL"):
        return url
    pytest.fail("FCON_DATABASE_URL is not set (environment or .env); " + START_IT, pytrace=False)


def _admin(url: str) -> psycopg.Connection[tuple[object, ...]]:
    """An autocommit connection to `url`; fails the test, saying how to start the server, when it cannot connect."""
    try:
        return psycopg.connect(url, autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as err:
        first_line = str(err).splitlines()[0] if str(err) else type(err).__name__
        pytest.fail(f"cannot reach the test database server ({first_line}).\n{START_IT}", pytrace=False)


@contextmanager
def _throwaway_database() -> Generator[str]:
    """Creates a new, empty database with a random name, gives its address, and drops it afterwards."""
    server_url = _server_url()
    name = f"feather_test_{uuid.uuid4().hex[:8]}"
    with _admin(server_url) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield conninfo.make_conninfo(server_url, dbname=name)
    finally:
        with _admin(server_url) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """The address of this session's own database, upgraded.

    It holds the audit months from November 2026 too: many tests stop their clock at a day of 2026.
    """
    with _throwaway_database() as url:
        upgrade(url, FixedClock(datetime(2026, 11, 1, tzinfo=UTC)))
        upgrade(url, SystemClock())
        yield url


@pytest.fixture(scope="session")
def app_role(database_url: str) -> Iterator[tuple[str, str]]:
    """A login role's name and password, made for this session and dropped at its end.

    It asks for `database_url` so that database is gone, with every right granted there, before
    the role is dropped.
    """
    name, password = f"fcon_test_app_{secrets.token_hex(3)}", secrets.token_hex(16)
    server_url = _server_url()
    with _admin(server_url) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(name), sql.Literal(password)))
    try:
        yield name, password
    finally:
        with _admin(server_url) as admin:
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(name)))


class _Connect:
    """A new connection for each transaction: enough for tests."""

    def __init__(self, url: str) -> None:
        self.url = url

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[tuple[object, ...]]]:
        """A new connection to the database, closed when the block ends."""
        with psycopg.connect(self.url) as connection:
            yield connection


@pytest.fixture(scope="session")
def store_source(database_url: str) -> ConnectionSource:
    """The connections the store opens on the session's database."""
    return _Connect(database_url)


@pytest.fixture(scope="session")
def store(store_source: ConnectionSource) -> Store:
    """The store on the session's database, with the system clock."""
    return Store(store_source, SystemClock(), new_id)


@pytest.fixture
def new_tenant(store: Store) -> Callable[[], Context]:
    """A maker of new tenants, each with a context of its own, for cross-tenant tests."""

    def make() -> Context:
        """Inserts a new `test-<16 hex>` tenant through the store and gives its context.

        Sixteen hex characters, because one test run makes thousands of tenants in the same database: with six,
        two of them clashed about one run in four.
        """
        context = Context(
            tenant_id=f"test-{secrets.token_hex(8)}", actor="system:test", request_id=f"test-{uuid.uuid4().hex[:8]}"
        )
        with store.transaction(context) as tx:
            tx.insert(TENANT, {"kind": "production"})
        return context

    return make


@pytest.fixture
def tenant(new_tenant: Callable[[], Context]) -> Context:
    """The context of a tenant of the test's own."""
    return new_tenant()


@pytest.fixture
def empty_database_url() -> Iterator[str]:
    """The address of a database of this test's own, new and empty."""
    with _throwaway_database() as url:
        yield url


@pytest.fixture
def free_port() -> int:
    """A port on 127.0.0.1 that nothing listens on right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def silent_port() -> Iterator[int]:
    """A port on 127.0.0.1 that takes connections and never says a word."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        yield listener.getsockname()[1]


type AddApiUser = Callable[..., uuid.UUID]


@pytest.fixture
def add_api_user(store: Store) -> AddApiUser:
    """An adder of active operators, straight through the store: no password is typed or checked."""

    def add(
        context: Context, name: str, *, may_see_personal_data: bool = True, may_decide_holds: bool = False
    ) -> uuid.UUID:
        """Adds the operator `name` to the context's tenant, an approver of holds or not, and gives their id."""
        with store.transaction(context) as tx:
            key = tx.insert(
                USER,
                {
                    "name": name,
                    "role": Role.OPERATOR.value,
                    "state": "active",
                    "is_personal_data_reader": may_see_personal_data,
                    "password_hash": "never used",
                    "must_choose_password": True,
                    "is_hold_approver": may_decide_holds,
                },
            )
        return uuid.UUID(str(key["id"]))

    return add


@pytest.fixture
def make_token(store: Store, add_api_user: AddApiUser) -> Callable[..., str]:
    """A maker of API tokens of the tenant the API's requests work in, each for a user of its own."""
    administrator = Caller(Context(request_tenant(), "system:fcon-tokens", "test-tokens"), Role.ADMINISTRATOR)

    def make(
        role: Role,
        *,
        name: str | None = None,
        may_see_personal_data: bool = False,
        may_decide_holds: bool = False,
        may_only_publish: bool = False,
    ) -> str:
        """Makes a token with `role`, named `name` or a name of its own, with the grants and scope given; gives the token."""
        user = f"bot-{secrets.token_hex(4)}"
        add_api_user(
            administrator.context, user, may_see_personal_data=may_see_personal_data, may_decide_holds=may_decide_holds
        )
        new = NewToken(
            name or f"test-{secrets.token_hex(4)}",
            user,
            role,
            may_see_personal_data,
            may_decide_holds=may_decide_holds,
            may_only_publish=may_only_publish,
        )
        return make_api_token(store, administrator, new).token

    return make
