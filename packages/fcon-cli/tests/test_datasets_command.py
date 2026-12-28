"""Tests of `fcon datasets refresh` against a real server: a sync by id, or a force push, started (issue 208).

Each test starts the whole server on this machine (`serve`), on the session's database, where the
API works in the tenant `default`; each makes a dataset of its own there. The command answers as
text, or `--json`; 0 when fine, 2 for a problem a person fixes.
"""

import json
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from server_kit import PushedCatalog, a_pushed_catalog

from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

type Fcon = Callable[..., tuple[int, str]]
type Serve = Callable[..., str]

REASON = "the warehouse lost it"


@pytest.fixture
def staging(serve: Serve, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch) -> Callable[[Role], str]:
    """Starts "staging" and gives a setter of the user's token for it, with the role given, which gives its address."""
    address = serve()
    monkeypatch.setenv("FCON_ENV_STAGING_URL", address)

    def with_token(role: Role) -> str:
        monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", make_token(role))
        return address

    return with_token


@pytest.fixture
def shop(store: Store) -> PushedCatalog:
    """A dataset of trigger events, fetched by key, sent to warehouse and crm, in the API's tenant."""
    context = Context(request_tenant(), "system:test", "test-refresh")
    return a_pushed_catalog(store, context, event_kind="trigger", routes=("warehouse", "crm"))


def syncs(database_url: str, catalog: PushedCatalog) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT r.id, r.keys, r.is_force, r.reason, array_remove(array_agg(s.route_id), NULL)"
            " FROM fcon.sync_request r LEFT JOIN fcon.sync_route s ON s.sync_request_id = r.id"
            " WHERE r.dataset_id = %s GROUP BY r.tenant_id, r.id",
            (catalog.dataset_id,),
        ).fetchall()


def first_finding(output: str) -> dict[str, str]:
    finding: dict[str, str] = json.loads(output)["findings"][0]
    return finding


def test_a_refresh_starts_a_sync_and_gives_its_answers_page(
    fcon: Fcon, staging: Callable[[Role], str], shop: PushedCatalog, database_url: str
):
    address = staging(Role.OPERATOR)

    code, output = fcon("datasets", "refresh", shop.dataset, "1001", "1002", "--env", "staging")

    [(sync_id, keys, is_force, _, _)] = syncs(database_url, shop)
    assert (keys, is_force) == (["1001", "1002"], False)
    assert (code, output.splitlines()[-1]) == (0, f"The answers are at {address}/data/{shop.dataset}/syncs/{sync_id}")


def test_a_force_push_goes_to_the_route_named(
    fcon: Fcon, staging: Callable[[Role], str], shop: PushedCatalog, database_url: str
):
    staging(Role.OPERATOR)

    code, _ = fcon(
        "datasets", "refresh", shop.dataset, "1001", "--force", "--route", "warehouse", "--reason", REASON,
        "--env", "staging",
    )  # fmt: skip

    [(_, _, is_force, reason, routes)] = syncs(database_url, shop)
    assert (code, is_force, reason, routes) == (0, True, REASON, [shop.routes["warehouse"]])


def test_a_viewer_is_refused(fcon: Fcon, staging: Callable[[Role], str], shop: PushedCatalog):
    staging(Role.VIEWER)

    code, output = fcon("datasets", "refresh", shop.dataset, "1001", "--env", "staging", "--json")

    assert (code, first_finding(output)["message"]) == (2, "only an operator or above may sync records by id")


def test_a_force_push_without_a_reason_says_what_to_do(fcon: Fcon, staging: Callable[[Role], str], shop: PushedCatalog):
    staging(Role.OPERATOR)

    code, output = fcon("datasets", "refresh", shop.dataset, "1001", "--force", "--env", "staging", "--json")

    finding = first_finding(output)
    assert (code, finding["message"], finding["fix"]) == (
        2,
        "a force push needs a reason",
        "Say why the records are sent again.",
    )


def test_a_route_without_force_is_refused_before_any_call(fcon: Fcon):
    code, output = fcon(
        "datasets", "refresh", "shop.orders", "1001", "--route", "warehouse", "--env", "staging", "--json"
    )

    assert (code, first_finding(output)) == (
        2,
        {
            "level": "error",
            "code": "route-without-force",
            "where": "fcon datasets refresh",
            "message": "a route is named only for a force push",
            "fix": "Run: fcon datasets refresh shop.orders 1001 --force --route warehouse --reason <why> --env staging",
        },
    )
