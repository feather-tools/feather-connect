"""Tests of `fcon settings show|set|clear|list` (catalog-and-settings, the command line's contract).

They act as `system:cli` in the tenant `default`; every refusal goes through the error helper, exit code 2.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from fcon_cli.main import main
from fcon_server.store.clock import SystemClock
from fcon_server.store.migrate import upgrade

pytestmark = pytest.mark.database

ORDERS = "shop-flows.orders"
DATASET_SETTINGS = (
    "  A dataset's settings: look-back, full-comparison-schedule, batch-size, tries, time-limit, readiness-interval,"
    " late-data, schema-changes, alert-when-stale-after, keep-records, keep-versions, fetch-batch-size, fetch-tries,"
    " fetch-time-limit, retry-for, keep-events"
)
NEEDS_A_REASON = [
    "error: shop-flows.orders was not changed: a protected environment needs a reason for every change.",
    "  Say why with --reason.",
]


@pytest.fixture
def database(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    """An upgraded database of the test's own where shop-flows 1.0 is recorded, named by FCON_DATABASE_URL."""
    upgrade(empty_database_url, SystemClock())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    monkeypatch.delenv("FCON_PROTECTED", raising=False)
    record(shop())
    yield empty_database_url


def shop(version: str = "1.0", **groups: object) -> dict[str, Any]:
    """The contract's example package version, its dataset's code giving a look-back of 1d and a batch size."""
    return {
        "package": "shop-flows",
        "version": version,
        "flows": [{"name": "shop-flows.daily"}],
        "datasets": [{"name": ORDERS, "key": ["order_id"], "settings": {"look-back": "1d", "batch-size": 5000}}],
        "routes": [{"name": "shop-flows.orders-to-crm", "dataset": ORDERS}],
    } | groups


def record(data: object) -> None:
    Path("shop.json").write_text(json.dumps(data), encoding="utf-8")
    assert main(["catalog", "record", "shop.json"]) == 0


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = main(["settings", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def protect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FCON_PROTECTED", "on")


# -- show -------------------------------------------------------------------


def test_show_names_the_entry_and_its_package_version(database: str, capsys: pytest.CaptureFixture[str]):
    code, out, _ = run(capsys, "show", ORDERS)

    assert (code, out.splitlines()[0]) == (0, "shop-flows.orders, a dataset of shop-flows 1.0")


def test_show_gives_every_setting_in_force_by_layer(database: str, capsys: pytest.CaptureFixture[str]):
    lines = run(capsys, "show", ORDERS)[1].splitlines()

    assert (lines[1], lines[2], lines[4], lines[5]) == (
        "SETTING                   VALUE  SET BY   CHANGED  NOTE",
        "look-back                 1d     code",
        "batch-size                5000   code",
        "tries                     6      default",
    )


def test_show_gives_who_changed_an_operators_value_and_when(database: str, capsys: pytest.CaptureFixture[str]):
    run(capsys, "set", ORDERS, "look-back", "3d")

    lines = run(capsys, "show", ORDERS)[1].splitlines()

    assert re.fullmatch(r"SETTING {19}VALUE  SET BY    CHANGED +NOTE", lines[1])
    assert re.fullmatch(
        r"look-back {17}3d {5}operator  system:cli, \d{4}-\d\d-\d\d \d\d:\d\d UTC  the code's is 1d", lines[2]
    )


def test_show_gives_each_rows_schedule_of_a_flow_over_a_table(database: str, capsys: pytest.CaptureFixture[str]):
    flow: dict[str, object] = {
        "name": "shop-flows.sales",
        "settings": {"schedule": "none"},
        "slices": [{"values": {"store": "store-01"}, "schedule": "5 * * * *"}],
    }
    record(shop("1.1", flows=[flow]))

    lines = run(capsys, "show", "shop-flows.sales")[1].splitlines()

    assert any(re.fullmatch(r"schedule \(store-01\) +5 \* \* \* \* +code", line) for line in lines)


def test_show_lists_every_setting_of_the_kind(database: str, capsys: pytest.CaptureFixture[str]):
    assert len(run(capsys, "show", ORDERS)[1].splitlines()) == 2 + 16


def test_show_says_an_entry_is_no_longer_in_the_code(database: str, capsys: pytest.CaptureFixture[str]):
    record(shop("2.0", datasets=[]))

    assert run(capsys, "show", ORDERS)[1].splitlines()[0] == (
        "shop-flows.orders, a dataset no longer in the code (last in shop-flows 1.0)"
    )


def test_show_refuses_an_unknown_name(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "show", "shop-flows.nope")

    assert (code, err.splitlines()) == (
        2,
        ["error: no flow, dataset or route is named shop-flows.nope.", "  fcon catalog list shows the names."],
    )


# -- set --------------------------------------------------------------------


def test_set_says_what_was_set(database: str, capsys: pytest.CaptureFixture[str]):
    assert run(capsys, "set", ORDERS, "look-back", "3d")[:2] == (0, "set the look-back of shop-flows.orders to 3d.\n")


def test_set_to_the_same_value_says_it_is_already(database: str, capsys: pytest.CaptureFixture[str]):
    run(capsys, "set", ORDERS, "look-back", "3d")

    assert run(capsys, "set", ORDERS, "look-back", "3d")[:2] == (
        0,
        "the look-back of shop-flows.orders is 3d already.\n",
    )


def test_set_writes_the_reason_on_the_audit_record(database: str, capsys: pytest.CaptureFixture[str]):
    run(capsys, "set", ORDERS, "look-back", "3d", "--reason", "the source is late")

    with psycopg.connect(database) as connection:
        rows = connection.execute(
            "SELECT created_by, reason FROM fcon.audit WHERE table_name = 'fcon.operator_setting'"
        ).fetchall()
    assert rows == [("system:cli", "the source is late")]


def test_set_refuses_a_setting_the_code_decides(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "set", ORDERS, "key", "id")

    assert (code, err.splitlines()) == (
        2,
        ["error: the key of shop-flows.orders is decided by the code, not by a setting.", DATASET_SETTINGS],
    )


def test_set_refuses_an_unknown_setting(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "set", ORDERS, "colour", "blue")

    assert (code, err.splitlines()) == (2, ["error: a dataset has no setting named colour.", DATASET_SETTINGS])


def test_set_refuses_a_wrong_value(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "set", ORDERS, "look-back", "three days")

    assert (code, err.splitlines()) == (
        2,
        ['error: "three days" is not a look-back.', "  A look-back is a length of time, such as 3d or 12h."],
    )


def test_set_refuses_an_unknown_name(database: str, capsys: pytest.CaptureFixture[str]):
    assert run(capsys, "set", "shop-flows.nope", "look-back", "3d")[2].splitlines()[0] == (
        "error: no flow, dataset or route is named shop-flows.nope."
    )


def test_set_refuses_a_name_no_longer_in_the_code(database: str, capsys: pytest.CaptureFixture[str]):
    record(shop("2.0", datasets=[]))

    code, _, err = run(capsys, "set", ORDERS, "look-back", "3d")

    assert (code, err.splitlines()) == (
        2,
        ["error: shop-flows.orders is no longer in the code; its values can be cleared, not set."],
    )


def test_set_in_a_protected_environment_needs_a_reason(
    database: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    protect(monkeypatch)

    code, _, err = run(capsys, "set", ORDERS, "look-back", "3d")

    assert (code, err.splitlines()) == (2, NEEDS_A_REASON)


def test_set_in_a_protected_environment_takes_a_reason(
    database: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    protect(monkeypatch)

    assert run(capsys, "set", ORDERS, "look-back", "3d", "--reason", "late")[0] == 0


# -- clear ------------------------------------------------------------------


def test_clear_says_the_codes_value_is_in_force(database: str, capsys: pytest.CaptureFixture[str]):
    run(capsys, "set", ORDERS, "look-back", "3d")

    assert run(capsys, "clear", ORDERS, "look-back")[:2] == (
        0,
        "cleared the look-back of shop-flows.orders; the code's 1d is in force.\n",
    )


def test_clear_says_the_default_is_in_force(database: str, capsys: pytest.CaptureFixture[str]):
    run(capsys, "set", ORDERS, "tries", "5")

    assert run(capsys, "clear", ORDERS, "tries")[:2] == (
        0,
        "cleared the tries of shop-flows.orders; the default 6 is in force.\n",
    )


def test_clear_without_an_operator_value_says_so(database: str, capsys: pytest.CaptureFixture[str]):
    assert run(capsys, "clear", ORDERS, "look-back")[:2] == (
        0,
        "the look-back of shop-flows.orders has no operator value.\n",
    )


def test_clear_refuses_an_unknown_setting(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "clear", ORDERS, "colour")

    assert (code, err.splitlines()) == (2, ["error: a dataset has no setting named colour.", DATASET_SETTINGS])


def test_clear_refuses_an_unknown_name(database: str, capsys: pytest.CaptureFixture[str]):
    assert run(capsys, "clear", "shop-flows.nope", "look-back")[2].splitlines()[0] == (
        "error: no flow, dataset or route is named shop-flows.nope."
    )


def test_clear_in_a_protected_environment_needs_a_reason(
    database: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    run(capsys, "set", ORDERS, "look-back", "3d")
    protect(monkeypatch)

    code, _, err = run(capsys, "clear", ORDERS, "look-back")

    assert (code, err.splitlines()) == (2, NEEDS_A_REASON)


def test_clear_in_a_protected_environment_takes_a_reason(
    database: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    run(capsys, "set", ORDERS, "look-back", "3d")
    protect(monkeypatch)

    assert run(capsys, "clear", ORDERS, "look-back", "--reason", "back to the code's")[0] == 0


# -- list -------------------------------------------------------------------


def test_list_shows_every_operator_value_flagged_when_no_longer_in_the_code(
    database: str, capsys: pytest.CaptureFixture[str]
):
    run(capsys, "set", ORDERS, "look-back", "3d")
    run(capsys, "set", "shop-flows.daily", "tries", "5")
    record(shop("2.0", datasets=[]))

    assert run(capsys, "list")[:2] == (
        0,
        (
            "NAME               SETTING    VALUE  NOTE\n"
            "shop-flows.daily   tries      5\n"
            "shop-flows.orders  look-back  3d     no longer in the code\n"
        ),
    )


def test_an_empty_list_says_so(database: str, capsys: pytest.CaptureFixture[str]):
    assert run(capsys, "list")[:2] == (0, "no operator values yet.\n")


def test_switching_on_a_flow_waiting_for_another_packages_off_flow_names_it(
    database: str, capsys: pytest.CaptureFixture[str]
):
    """R2.20 (package-switch, design decision 5)."""
    stock = {
        "package": "stock-flows",
        "version": "2.0",
        "flows": [{"name": "stock-flows.stock-feed", "dataset": "stock-flows.stock"}],
        "datasets": [],
        "routes": [],
    }
    record(stock)
    waiting = {
        "name": "shop-flows.daily",
        "dataset": ORDERS,
        "ready": {"datasets": [{"dataset": "stock-flows.stock", "route": None}], "period": "day"},
    }
    record(shop("1.1", flows=[waiting]))

    code, _, err = run(capsys, "set", "shop-flows.daily", "on", "on")

    assert (code, err.splitlines()) == (
        2,
        [
            "error: shop-flows.daily waits for the data of stock-flows.stock-feed, which is off.",
            "  Switch on the flow it waits for first, or leave this flow off.",
        ],
    )


def test_a_comparisons_schedule_on_a_dataset_that_declares_none_says_where_it_comes_from(
    database: str, capsys: pytest.CaptureFixture[str]
):
    """Several triggers, design decision 2."""
    code, _, err = run(capsys, "set", ORDERS, "full-comparison-schedule", "0 3 * * *")

    refused = (
        "the dataset shop-flows.orders declares no full comparison: its code gives no compare=Compare(schedule=...)"
    )
    fix = "Give the dataset compare=Compare(schedule=...) in its code; a pushed dataset takes its flow's schedule."
    assert (code, err.splitlines()) == (2, [f"error: {refused}.", f"  {fix}"])


# -- a route's approval (approval-gate, design decision 5) -------------------

TILLS = "shop-flows.tills"
FREE = "approval-rule.no-free-items"


def tills(
    version: str = "1.1", *, free: str = "price < 1.00", write_mode: str = "upsert", **rules: str
) -> dict[str, Any]:
    """A package version whose route requires approval of free items; `rules` are more of its rules, by name."""
    route = {
        "name": TILLS,
        "dataset": ORDERS,
        "write_mode": write_mode,
        "settings": {FREE: free, "approval-rule.price-moves": "price change > 30%"}
        | {f"approval-rule.{name}": rule for name, rule in rules.items()},
        "approval_required": {"rules": ["no-free-items"], "mass_delete": False},
    }
    return shop(version, routes=[route])


def note_of(capsys: pytest.CaptureFixture[str], setting: str) -> list[str]:
    """The columns `fcon settings show` prints of the route's setting, after its name."""
    lines = run(capsys, "show", TILLS)[1].splitlines()
    return next(re.split(r" {2,}", line)[1:] for line in lines if line.startswith(f"{setting} "))


def test_show_gives_the_flows_own_limit_beside_the_operators(database: str, capsys: pytest.CaptureFixture[str]):
    record(tills())
    run(capsys, "set", TILLS, "approval-rule.price-moves", "price change > 20%")

    shown = note_of(capsys, "approval-rule.price-moves")

    assert (shown[0], shown[1], shown[-1]) == (
        "price change > 20%",
        "operator",
        "the code's is price change > 30%",
    )


def test_show_says_which_rule_the_code_requires(database: str, capsys: pytest.CaptureFixture[str]):
    record(tills())

    assert note_of(capsys, FREE) == ["price < 1.00", "code", "required by the code"]


def test_show_says_when_an_operators_value_is_too_loose_to_apply(database: str, capsys: pytest.CaptureFixture[str]):
    record(tills())
    run(capsys, "set", TILLS, FREE, "price < 2.00")
    record(tills("1.2", free="price < 5.00"))

    assert note_of(capsys, FREE) == [
        "price < 5.00",
        "code",
        "required by the code; the operator's, price < 2.00, is looser",
    ]


def test_show_says_when_an_operators_change_to_a_precondition_lapsed_with_it(
    database: str, capsys: pytest.CaptureFixture[str]
):
    record(tills(clearance="flow code"))
    run(capsys, "set", TILLS, "approval-rule.clearance", "flow code, hold group")
    record(tills("1.2"))

    assert note_of(capsys, "approval-rule.clearance") == [
        "off",
        "default",
        "the operator's, flow code, hold group, no longer applies: the flow has no such precondition now",
    ]


def test_show_says_a_route_that_replaces_slices_waits_whole(database: str, capsys: pytest.CaptureFixture[str]):
    record(tills(write_mode="replace_slice"))

    assert note_of(capsys, "approval") == [
        "exceptions",
        "default",
        "the whole delivery waits when anything in it must: the route replaces whole slices",
    ]


def test_set_refuses_to_loosen_what_the_code_requires(database: str, capsys: pytest.CaptureFixture[str]):
    record(tills())

    code, _, err = run(capsys, "set", TILLS, FREE, "price < 0.50")

    assert (code, err.splitlines()) == (
        2,
        [
            f"error: the {FREE} cannot be 'price < 0.50': the flow requires at least 'price < 1.00'.",
            "  Give one at least as strict; asking for less needs a new version of the flow.",
        ],
    )


def test_a_routes_settings_name_the_rules_an_operator_may_add(database: str, capsys: pytest.CaptureFixture[str]):
    record(tills())

    _, _, err = run(capsys, "set", TILLS, "approval-rule.Price", "any new")

    assert err.splitlines()[0] == "error: a route has no setting named approval-rule.Price."
    assert err.splitlines()[1].endswith(
        "keep-answers, call-priority, and approval-rule.<name>, its name a letter, then up to 63 of a-z, 0-9 and -,"
        " such as price-moves"
    )
