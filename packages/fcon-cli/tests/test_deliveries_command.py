"""Tests of the delivery ledger's read-only `fcon data` commands: deliveries, follow, set-aside and waiting (#36).

They read the database FCON_DATABASE_URL names, here the session's, in the tenant `default`. Each
test makes a route of its own and sets its ledger up through the server's own functions, as a
worker would leave it (`server_kit`, `delivery_kit`): only workers deliver, and every move of a
delivery is the server's (`fcon deliveries`, tested in test_deliveries_server_command.py).
"""

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest
from delivery_kit import UNKNOWN, answer, remove_held
from server_kit import Ledger, a_catalog, an_order

from fcon_server.delivery import listing, starting
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

DEFAULT = Context(request_tenant(), "system:test", "test-data-deliveries")
type Fcon = Callable[..., tuple[int, str]]


@pytest.fixture
def erp(store: Store, database_url: str, monkeypatch: pytest.MonkeyPatch) -> Ledger:
    """A route of a dataset by day of its own, in the tenant `default` of the database `fcon data` reads."""
    monkeypatch.setenv("FCON_DATABASE_URL", database_url)
    dataset_id, routes = a_catalog(store, DEFAULT, {"erp": {}})
    return Ledger(store, DEFAULT, dataset_id, routes["erp"])


def name_of(route: Ledger) -> str:
    return route.run(lambda tx: listing.route_name(tx, route.route_id))


def as_json(output: str) -> Any:
    return json.loads(output)


def test_the_deliveries_as_text_say_each_ones_kind_and_state(fcon: Fcon, erp: Ledger):
    delivery_id = erp.seal(an_order(1001))

    code, output = fcon("data", "deliveries", name_of(erp))

    assert code == 0, output
    assert f"{delivery_id}  " in output and "commit 1  live  waiting" in output


def test_the_deliveries_as_json_give_each_ones_state(fcon: Fcon, erp: Ledger):
    delivery_id = erp.seal(an_order(1001))
    answer(erp, delivery_id)

    code, output = fcon("data", "deliveries", name_of(erp), "--json")

    assert code == 0, output
    assert [(each["id"], each["state"]) for each in as_json(output)["deliveries"]] == [(str(delivery_id), "applied")]


def test_the_deliveries_as_json_give_when_the_route_started(fcon: Fcon, erp: Ledger):
    erp.seal(an_order(1001))
    erp.run(lambda tx: starting.start_route(tx, erp.route_id, "added"))

    code, output = fcon("data", "deliveries", name_of(erp), "--json")

    [start] = as_json(output)["starts"]
    assert (code, start["reason"], datetime.fromisoformat(start["at"]).tzinfo is not None) == (0, "added", True)


def test_a_record_is_followed_to_the_destination(fcon: Fcon, erp: Ledger):
    answer(erp, erp.seal(an_order(1001)))

    code, output = fcon("data", "follow", "1001", "--route", name_of(erp), "--json")
    as_text = fcon("data", "follow", "1001", "--route", name_of(erp))[1]

    assert (code, as_json(output)["answer"]["dest_id"]) == (0, "W-1001")
    assert "W-1001" in as_text


def test_a_refused_record_is_listed_as_set_aside_saying_why(fcon: Fcon, erp: Ledger):
    answer(erp, erp.seal(an_order(1001)), "1001")

    [record] = as_json(fcon("data", "set-aside", name_of(erp), "--json")[1])["set_aside"]
    code, output = fcon("data", "set-aside", name_of(erp))

    assert (record["key"], record["reason"], record["state"]) == ("1001", UNKNOWN, "open")
    assert code == 0 and f"{record['id']}  1001  open  {UNKNOWN}" in output


def test_a_record_taken_out_for_approval_is_listed_as_waiting(fcon: Fcon, erp: Ledger):
    remove_held(erp, "1001")

    [record] = as_json(fcon("data", "waiting", name_of(erp), "--json")[1])["waiting"]
    code, output = fcon("data", "waiting", name_of(erp))

    assert (record["key"], record["waits_for"]) == ("1001", "approval")
    assert code == 0 and f"{record['id']}  1001  approval  {record['state']}" in output


def test_a_route_the_catalog_has_not_is_answered_as_a_json_error_when_asked_for_json(fcon: Fcon, erp: Ledger):
    code, output = fcon("data", "set-aside", f"{name_of(erp)}-nowhere", "--json")

    assert code == 2
    assert as_json(output)["error"]["what"] == f"no route named {name_of(erp)}-nowhere"


def test_an_unknown_route_is_not_found(fcon: Fcon, erp: Ledger):
    code, output = fcon("data", "deliveries", f"{name_of(erp)}-nowhere")

    assert code == 2 and f"no route named {name_of(erp)}-nowhere" in output


@pytest.mark.parametrize("gone", ["deliver", "replay", "reverse", "dismiss", "xref"])
def test_no_data_command_changes_a_delivery(fcon: Fcon, gone: str):
    code, output = fcon("data", gone, "shop-flows.warehouse")

    assert code == 2 and "invalid choice" in output
