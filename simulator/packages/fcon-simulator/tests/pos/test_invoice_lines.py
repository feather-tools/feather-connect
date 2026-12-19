"""Tests of one invoice read alone, with its line items (design decision 8, B7).

`GET /api/v1/invoices/{invoice_id}` serves the invoice as the list does, with its `line_items`;
an id POS 1 does not serve is 404, code 1002. The starting invoices sell the starting items; each
invoice added sells items POS 1 holds, drawn from the seed; the lines are kept with the state,
again after a reset, across a restart, and forgotten with their invoice. Spec: pos-simulator,
"One invoice with its line items" and "A new invoice sells the items POS 1 holds".
"""

import random
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pos_calls import Clock, Program

from fcon_simulator.kit import Setting, SystemState
from fcon_simulator.pos import system
from fcon_simulator.pos.invoices import INVOICES
from fcon_simulator.pos.lines import KEPT, STARTING_ITEMS, STARTING_LINES
from fcon_simulator.store import Store

FIRST = "460000000000001"
ADDED = "460000000000006"  # the first invoice automatic mode's maker makes


def invoice(program: Program, invoice_id: str) -> dict[str, Any]:
    answer = program.call("GET", f"invoices/{invoice_id}")
    assert answer.status_code == 200, answer.text
    return answer.json()


def lines(program: Program, invoice_id: str) -> list[dict[str, Any]]:
    return invoice(program, invoice_id)["invoice"]["line_items"]


def add_invoice(pos: SystemState) -> None:
    pos.add("invoices", INVOICES.make(random.Random(1), 1))


def test_one_invoice_is_served_with_its_line_items(signed_in: Program):
    assert invoice(signed_in, FIRST) == {
        "code": 0,
        "message": "success",
        "invoice": {
            "invoice_id": FIRST,
            "invoice_number": "INV-000001",
            "date": "2027-01-04",
            "customer_name": "Asha Traders",
            "total": 1250.0,
            "currency_code": "INR",
            "status": "paid",
            "last_modified_time": "2027-01-04T09:30:00+00:00",
            "line_items": [
                {"item_id": "460000000100001", "sku": "FG-1001", "name": "Espresso machine", "quantity": 1,
                 "rate": 1000.0, "item_total": 1000.0},
                {"item_id": "460000000100005", "sku": "FG-1005", "name": "Descaling kit", "quantity": 2,
                 "rate": 125.0, "item_total": 250.0},
            ],
        },
    }  # fmt: skip


def test_each_starting_invoices_lines_add_up_to_its_total(pos: SystemState, signed_in: Program):
    for entry in pos.entries("invoices"):
        sold = sum(Decimal(str(line["item_total"])) for line in lines(signed_in, str(entry["invoice_id"])))
        assert sold == Decimal(str(entry["total"])), entry


@pytest.mark.parametrize("invoice_id", ["460000000099999", "INV-000001", "-1"])
def test_an_invoice_pos_1_does_not_hold_is_not_found(signed_in: Program, invoice_id: str):
    answer = signed_in.call("GET", f"invoices/{invoice_id}")

    assert (answer.status_code, answer.json()) == (404, {"code": 1002, "message": "Invoice does not exist."})


def test_one_invoice_is_read_only_with_an_access_token(program: Program):
    answer = program.call("GET", f"invoices/{FIRST}")

    assert (answer.status_code, answer.json()["code"]) == (401, 57)


def test_one_invoice_is_read_only_in_the_poss_organization(signed_in: Program):
    answer = signed_in.call("GET", f"invoices/{FIRST}", params={"organization_id": "60002"})

    assert (answer.status_code, answer.json()["code"]) == (400, 6041)


def test_a_deleted_invoice_is_not_found_and_its_lines_are_forgotten(signed_in: Program, pos: SystemState):
    pos.delete("invoices", FIRST)

    assert signed_in.call("GET", f"invoices/{FIRST}").status_code == 404
    assert FIRST not in pos.kept(KEPT)


def test_the_data_faults_apply_to_one_invoice_as_to_the_list(signed_in: Program, pos: SystemState):
    pos.set_scenario("field-added", Setting(on=True))

    assert invoice(signed_in, FIRST)["invoice"]["added_field"] == "added by the simulator"


def test_an_invoice_held_back_while_late_rows_are_on_is_not_found(signed_in: Program, pos: SystemState):
    pos.set_scenario("late-rows", Setting(on=True))

    assert signed_in.call("GET", f"invoices/{FIRST}").status_code == 404


def test_a_change_to_an_invoice_leaves_its_lines(signed_in: Program, pos: SystemState):
    before = lines(signed_in, FIRST)
    pos.change("invoices", FIRST, {"total": "1500.00"})

    assert lines(signed_in, FIRST) == before


def test_an_invoice_added_sells_the_items_pos_1_holds_at_their_rates(signed_in: Program, pos: SystemState):
    created = signed_in.call("POST", "items", body={"name": "Masala tea", "sku": "TEA-001", "rate": 120}).json()
    add_invoice(pos)

    [line] = lines(signed_in, ADDED)

    assert (line["item_id"], line["sku"], line["name"], line["rate"]) == (
        created["item"]["item_id"],
        "TEA-001",
        "Masala tea",
        120.0,
    )
    assert line["item_total"] == 120.0 * line["quantity"]


def test_an_invoice_added_while_pos_1_holds_no_item_sells_starting_items(signed_in: Program, pos: SystemState):
    add_invoice(pos)

    sold = lines(signed_in, ADDED)

    skus = [line["sku"] for line in sold]
    assert 1 <= len(sold) <= 3 and len(set(skus)) == len(skus)
    assert set(skus) <= {item["sku"] for item in STARTING_ITEMS}
    assert all(1 <= line["quantity"] <= 5 for line in sold)


def test_the_same_seed_draws_the_same_lines(clock: Clock):
    drawn: list[object] = []
    for _ in range(2):
        pos = SystemState(system(), clock=clock)
        program = Program(TestClient(pos.system.app(pos)))
        program.sign_in()
        add_invoice(pos)
        drawn.append(lines(program, ADDED))

    assert drawn[0] == drawn[1]


def test_an_invoice_added_draws_its_lines_once_however_many_apps_are_built(clock: Clock):
    once, twice = SystemState(system(), clock=clock), SystemState(system(), clock=clock)
    once.system.app(once)
    twice.system.app(twice)
    twice.system.app(twice)

    add_invoice(once)
    add_invoice(twice)

    assert once.kept(KEPT)[ADDED] == twice.kept(KEPT)[ADDED]
    assert once.rng.getstate() == twice.rng.getstate()


def test_a_reset_forgets_the_lines_added_and_keeps_the_starting_ones_again(signed_in: Program, pos: SystemState):
    add_invoice(pos)
    pos.reset()

    assert sorted(pos.kept(KEPT)) == sorted(STARTING_LINES)
    assert lines(signed_in, FIRST)[0]["sku"] == "FG-1001"


def test_the_lines_are_there_after_a_restart(clock: Clock, tmp_path: Path):
    store = Store(str(tmp_path / "simulator.sqlite3"))
    before = SystemState(system(), clock=clock, store=store)
    before.system.app(before)
    add_invoice(before)
    added = before.kept(KEPT)[ADDED]

    after = SystemState(system(), clock=clock, store=store)
    program = Program(TestClient(after.system.app(after)))
    program.sign_in()
    served = lines(program, ADDED)
    store.close()

    assert [line["sku"] for line in served] == [line["sku"] for line in added]  # type: ignore[index]
