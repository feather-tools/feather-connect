"""Tests of `fcon datasets refresh` against a real server: a sync by id, or a force push, started (issue 208).

Each test starts the whole server on this machine (`serve`), on the session's database, where the
API works in the tenant `default`; each makes a dataset of its own there. The command answers as
text, or `--json`; 0 when fine, 2 for a problem a person fixes. The lines it gives each id's answer
are tested on the API's answers as the contract writes them.
"""

import json
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from server_kit import PushedCatalog, a_pushed_catalog

from fcon_cli import datasets
from fcon_cli.api_client import call
from fcon_cli.datasets import answer_line, wait_for_answers
from fcon_cli.environments import Environment
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

type Fcon = Callable[..., tuple[int, str]]
type Serve = Callable[..., str]

REASON = "the warehouse lost it"


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The command asks for the answers once: no worker seals the syncs here, so its ids keep waiting."""
    monkeypatch.setattr(datasets, "WAIT_AT_MOST_S", 0)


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


def test_a_refresh_gives_each_ids_answer(fcon: Fcon, staging: Callable[[Role], str], shop: PushedCatalog):
    staging(Role.OPERATOR)

    _, output = fcon("datasets", "refresh", shop.dataset, "1001", "--env", "staging")

    assert output.splitlines()[:2] == ["1001: waiting", "Still waiting after 0 s: 1001"]


class Clock:
    """A clock that moves on only when slept on, and counts the sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps = 0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps += 1


def test_the_wait_asks_each_second_for_two_minutes_at_most(
    staging: Callable[[Role], str], shop: PushedCatalog, monkeypatch: pytest.MonkeyPatch, make_token: Callable[..., str]
):
    monkeypatch.setattr(datasets, "WAIT_AT_MOST_S", 120)
    env = Environment("staging", staging(Role.OPERATOR), make_token(Role.OPERATOR))
    sync_id = call(env, "POST", f"/api/v1/datasets/{shop.dataset}/syncs", {"ids": ["1001"]})["id"]
    clock = Clock()

    lines = wait_for_answers(env, shop.dataset, str(sync_id), clock=clock, sleep=clock.sleep)

    assert (clock.sleeps, lines) == (120, ["1001: waiting", "Still waiting after 120 s: 1001"])


def test_a_sync_whose_ids_are_all_answered_ends_with_no_waiting_line(monkeypatch: pytest.MonkeyPatch):
    answered: dict[str, object] = {
        "answers": [{"id": "1001", "answer": "unchanged", "version": None, "why": None, "routes": []}]
    }

    def answer(*_: object) -> dict[str, object]:
        return answered

    monkeypatch.setattr(datasets, "call", answer)
    env = Environment("staging", "http://127.0.0.1:1", "a-token")

    assert wait_for_answers(env, "shop.orders", "a-sync") == ["1001: no change"]


def an_answer(answer: str, *routes: tuple[str, str, str | None], why: str | None = None) -> dict[str, object]:
    return {
        "id": "1001",
        "answer": answer,
        "version": 45,
        "why": why,
        "routes": [{"route": route, "state": state, "until": until} for route, state, until in routes],
    }


SENT_TO_BOTH = (("warehouse", "sent", None), ("crm", "sent", None))
PAUSED = ("warehouse", "paused", "2099-01-01T00:00:00+00:00")


@pytest.mark.parametrize(
    ("answer", "line"),
    [
        (an_answer("changed", *SENT_TO_BOTH), "1001: changed and sent to warehouse, crm"),
        (
            an_answer("changed", ("crm", "sent", None), PAUSED),
            "1001: changed and sent to crm, waiting on warehouse (paused until 2099-01-01 00:00:00 UTC)",
        ),
        (
            an_answer("changed", ("crm", "held", None), ("erp", "waiting", None), ("web", "failed", None)),
            "1001: changed and waiting on crm (waits for approval), waiting on erp, failed on web",
        ),
        (
            an_answer("unchanged", ("warehouse", "left_out", None)),
            "1001: no change, not sent to warehouse (the route holds it newer, or sent nothing of it)",
        ),
        (an_answer("unchanged"), "1001: no change"),
        (an_answer("unchanged", ("warehouse", "sent", None)), "1001: no change, sent again to warehouse"),
        (an_answer("not_found"), "1001: not found"),
        (an_answer("deleted"), "1001: not found; it was here before, so it's now deleted"),
        (an_answer("waiting", why="the source is being asked"), "1001: waiting"),
        (an_answer("set_aside", why="the shop's system is down"), "1001: set aside: the shop's system is down"),
    ],
    ids=[
        "changed",
        "paused",
        "held-waiting-failed",
        "left-out",
        "unchanged",
        "sent-again",
        "not-found",
        "deleted",
        "waiting",
        "set-aside",
    ],
)
def test_an_answer_is_one_line(answer: dict[str, object], line: str):
    assert answer_line(answer) == line
