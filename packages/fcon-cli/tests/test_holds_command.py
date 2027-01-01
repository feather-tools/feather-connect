"""Tests of `fcon holds` against a real server: an approver lists, approves and rejects holds (delivery-ledger, #36).

Each test starts the whole server on this machine (`serve`), on the session's database, in the
tenant `default`; its route's one delivery is held whole.
"""

import json
from collections.abc import Callable
from typing import Any

import pytest
from server_kit import Ledger, a_catalog, an_order, kept_of

from fcon_sdk.core.gate_judging import group_digest
from fcon_server.delivery import hold_changes, sending
from fcon_server.delivery.holding import ToHold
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
    holds: list[dict[str, Any]] = json.loads(output)["holds"]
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
def test_a_hold_nobody_decided_in_time_is_marked_in_the_list(
    fcon: Fcon, held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    earlier = """UPDATE fcon.hold SET created_at = created_at - interval '3 days'
        WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s"""
    held.run(lambda tx: tx.execute(earlier, {"id": held.route_id}))

    hold = hold_of(fcon, held)
    _, output = fcon("holds", "--env", "staging")

    [line] = [each for each in output.splitlines() if hold["id"] in each]
    assert (hold["waiting_too_long"], line.endswith("waiting too long")) == (True, True)


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_an_approver_decides_a_hold_saying_why(
    fcon: Fcon, held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch, decision: str
):
    approver(make_token, monkeypatch)
    hold = next(each for each in listed(fcon) if each["state"] == "waiting")

    code, output = fcon("holds", decision, hold["id"], "--env", "staging", "--reason", "looked at it")

    assert code == 0, output
    assert f"{'approved' if decision == 'approve' else 'rejected'}: 1 change(s) in all" in output
    decided = next(each for each in listed(fcon) if each["id"] == hold["id"])
    assert (decided["reason"], decided["decided_by"].startswith("test-")) == ("looked at it", True)


@pytest.mark.usefixtures("staging")
def test_a_rejection_needs_a_reason_and_an_approval_of_no_delete_does_not(
    fcon: Fcon, held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    hold = hold_of(fcon, held)

    rejected, why = fcon("holds", "reject", hold["id"], "--env", "staging")
    approved, output = fcon("holds", "approve", hold["id"], "--env", "staging")

    assert rejected != 0 and "needs a reason" in why
    assert approved == 0, output


@pytest.mark.usefixtures("staging")
def test_a_decision_needs_the_holds_id(fcon: Fcon, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch):
    approver(make_token, monkeypatch)

    code, output = fcon("holds", "approve", "--env", "staging")

    assert code == 2 and "a decision needs the hold's id" in output


@pytest.mark.usefixtures("staging")
def test_a_hold_no_one_made_is_not_decided(
    fcon: Fcon, held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)

    code, output = fcon("holds", "approve", str(held.route_id), "--env", "staging")

    assert code != 0 and f"no hold {held.route_id}" in output


@pytest.fixture
def orders_held(store: Store) -> Ledger:
    """A route whose delivery left orders 1001 to 1003 waiting: the first by the rule `low`, the others by `high`."""
    dataset_id, routes = a_catalog(store, DEFAULT, {"tills": {}})
    route = Ledger(store, DEFAULT, dataset_id, routes["tills"])
    attempt = route.started(route.seal(an_order(1001), an_order(1002), an_order(1003)))
    changes = route.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes
    rules = {"1001": "low", "1002": "high", "1003": "high"}
    route.take_out(attempt, *(ToHold(kept_of(change, rule=rules[change.key])) for change in changes))
    return route


@pytest.mark.usefixtures("staging")
def test_an_approver_decides_part_of_a_hold(
    fcon: Fcon, orders_held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    hold = hold_of(fcon, orders_held)

    _, by_rule = fcon("holds", "approve", hold["id"], "--rule", "low", "--env", "staging")
    _, one_key = fcon("holds", "reject", hold["id"], "--key", "1002", "--reason", "no", "--env", "staging")
    _, the_last = fcon("holds", "approve", hold["id"], "--key", "1003", "--env", "staging")

    one = ": 1 change(s) in all: 0 new, 1 update(s) and 0 delete(s)"
    assert f"part of the hold {hold['id']} is approved{one}; 2 change(s) still wait." in by_rule
    assert f"part of the hold {hold['id']} is rejected{one}; 1 change(s) still wait." in one_key
    assert f"the hold {hold['id']} is approved{one}." in the_last
    _, listed_after = fcon("holds", "--env", "staging")
    _, shown_after = fcon("holds", "show", hold["id"], "--env", "staging")
    assert [" ".join(line.split()[-6:]) for line in listed_after.splitlines() if line.startswith(hold["id"])] == [
        "in parts: 2 approved, 1 rejected"
    ]
    assert f"the hold {hold['id']} is decided in parts: 2 approved, 1 rejected: nothing of it waits." in shown_after


@pytest.mark.usefixtures("staging")
def test_holds_of_one_slice_are_told_apart_by_their_group(
    fcon: Fcon, store: Store, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    settings = {"approval": "by-group", "approval-group": "customer"}
    dataset_id, routes = a_catalog(store, DEFAULT, {"tills": {"settings": settings}})
    route = Ledger(store, DEFAULT, dataset_id, routes["tills"])
    attempt = route.started(route.seal(an_order(1001), {**an_order(1002), "customer": "Bo"}))
    changes = route.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes
    held = [kept_of(change) for change in changes]
    route.take_out(
        attempt, *(ToHold(each, group_digest((each.record or {})["customer"])) for each in held), per_group=True
    )
    approver(make_token, monkeypatch)
    name = route.run(lambda tx: route_name(tx, route.route_id))

    holds = [each for each in listed(fcon) if each["route"] == name]
    _, output = fcon("holds", "--env", "staging")
    _, shown = fcon("holds", "show", holds[0]["id"], "--env", "staging")

    assert [each["group"] for each in holds] == ["customer 1", "customer 2"]
    assert "GROUP" in output and "customer 2" in output
    assert f"the hold {holds[0]['id']} of customer 1 is waiting: 1 change(s) shown here" in shown


# As it was shown.


def commands_in(shown: str) -> list[list[str]]:
    """The commands a shown hold ends with, each as the arguments of `fcon`."""
    ending = [line.split() for line in shown.splitlines()[-2:]]
    assert all(words[0] == "fcon" for words in ending), shown
    return [words[1:] for words in ending]


@pytest.fixture
def growing(store: Store) -> tuple[Ledger, Callable[[], None]]:
    """A route with order 1001 waiting while its delivery is still judged, and what makes order 1002 join its hold."""
    dataset_id, routes = a_catalog(store, DEFAULT, {"tills": {"settings": {"batch-size": "1"}}})
    route = Ledger(store, DEFAULT, dataset_id, routes["tills"])
    attempt = route.started(route.seal(an_order(1001), an_order(1002)))

    def take_out(block: int) -> None:
        [change] = route.run(lambda tx: sending.block_changes(tx, attempt, block)).changes
        route.take_out(attempt, ToHold(kept_of(change, rule="low")), block=block)

    take_out(0)
    return route, lambda: take_out(1)


@pytest.mark.usefixtures("staging")
def test_a_shown_hold_ends_with_the_commands_that_decide_it_as_shown(
    fcon: Fcon, orders_held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    hold = hold_of(fcon, orders_held)

    _, as_json = fcon("holds", "show", hold["id"], "--env", "staging", "--json")
    _, output = fcon("holds", "show", hold["id"], "--env", "staging")

    as_shown = ["--env", "staging", "--as-shown", str(json.loads(as_json)["hold"]["row_version"])]
    assert commands_in(output) == [
        ["holds", "approve", hold["id"], *as_shown],
        ["holds", "reject", hold["id"], *as_shown, "--reason", "<why>"],
    ]


@pytest.mark.usefixtures("staging")
def test_a_shown_hold_names_the_command_for_its_next_page(
    fcon: Fcon, orders_held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    monkeypatch.setattr(hold_changes, "HOLD_PAGE", 2)
    hold = hold_of(fcon, orders_held)

    _, first = fcon("holds", "show", hold["id"], "--env", "staging")
    [next_page] = [line.split() for line in first.splitlines() if "--from" in line]
    _, second = fcon(*next_page[next_page.index("fcon") + 1 :], "--json")

    assert "2 change(s) shown here: 3 change(s) in all: 0 new, 3 update(s) and 0 delete(s), on 2 page(s)." in first
    assert "To decide the whole hold, every page of it, as it stands now:" in first
    assert "as shown here" not in first
    assert [each["key"] for each in json.loads(second)["hold"]["changes"]] == ["1003"]
    assert commands_in(first)[0][:2] == ["holds", "approve"]


@pytest.mark.usefixtures("staging")
def test_a_hold_that_did_not_change_is_decided_by_the_command_shown(
    fcon: Fcon, orders_held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    hold = hold_of(fcon, orders_held)
    _, shown = fcon("holds", "show", hold["id"], "--env", "staging")

    code, output = fcon(*commands_in(shown)[0])

    assert code == 0 and f"the hold {hold['id']} is approved: " in output


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize("decision", [0, 1], ids=["approve", "reject"])
def test_a_hold_a_change_joined_since_it_was_shown_is_not_decided(
    fcon: Fcon,
    growing: tuple[Ledger, Callable[[], None]],
    make_token: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
    decision: int,
):
    approver(make_token, monkeypatch)
    route, another_joins = growing
    hold = hold_of(fcon, route)
    _, shown = fcon("holds", "show", hold["id"], "--env", "staging")
    another_joins()

    code, output = fcon(*commands_in(shown)[decision])

    assert code != 0 and "changed-by-someone-else" in output
    assert "it changed since it was shown" in output and f"fcon holds show {hold['id']} --env staging" in output
    _, now = fcon("holds", "show", hold["id"], "--env", "staging", "--json")
    waits = json.loads(now)["hold"]
    assert (waits["state"], [each["key"] for each in waits["changes"]]) == ("waiting", ["1001", "1002"])


@pytest.mark.usefixtures("staging")
def test_without_the_version_shown_what_waits_now_is_decided(
    fcon: Fcon,
    growing: tuple[Ledger, Callable[[], None]],
    make_token: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
):
    approver(make_token, monkeypatch)
    route, another_joins = growing
    hold = hold_of(fcon, route)
    another_joins()

    code, output = fcon("holds", "approve", hold["id"], "--env", "staging")

    assert code == 0 and f"the hold {hold['id']} is approved: " in output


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
    assert "--as-shown" not in decided


@pytest.mark.usefixtures("staging")
def test_showing_a_hold_needs_its_id(fcon: Fcon, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch):
    approver(make_token, monkeypatch)

    code, output = fcon("holds", "show", "--env", "staging")

    assert code == 2 and "showing a hold needs its id" in output


# In groups, and deletes apart.


@pytest.fixture
def mixed(store: Store) -> Ledger:
    """A route grouped by department whose one hold is of order 1001, of the dairy, and the delete of 1002."""
    settings = {"approval-group": "department"}
    dataset_id, routes = a_catalog(store, DEFAULT, {"tills": {"settings": settings}})
    route = Ledger(store, DEFAULT, dataset_id, routes["tills"])
    attempt = route.started(route.seal(an_order(1001), an_order(1002)))
    dairy, gone = route.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes
    changes = (
        kept_of(dairy, record={"department": "dairy"}, rule="low", line="amount < 1.00"),
        kept_of(gone, op="delete", record=None, rule="gone", line="any delete"),
    )
    route.take_out(attempt, *(ToHold(change) for change in changes))
    return route


@pytest.mark.usefixtures("staging")
def test_a_hold_is_shown_in_groups_that_a_decision_names(
    fcon: Fcon, mixed: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    hold = hold_of(fcon, mixed)["id"]

    _, by_reason = fcon("holds", "show", hold, "--by", "reason", "--env", "staging")
    _, by_field = fcon("holds", "show", hold, "--by", "field", "--env", "staging")
    [group, *_] = [line.split()[0] for line in by_field.splitlines() if line.startswith("department=")]
    code, output = fcon("holds", "reject", hold, "--group", group, "--reason", "no", "--env", "staging")

    assert any(line.split() == ["low", "amount", "<", "1.00", "1"] for line in by_reason.splitlines())
    assert "WHICH IS" in by_field
    assert code == 0 and "1 change(s) still wait." in output


@pytest.mark.usefixtures("staging")
def test_a_hold_its_route_does_not_group_says_so(
    fcon: Fcon, orders_held: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)

    _, output = fcon("holds", "show", hold_of(fcon, orders_held)["id"], "--by", "field", "--env", "staging")

    assert "It is not shown by field: the route names no group field, or too many changes wait." in output


@pytest.mark.usefixtures("staging")
def test_deletes_are_approved_apart_unless_the_hold_is_approved_as_shown(
    fcon: Fcon, mixed: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    hold = hold_of(fcon, mixed)
    asked = ["holds", "approve", hold["id"], "--reason", "sold out", "--env", "staging"]

    refused, said = fcon(*asked)
    only, changes = fcon(*asked, "--kind", "changes", "--as-shown", str(hold["row_version"]))

    assert refused != 0 and "mixed-approval" in said and "--kind changes --kind deletes" in said
    assert only == 0 and "1 change(s) still wait." in changes


@pytest.mark.usefixtures("staging")
def test_a_hold_approved_as_shown_takes_its_deletes_too(
    fcon: Fcon, mixed: Ledger, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    approver(make_token, monkeypatch)
    hold = hold_of(fcon, mixed)
    as_shown = ["--as-shown", str(hold["row_version"]), "--reason", "sold out"]

    code, output = fcon("holds", "approve", hold["id"], *as_shown, "--env", "staging")

    assert code == 0 and f"the hold {hold['id']} is approved" in output
