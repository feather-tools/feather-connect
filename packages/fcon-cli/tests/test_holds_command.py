"""Tests of `fcon holds` against a real server: an approver lists, approves and rejects holds (delivery-ledger, #36).

Each test starts the whole server on this machine (`serve`), on the session's database, in the
tenant `default`; its route's one delivery is held whole.
"""

import json
from collections.abc import Callable
from typing import Any

import pytest
from server_kit import Ledger, a_catalog, an_order

from fcon_server.delivery.listing import route_name
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

DEFAULT = Context(request_tenant(), "system:test", "test-holds-command")
type Fcon = Callable[..., tuple[int, str]]
type Serve = Callable[..., str]


@pytest.fixture
def staging(serve: Serve, monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment "staging", a server of the test's own."""
    monkeypatch.setenv("FCON_ENV_STAGING_URL", serve())


@pytest.fixture
def held(store: Store) -> Ledger:
    """A route whose one delivery is held whole."""
    dataset_id, routes = a_catalog(store, DEFAULT, {"warehouse": {}})
    route = Ledger(store, DEFAULT, dataset_id, routes["warehouse"])
    route.hold_whole(route.seal(an_order(1001)))
    return route


def approver(make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch, *, may_decide: bool = True) -> None:
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", make_token(Role.OPERATOR, may_decide_holds=may_decide))


def listed(fcon: Fcon) -> list[dict[str, Any]]:
    code, output = fcon("holds", "--env", "staging", "--json")
    assert code == 0, output
    holds: list[dict[str, Any]] = json.loads(output)
    return holds


@pytest.mark.usefixtures("staging")
def test_an_approver_lists_the_holds(
    fcon: Fcon, held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)

    name = held.run(lambda tx: route_name(tx, held.route_id))
    found = [each for each in listed(fcon) if each["route"] == name]

    assert [(each["kind"], each["version"], each["state"]) for each in found] == [("delivery", 1, "waiting")]
    code, output = fcon("holds", "--env", "staging")
    assert code == 0 and "WAITING" not in output and "waiting" in output


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_an_approver_decides_a_hold_saying_why(
    fcon: Fcon, held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch, decision: str
):
    approver(make_token, monkeypatch)
    hold = next(each for each in listed(fcon) if each["state"] == "waiting")

    code, output = fcon("holds", decision, hold["id"], "--env", "staging", "--reason", "looked at it")

    assert code == 0, output
    assert f"{'approved' if decision == 'approve' else 'rejected'}." in output
    decided = next(each for each in listed(fcon) if each["id"] == hold["id"])
    assert (decided["reason"], decided["decided_by"].startswith("test-")) == ("looked at it", True)


@pytest.mark.usefixtures("staging")
def test_a_decision_needs_a_reason(
    fcon: Fcon, held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    hold = next(each for each in listed(fcon) if each["state"] == "waiting")

    code, output = fcon("holds", "approve", hold["id"], "--env", "staging")

    assert code == 2 and "a decision needs the hold's id and a reason" in output


@pytest.mark.usefixtures("staging")
def test_a_token_without_the_right_cannot_decide(
    fcon: Fcon, held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    hold = next(each for each in listed(fcon) if each["state"] == "waiting")
    approver(make_token, monkeypatch, may_decide=False)

    code, output = fcon("holds", "reject", hold["id"], "--env", "staging", "--reason", "no")

    assert code == 2 and "deciding holds needs the right to decide holds" in output


@pytest.mark.usefixtures("staging")
def test_no_holds_says_so(fcon: Fcon, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch):
    approver(make_token, monkeypatch)
    code, output = fcon("holds", "--env", "staging")

    assert code == 0
    assert "no holds." in output or "HOLD" in output


def hold_of(fcon: Fcon, held: Ledger) -> dict[str, Any]:
    """The route's one hold, as listed: the tenant has other tests' too."""
    name = held.run(lambda tx: route_name(tx, held.route_id))
    [hold] = [each for each in listed(fcon) if each["route"] == name]
    return hold


@pytest.mark.usefixtures("staging")
def test_an_approver_looks_at_what_a_hold_would_change(
    fcon: Fcon, held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    hold = hold_of(fcon, held)

    code, output = fcon("holds", "show", hold["id"], "--env", "staging", "--json")

    assert code == 0, output
    shown = json.loads(output)["hold"]
    assert (shown["id"], [(each["key"], each["op"], each["why"]) for each in shown["changes"]]) == (
        hold["id"],
        [("1001", "upsert", None)],
    )


@pytest.mark.usefixtures("staging")
def test_a_hold_shown_as_text_lists_its_changes(
    fcon: Fcon, held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    hold = hold_of(fcon, held)

    code, output = fcon("holds", "show", hold["id"], "--env", "staging")
    fcon("holds", "reject", hold["id"], "--env", "staging", "--reason", "no")
    _, decided = fcon("holds", "show", hold["id"], "--env", "staging")

    assert code == 0 and "1001" in output and "upsert" in output
    assert "nothing of it waits" in decided


@pytest.mark.usefixtures("staging")
def test_showing_a_hold_needs_its_id(fcon: Fcon, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch):
    approver(make_token, monkeypatch)

    code, output = fcon("holds", "show", "--env", "staging")

    assert code == 2 and "showing a hold needs its id" in output
