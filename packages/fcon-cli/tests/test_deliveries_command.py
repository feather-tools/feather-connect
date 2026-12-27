"""Tests of `fcon data deliver` and the delivery ledger's `fcon data` commands (delivery-ledger, #36).

Each test has an upgraded database of its own, named by FCON_DATABASE_URL, and a project of its own
written in its folder: the dataset `orders` (key `order_id`) with the route `warehouse`, and the
dataset `lines` with the route `line-posts`, the child of `warehouse` by `order_id`. The warehouse keeps
what it is sent in `sent.jsonl`; marker files make it misbehave. The catalog is recorded from the
project's own declarations; records are read with `fcon data read`.
"""

import json
import logging
import os
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from fcon_cli import delivering
from fcon_cli.main import main
from fcon_cli.project.findings import Report
from fcon_cli.project.layout import importing, load
from fcon_sdk import import_declarations
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.catalog import catalog_definitions
from fcon_sdk.changes import Change, ChangeBlock
from fcon_sdk.core.sending import outcomes_of
from fcon_sdk.testing import MemoryDestination
from fcon_sdk.values import Partition
from fcon_server.catalog import operator_settings
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.data.blocks import decode_records
from fcon_server.data.lookups import PinnedLookups
from fcon_server.data.snapshot import SnapshotError
from fcon_server.delivery import sending as server_sending
from fcon_server.delivery.order import Started
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.errors import BusyError, ChangedBySomeoneElseError
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database

WAREHOUSE, LINES = "shop-flows.warehouse", "shop-flows.line-posts"
SECRET = "s3cret-value-of-the-warehouse"

_MODULE = '''"""Orders and their lines, to a warehouse that keeps what it is sent in sent.jsonl."""

import json
import time
from pathlib import Path
from uuid import UUID

import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

FOLDER = Path(__file__).parents[2]


class WarehouseSettings(fc.Settings):
    """The warehouse's key."""

    key: fc.Secret = fc.Secret("warehouse_key")


def _marker(name):
    return (FOLDER / name).exists()


class Warehouse(fc.Destination):
    """Posts each change; markers make it misbehave."""

    repeat_safe = "search_first"
    settings = WarehouseSettings
    deletes = "skip" if _marker("keep-deleted") else "apply"

    def current(self, ctx, changes):
        if _marker("cannot-read"):
            raise fc.Retry(reason="busy reading")
        return {change.change_id: {"order_id": 1001, "amount": 5} for change in changes}

    def find(self, ctx, change):
        return fc.Outcome("applied", dest_id="W-found") if _marker("found") else None

    def write(self, ctx, block):
        if _marker("slow"):
            time.sleep(0.3)
        if _marker("down"):
            raise ConnectionError("the warehouse could not be reached")
        if _marker("retry"):
            raise fc.Retry(reason="busy")
        if _marker("fail"):
            raise fc.Fail("refused with the key " + ctx.settings.key.reveal())
        if _marker("bug"):
            raise ValueError()
        outcomes = {}
        with (FOLDER / "sent.jsonl").open("a", encoding="utf-8") as sent:
            for change in block.changes:
                seen = {"route": self.name, "kind": block.kind, "key": change.key}
                deleted = {"op": "delete"} if change.op == "delete" else {}
                noted = {"note": change.record["note"]} if change.record and "note" in change.record else {}
                sent.write(json.dumps(seen | deleted | noted) + "\\n")
                status = "refused" if _marker("refuse-" + change.key) else "applied"
                outcomes[change.change_id] = fc.Outcome(status, dest_id="W-" + change.key, reason="no such sku")
        return fc.Outcomes(outcomes)

    def reverse(self, ctx, block):
        with (FOLDER / "sent.jsonl").open("a", encoding="utf-8") as sent:
            for change in block.changes:
                sent.write(json.dumps({"route": self.name, "kind": "reversed", "key": change.key}) + "\\n")
        return fc.Outcomes.all_applied(block)


orders = fc.Dataset("orders", source=MemorySource(key="order_id"), key="order_id", change=fc.Full())
lines = fc.Dataset("lines", source=MemorySource(key="line_id"), key="line_id", change=fc.Full())
orders_flow = fc.Flow("orders-out", orders, to=[fc.Route(Warehouse("warehouse"), name="warehouse")])
warehouse = orders_flow.route("warehouse")


@warehouse.transform
def per_line(change, ctx):
    """With the marker "split", one piece per line (one with "one-line"); a delete goes by the order's customer."""
    if not _marker("split"):
        return change
    if change.op == "delete":
        return fc.Change(change.change_id, "delete", change.record["customer"], change.record, change.idem_key)
    lines = 1 if _marker("one-line") else 2
    return [
        fc.Change(change.change_id, "upsert", f"{change.key}-{n}", {**change.record, "line": n}, change.idem_key)
        for n in range(1, lines + 1)
    ]


@warehouse.transform
def broken(change, ctx):
    """With the marker "broken-transform", a route transform's programming error."""
    if _marker("broken-transform"):
        raise TypeError("order " + change.key + " cannot be shaped")
    return change


@warehouse.transform
def noted(change, ctx):
    """With the marker "noted", the note of the order's line, looked up in the dataset "lines" (or "nowhere")."""
    if not _marker("noted") or change.op == "delete":
        return change
    line = ctx.lookup("nowhere" if _marker("nowhere") else "lines").get(str(change.record["line_id"]))
    return fc.Change(change.change_id, change.op, change.key, {**change.record, "note": line["note"]}, change.idem_key)
lines_flow = fc.Flow(
    "lines-out",
    lines,
    to=[fc.Route(Warehouse("line-posts"), name="line-posts", parent=fc.ParentRoute(orders, "warehouse", "order_id"))],
)
'''


_PRECONDITION = '''

@warehouse.needs_approval
def big_order(change):
    """An order of more than 100 pieces."""
    return change.op == "upsert" and change.record.get("pieces", 0) > 100
'''


def record_catalog(folder: Path, database_url: str, version: str = "1.0.0") -> None:
    """Records the project's declarations in the catalog as that version of its package."""
    project = load(folder, Report("test"))
    with importing(project):
        definitions = catalog_definitions(import_declarations(project.module), package="shop-flows", version=version)
    store = Store(OneConnectionEach(database_url, "test"), SystemClock(), new_id)
    caller = Caller(Context(tenant_id="default", actor="system:test", request_id="test"), Role.OPERATOR)
    record(store, caller, read_definitions(definitions))


@pytest.fixture
def project(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """The project's folder, the current one, its catalog recorded in a database of the test's own."""
    upgrade(empty_database_url, SystemClock())
    folder = tmp_path / "shop-flows"
    module = folder / "src" / "shop_flows"
    module.mkdir(parents=True)
    (folder / "pyproject.toml").write_text('[project]\nname = "shop-flows"\nversion = "1.0.0"\n', encoding="utf-8")
    (folder / "fcon.toml").write_text("contract = 1\n", encoding="utf-8")
    (folder / "fcon.local.toml").write_text(f'[secrets]\nwarehouse_key = "{SECRET}"\n', encoding="utf-8")
    (module / "__init__.py").write_text(_MODULE, encoding="utf-8")
    record_catalog(folder, empty_database_url)
    monkeypatch.chdir(folder)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    monkeypatch.setattr(os, "environ", dict(os.environ))  # deliver takes the address out: never the session's own

    # The setup reads orders and lines with `fcon data read`, which the product refuses for a dataset a flow
    # reads (newest-version-wins, decision 6): a test way in, never a flag of the product (the owner, 26-Dec-2026).
    def no_check(*_: object) -> None:
        """Reads on, whatever flow reads the dataset."""

    monkeypatch.setattr("fcon_cli.data._refuse_in", no_check)
    yield folder


type Fcon = Callable[..., tuple[int, str, str]]


@pytest.fixture
def fcon(capsys: pytest.CaptureFixture[str]) -> Fcon:
    """Runs `fcon` with the arguments; gives its exit code, stdout and stderr."""

    def run(*arguments: str) -> tuple[int, str, str]:
        address = os.environ.get("FCON_DATABASE_URL")
        code = main(list(arguments))
        if address is not None:
            os.environ["FCON_DATABASE_URL"] = address  # the next command finds the database again
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


def read(fcon: Fcon, folder: Path, dataset: str, *records: dict[str, object], options: tuple[str, ...] = ()) -> None:
    path = folder / f"read-{len(list(folder.glob('read-*')))}.jsonl"
    path.write_text("".join(json.dumps(each) + "\n" for each in records), encoding="utf-8")
    key = "line_id" if dataset == "lines" else "order_id"
    code, _, err = fcon("data", "read", f"shop-flows.{dataset}", str(path), "--key", key, *options)
    assert code == 0, err


def deliveries(fcon: Fcon, route: str = WAREHOUSE) -> list[dict[str, Any]]:
    code, out, err = fcon("data", "deliveries", route, "--json")
    assert code == 0, err
    found: list[dict[str, Any]] = json.loads(out)["deliveries"]
    return found


def sent(folder: Path) -> list[dict[str, str]]:
    path = folder / "sent.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def a_listing(fcon: Fcon, command: str, route: str = WAREHOUSE) -> list[dict[str, Any]]:
    code, out, err = fcon("data", command, route, "--json")
    assert code == 0, err
    found: list[dict[str, Any]] = json.loads(out)
    return found


# -- what waits for approval ---------------------------------------------------------------


def set_setting(name: str, value: str) -> None:
    """An operator's value of a setting of the route `warehouse`."""
    store = Store(OneConnectionEach(os.environ["FCON_DATABASE_URL"], "test"), SystemClock(), new_id)
    caller = Caller(Context(tenant_id="default", actor="system:test", request_id="test"), Role.OPERATOR)
    operator_settings.set_setting(store, caller, WAREHOUSE, name, value, protected=False)


def waiting(fcon: Fcon) -> list[str]:
    return [each["key"] for each in a_listing(fcon, "waiting")]


def test_what_a_rule_holds_waits_and_the_rest_is_sent(fcon: Fcon, project: Path):
    set_setting("approval-rule.amount-moves", "amount moves over 30%")
    read(fcon, project, "orders", {"order_id": 1001, "amount": 6}, {"order_id": 1002, "amount": 60})

    code, out, _ = fcon("data", "deliver", WAREHOUSE)

    assert (code, ": applied" in out) == (0, True)
    assert ([each["key"] for each in sent(project)], waiting(fcon)) == (["1001"], ["1002"])


def test_the_routes_own_precondition_holds_what_it_says_yes_to(fcon: Fcon, project: Path):
    module = project / "src" / "shop_flows" / "__init__.py"
    module.write_text(module.read_text(encoding="utf-8") + _PRECONDITION, encoding="utf-8")
    record_catalog(project, os.environ["FCON_DATABASE_URL"], version="1.0.1")
    read(fcon, project, "orders", {"order_id": 1001, "pieces": 6}, {"order_id": 1002, "pieces": 600})

    fcon("data", "deliver", WAREHOUSE)

    assert ([each["key"] for each in sent(project)], waiting(fcon)) == (["1001"], ["1002"])


def test_a_delivery_that_waits_whole_is_held_and_nothing_of_it_is_sent(fcon: Fcon, project: Path):
    set_setting("approval", "every-delivery")
    read(fcon, project, "orders", {"order_id": 1001})

    code, out, _ = fcon("data", "deliver", WAREHOUSE)

    assert (code, ": held" in out, sent(project)) == (0, True, [])
    assert [each["state"] for each in deliveries(fcon)] == ["held"]


def test_a_destination_that_cannot_be_read_leaves_the_delivery_applying(fcon: Fcon, project: Path):
    set_setting("approval-rule.amount-moves", "amount moves over 30%")
    (project / "cannot-read").touch()
    read(fcon, project, "orders", {"order_id": 1001, "amount": 6})

    fcon("data", "deliver", WAREHOUSE)

    [delivery] = deliveries(fcon)
    assert (delivery["state"], delivery["attempts"][0]["error_message"], sent(project)) == (
        "applying",
        "busy reading",
        [],
    )


def test_a_destination_with_no_current_cannot_say_what_it_has():
    context = delivering.DestinationContext(None, "memory")
    sender = delivering.Sender(MemoryDestination("memory"), context, Redactor())
    asked = delivering.InProcess(sender, cast(PinnedLookups, None))

    assert asked.current(ChangeBlock("d", 0, Partition({}), "changes", "k", ())) is None


# -- delivering ---------------------------------------------------------------------------


def test_delivering_sends_the_routes_waiting_deliveries(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})

    code, out, _ = fcon("data", "deliver", WAREHOUSE)

    assert code == 0
    assert ", commit 1: applied" in out
    assert [each["state"] for each in deliveries(fcon)] == ["applied"]
    assert sent(project) == [{"route": "warehouse", "kind": "changes", "key": "1001"}]
    assert "FCON_DATABASE_URL" in os.environ  # the fixture's command runner put it back


def test_delivering_takes_the_database_out_of_the_environment(project: Path, capsys: pytest.CaptureFixture[str]):
    code = main(["data", "deliver", WAREHOUSE])

    assert code == 0
    assert "FCON_DATABASE_URL" not in os.environ
    capsys.readouterr()


def test_a_lasting_error_fails_the_delivery_with_its_secret_masked(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    (project / "fail").touch()

    code, out, _ = fcon("data", "deliver", WAREHOUSE, "--project", str(project))

    assert code == delivering.SOME_FAILED
    assert ": failed" in out
    [attempt] = deliveries(fcon)[0]["attempts"]
    assert attempt["error_kind"] == "lasting" and SECRET not in attempt["error_message"]
    assert attempt["error_message"] == "refused with the key ****"


@pytest.mark.parametrize(("marker", "message"), [("down", "could not be reached"), ("retry", "busy")])
def test_a_passing_error_leaves_the_delivery_applying(fcon: Fcon, project: Path, marker: str, message: str):
    read(fcon, project, "orders", {"order_id": 1001})
    (project / marker).touch()

    code, _, _ = fcon("data", "deliver", WAREHOUSE)

    assert code == 0
    [delivery] = deliveries(fcon)
    assert delivery["state"] == "applying" and message in delivery["attempts"][0]["error_message"]


def test_an_error_saying_nothing_is_named_by_its_kind(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    (project / "bug").touch()

    fcon("data", "deliver", WAREHOUSE)

    assert deliveries(fcon)[0]["attempts"][0]["error_message"] == "ValueError"


def test_a_later_delivery_waits_behind_a_failed_one(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    (project / "fail").touch()
    fcon("data", "deliver", WAREHOUSE)
    read(fcon, project, "orders", {"order_id": 1001, "amount": 2})

    code, out, _ = fcon("data", "deliver", WAREHOUSE)

    assert code == 0 and out == ""
    assert [each["state"] for each in deliveries(fcon)] == ["failed", "waiting"]


def test_a_change_a_search_first_destination_finds_is_not_written_again(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    (project / "found").touch()
    sender = delivering.load_sender(project, WAREHOUSE, {})
    change = Change("1001#0", "upsert", "1001", {}, "k", {}, maybe_sent=True)
    block = ChangeBlock("d", 0, Partition({}), "changes", "d:0", (change,))

    outcomes = outcomes_of(sender.destination, sender.ctx, block, reversing=False)

    assert outcomes["1001#0"].dest_id == "W-found" and sent(project) == []


def test_a_refused_change_is_set_aside_and_sent_again_when_asked(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    (project / "refuse-1001").touch()
    fcon("data", "deliver", WAREHOUSE)
    [record_aside] = a_listing(fcon, "set-aside")
    assert (record_aside["reason"], record_aside["state"]) == ("no such sku", "open")
    (project / "refuse-1001").unlink()

    code, out, err = fcon("data", "resend", record_aside["id"])
    assert code == 0, err
    fcon("data", "deliver", WAREHOUSE)

    assert [each["state"] for each in a_listing(fcon, "set-aside")] == ["resolved"]
    code, out, _ = fcon("data", "set-aside", WAREHOUSE)
    assert "resolved" in out


def test_a_set_aside_record_dismissed_says_why(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    (project / "refuse-1001").touch()
    fcon("data", "deliver", WAREHOUSE)
    [record_aside] = a_listing(fcon, "set-aside")

    code, out, _ = fcon("data", "dismiss", record_aside["id"], "--reason", "not ours")

    assert code == 0 and "dismissed" in out
    assert [(each["state"], each["reason"]) for each in a_listing(fcon, "set-aside")] == [("dismissed", "not ours")]


def test_a_child_waits_for_its_parent_and_goes_with_it(fcon: Fcon, project: Path):
    read(fcon, project, "lines", {"line_id": 1, "order_id": 1001})
    fcon("data", "deliver", LINES)
    [waiting] = a_listing(fcon, "waiting", LINES)
    assert (waiting["waits_for"], waiting["parent_key"], waiting["state"]) == ("parent", "1001", "waiting")
    _, out, _ = fcon("data", "waiting", LINES)
    assert "parent" in out

    read(fcon, project, "orders", {"order_id": 1001})
    fcon("data", "deliver", WAREHOUSE)
    fcon("data", "deliver", LINES)

    assert [each["key"] for each in sent(project) if each["route"] == "line-posts"] == ["1"]


def test_a_reversed_delivery_is_undone_by_the_next_deliver(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    fcon("data", "deliver", WAREHOUSE)
    [delivery] = deliveries(fcon)

    code, _, err = fcon("data", "reverse", delivery["id"], "--reason", "posted twice")
    assert code == 0, err
    fcon("data", "deliver", WAREHOUSE)

    assert sent(project)[-1] == {"route": "warehouse", "kind": "reversed", "key": "1001"}
    assert [each["state"] for each in deliveries(fcon)] == ["reversed"]


def test_a_routes_transform_splits_a_record_into_pieces(fcon: Fcon, project: Path):
    (project / "split").touch()
    read(fcon, project, "orders", {"order_id": 1001, "customer": "c-7"})

    fcon("data", "deliver", WAREHOUSE)

    assert [each["key"] for each in sent(project)] == ["1001-1", "1001-2"]


def test_each_piece_keeps_its_own_destination_id(fcon: Fcon, project: Path):
    (project / "split").touch()
    read(fcon, project, "orders", {"order_id": 1001, "customer": "c-7"})

    fcon("data", "deliver", WAREHOUSE)

    with psycopg.connect(os.environ["FCON_DATABASE_URL"]) as connection:
        rows = connection.execute(
            "SELECT change_id, destination_id FROM fcon.cross_reference WHERE key = '1001' ORDER BY change_id"
        ).fetchall()
    assert rows == [("1001#0", "W-1001-1"), ("1001#1", "W-1001-2")]


def test_a_piece_the_record_no_longer_makes_is_kept(fcon: Fcon, project: Path):
    (project / "split").touch()
    read(fcon, project, "orders", {"order_id": 1001, "customer": "c-7"})
    fcon("data", "deliver", WAREHOUSE)
    (project / "one-line").touch()
    read(fcon, project, "orders", {"order_id": 1001, "customer": "c-8"})

    fcon("data", "deliver", WAREHOUSE)

    assert sent(project)[2:] == [{"route": "warehouse", "kind": "changes", "key": "1001-1"}]


def test_a_deleted_record_reaches_the_transform_with_its_last_content(fcon: Fcon, project: Path):
    (project / "split").touch()
    (project / "one-line").touch()
    by_shop = ("--by", "shop")
    read(fcon, project, "orders", {"order_id": 1001, "shop": "s1", "customer": "c-7"}, options=by_shop)
    fcon("data", "deliver", WAREHOUSE)
    whole = (*by_shop, "--complete", "--slice", "shop=s1")
    read(fcon, project, "orders", {"order_id": 1002, "shop": "s1", "customer": "c-9"}, options=whole)

    fcon("data", "deliver", WAREHOUSE)

    assert {"route": "warehouse", "kind": "changes", "key": "c-7", "op": "delete"} in sent(project)


def last_outcomes() -> dict[str, str]:
    """The outcome of each key in the answers written last."""
    with psycopg.connect(os.environ["FCON_DATABASE_URL"]) as connection:
        row = connection.execute("SELECT data FROM fcon.delivery_answer ORDER BY created_at DESC LIMIT 1").fetchone()
    assert row is not None
    return {str(each.fields["key"]): str(each.fields["outcome"]) for each in decode_records(row[0])}


def test_a_destination_that_skips_deletes_is_sent_none(fcon: Fcon, project: Path):
    by_shop = ("--by", "shop")
    read(fcon, project, "orders", {"order_id": 1001, "shop": "s1"}, options=by_shop)
    fcon("data", "deliver", WAREHOUSE)
    (project / "keep-deleted").touch()
    whole = (*by_shop, "--complete", "--slice", "shop=s1")
    read(fcon, project, "orders", {"order_id": 1002, "shop": "s1"}, options=whole)

    fcon("data", "deliver", WAREHOUSE)

    assert [each["key"] for each in sent(project)] == ["1001", "1002"]
    assert [each["state"] for each in deliveries(fcon)] == ["applied", "applied"]
    assert last_outcomes() == {"1001": "skipped", "1002": "applied"}


def test_a_routes_transform_error_fails_the_delivery_logged_by_its_kind(
    fcon: Fcon, project: Path, caplog: pytest.LogCaptureFixture
):
    (project / "broken-transform").touch()
    read(fcon, project, "orders", {"order_id": 1001})

    with caplog.at_level(logging.WARNING, logger="fcon.flow.warehouse"):
        code, _, _ = fcon("data", "deliver", WAREHOUSE)

    assert code == 1
    assert "a route transform failed with TypeError" in caplog.text
    assert "1001" not in caplog.text


def test_a_routes_transform_looks_up_another_dataset_of_the_package(fcon: Fcon, project: Path):
    (project / "noted").touch()
    read(fcon, project, "lines", {"line_id": 1, "order_id": 1001, "note": "gift"})
    read(fcon, project, "orders", {"order_id": 1001, "line_id": 1})

    fcon("data", "deliver", WAREHOUSE)

    assert [each.get("note") for each in sent(project)] == ["gift"]


def test_a_delivery_lists_what_its_transforms_looked_up(fcon: Fcon, project: Path):
    (project / "noted").touch()
    read(fcon, project, "lines", {"line_id": 1, "order_id": 1001, "note": "gift"})
    read(fcon, project, "orders", {"order_id": 1001, "line_id": 1})

    fcon("data", "deliver", WAREHOUSE)

    assert deliveries(fcon)[0]["lookups"] == [{"dataset": "shop-flows.lines", "version": 1, "commit": 1}]


def test_a_delivery_tried_again_looks_up_what_its_first_attempt_did(fcon: Fcon, project: Path):
    (project / "noted").touch()
    read(fcon, project, "lines", {"line_id": 1, "order_id": 1001, "note": "gift"})
    read(fcon, project, "orders", {"order_id": 1001, "line_id": 1})
    (project / "retry").touch()
    fcon("data", "deliver", WAREHOUSE)
    (project / "retry").unlink()
    read(fcon, project, "lines", {"line_id": 1, "order_id": 1001, "note": "wrapped"})

    fcon("data", "deliver", WAREHOUSE)

    assert [each.get("note") for each in sent(project)] == ["gift"]


def test_a_lookup_of_a_dataset_the_package_has_none_of_fails_the_delivery_naming_it(fcon: Fcon, project: Path):
    (project / "noted").touch()
    (project / "nowhere").touch()
    read(fcon, project, "orders", {"order_id": 1001, "line_id": 1})

    code, _, _ = fcon("data", "deliver", WAREHOUSE)

    assert code == delivering.SOME_FAILED
    [attempt] = deliveries(fcon)[0]["attempts"]
    assert attempt["error_message"] == "'no dataset nowhere to look up'"


def test_the_lease_is_renewed_while_a_block_is_in_flight(fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch):
    read(fcon, project, "orders", {"order_id": 1001})
    (project / "slow").touch()
    monkeypatch.setattr(delivering, "LEASE", timedelta(milliseconds=90))
    renewals: list[bool] = []
    real = server_sending.keep_alive

    def counted(*arguments: Any) -> bool:
        renewals.append(real(*arguments))
        return len(renewals) < 2

    monkeypatch.setattr(server_sending, "keep_alive", counted)

    fcon("data", "deliver", WAREHOUSE)

    assert len(renewals) == 2 and [each["state"] for each in deliveries(fcon)] == ["applied"]


def test_a_lost_lease_leaves_the_delivery_to_the_next_run(fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch):
    read(fcon, project, "orders", {"order_id": 1001})

    def lost(_: object, attempt: Started, *__: object) -> None:
        raise server_sending.LeaseLostError(attempt)

    monkeypatch.setattr(delivering, "send_block", lost)

    code, out, _ = fcon("data", "deliver", WAREHOUSE)

    assert code == 0 and ": applying" in out


# -- what delivering is refused --------------------------------------------------------------


def test_a_route_the_catalog_has_not_is_refused(fcon: Fcon, project: Path):
    code, _, err = fcon("data", "deliver", "shop-flows.nowhere")

    assert code == 2 and "no route is named shop-flows.nowhere" in err


def test_a_route_the_project_does_not_declare_is_refused(fcon: Fcon, project: Path):
    (project / "src" / "shop_flows" / "__init__.py").write_text(
        _MODULE.replace('name="line-posts"', 'name="other-posts"'), encoding="utf-8"
    )

    code, _, err = fcon("data", "deliver", LINES)

    assert code == 2 and f"declares no route {LINES}" in err


def test_a_project_whose_code_fails_is_refused(fcon: Fcon, project: Path):
    (project / "src" / "shop_flows" / "__init__.py").write_text("import nowhere_at_all\n", encoding="utf-8")

    code, _, err = fcon("data", "deliver", WAREHOUSE)

    assert code == 2 and "cannot be loaded" in err


def test_a_folder_with_no_project_is_refused(fcon: Fcon, project: Path, tmp_path: Path):
    code, _, err = fcon("data", "deliver", WAREHOUSE, "--project", str(tmp_path / "elsewhere"))

    assert code == 2 and "cannot be loaded" in err


def test_a_project_naming_no_package_is_refused(fcon: Fcon, project: Path):
    (project / "pyproject.toml").write_text("[project]\n", encoding="utf-8")

    code, _, err = fcon("data", "deliver", WAREHOUSE)

    assert code == 2 and "cannot be loaded" in err


# -- seeing ---------------------------------------------------------------------------------


def test_the_deliveries_as_text_say_each_ones_state(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})

    code, out, _ = fcon("data", "deliveries", WAREHOUSE)

    assert code == 0 and "live  waiting" in out


def test_the_deliveries_say_how_many_changes_a_watched_rule_matched(fcon: Fcon, project: Path):
    set_setting("approval", "watch")
    set_setting("approval-rule.low", "amount below 10.00")
    read(fcon, project, "orders", {"order_id": 1001, "amount": 6}, {"order_id": 1002, "amount": 60})
    fcon("data", "deliver", WAREHOUSE)

    _, out, _ = fcon("data", "deliveries", WAREHOUSE)

    assert "low: 1 matched" in out
    assert [each["matched_by_rule"] for each in deliveries(fcon)] == [{"low": 1}]


def test_a_record_is_followed_to_the_destination(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    fcon("data", "deliver", WAREHOUSE)

    code, out, _ = fcon("data", "follow", "1001", "--route", WAREHOUSE, "--json")
    assert code == 0
    assert json.loads(out)["answer"]["dest_id"] == "W-1001"
    code, out, _ = fcon("data", "follow", "1001", "--route", WAREHOUSE)
    assert "W-1001" in out


def test_an_id_at_the_destination_is_shown_and_corrected_saying_why(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    fcon("data", "deliver", WAREHOUSE)

    code, out, _ = fcon("data", "xref", WAREHOUSE, "1001", "--json")
    assert code == 0 and json.loads(out)["dest_id"] == "W-1001"
    code, out, _ = fcon("data", "xref", WAREHOUSE, "1001", "--set", "W-9", "--reason", "merged")
    assert code == 0, out
    code, out, _ = fcon("data", "xref", WAREHOUSE, "1001")
    assert "W-9" in out


def test_correcting_an_id_needs_a_reason(fcon: Fcon, project: Path):
    code, _, err = fcon("data", "xref", WAREHOUSE, "1001", "--set", "W-9")

    assert code == 2 and "needs a reason" in err


def test_an_id_never_given_is_not_found(fcon: Fcon, project: Path):
    code, _, err = fcon("data", "xref", WAREHOUSE, "404")

    assert code == 2 and "no cross-reference of 404" in err


def test_an_unknown_route_is_not_found(fcon: Fcon, project: Path):
    code, _, err = fcon("data", "deliveries", "shop-flows.nowhere")

    assert code == 2 and "no route named shop-flows.nowhere" in err


# -- acting ---------------------------------------------------------------------------------


def failed_once(fcon: Fcon, project: Path) -> str:
    read(fcon, project, "orders", {"order_id": 1001})
    (project / "fail").touch()
    fcon("data", "deliver", WAREHOUSE)
    (project / "fail").unlink()
    delivery_id: str = deliveries(fcon)[0]["id"]
    return delivery_id


def test_a_failed_delivery_retried_goes(fcon: Fcon, project: Path):
    delivery_id = failed_once(fcon, project)

    code, out, _ = fcon("data", "retry", delivery_id)
    fcon("data", "deliver", WAREHOUSE)

    assert code == 0 and "waits again" in out
    assert [each["state"] for each in deliveries(fcon)] == ["applied"]


def test_a_failed_delivery_skipped_is_caught_up(fcon: Fcon, project: Path):
    delivery_id = failed_once(fcon, project)

    code, out, _ = fcon("data", "skip", delivery_id, "--reason", "not wanted")

    assert code == 0 and "catch-up" in out
    assert [each["kind"] for each in deliveries(fcon)] == ["live", "catch_up"]


def test_a_failed_delivery_is_superseded_only_by_one_holding_everything(fcon: Fcon, project: Path):
    delivery_id = failed_once(fcon, project)
    read(fcon, project, "orders", {"order_id": 1001, "amount": 2})
    later: str = deliveries(fcon)[1]["id"]

    code, _, err = fcon("data", "supersede", delivery_id, "--by", later)

    assert code == 2 and "version 2 holds only changes" in err


def test_a_replay_refused_names_the_newer_version(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    fcon("data", "deliver", WAREHOUSE)
    read(fcon, project, "orders", {"order_id": 1001, "amount": 2})
    fcon("data", "deliver", WAREHOUSE)
    first: str = deliveries(fcon)[0]["id"]

    code, _, err = fcon("data", "replay", first, "--reason", "again")

    assert code == 2 and "version 2 of the slice is applied" in err


def test_the_latest_version_is_replayed(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    fcon("data", "deliver", WAREHOUSE)

    code, out, _ = fcon("data", "replay", deliveries(fcon)[0]["id"], "--reason", "again")

    assert code == 0 and "replay" in out


def test_an_id_that_is_not_one_is_refused(fcon: Fcon, project: Path):
    code, _, err = fcon("data", "retry", "not-an-id")

    assert code == 2 and "not-an-id is not a delivery's id" in err


def test_a_delivery_no_one_made_is_not_found(fcon: Fcon, project: Path):
    code, _, err = fcon("data", "retry", "00000000-0000-0000-0000-000000000000")

    assert code == 2 and "no delivery" in err


def test_a_delivery_changed_meanwhile_is_said_so(fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch):
    def changed(*_: object) -> None:
        raise ChangedBySomeoneElseError

    monkeypatch.setattr("fcon_cli.deliveries.operating.retry", changed)

    code, _, err = fcon("data", "retry", "00000000-0000-0000-0000-000000000000")

    assert code == 2 and "it changed meanwhile" in err


def test_a_failed_delivery_superseded_says_so(fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch):
    def superseded(*_: object) -> None:
        return None

    monkeypatch.setattr("fcon_cli.deliveries.operating.supersede", superseded)
    first, later = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002"

    code, out, _ = fcon("data", "supersede", first, "--by", later)

    assert code == 0 and f"superseded by {later}" in out


def test_a_destination_with_no_settings_gets_none(project: Path):

    loaded = load(project, Report("test"))
    sender = delivering._sender(loaded, "memory", MemoryDestination("memory"), {})  # pyright: ignore[reportPrivateUsage]

    assert sender.ctx.settings is None and sender.ctx.clock().tzinfo is not None


def started_elsewhere(fcon: Fcon, project: Path, lease: timedelta) -> None:
    """A sender started the delivery and stopped, its lease still running for `lease`."""
    from fcon_server.delivery import order

    store = Store(OneConnectionEach(os.environ["FCON_DATABASE_URL"], "test"), SystemClock(), new_id)
    with store.transaction(Context(tenant_id="default", actor="system:test", request_id="test")) as tx:
        order.start(tx, UUID(deliveries(fcon)[0]["id"]), lease)


def test_a_delivery_a_killed_sender_left_is_sent_once_its_lease_passes(
    fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch
):
    read(fcon, project, "orders", {"order_id": 1001})
    started_elsewhere(fcon, project, timedelta(milliseconds=300))
    monkeypatch.setattr(delivering, "LEASE", timedelta(seconds=1))

    code, out, _ = fcon("data", "deliver", WAREHOUSE)

    assert code == 0 and ": applied" in out


def test_a_delivery_another_sender_holds_is_left_to_it(fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch):
    read(fcon, project, "orders", {"order_id": 1001})
    started_elsewhere(fcon, project, timedelta(minutes=5))
    monkeypatch.setattr(delivering, "LEASE", timedelta(milliseconds=100))

    code, out, _ = fcon("data", "deliver", WAREHOUSE)

    assert code == 0 and out == ""


@pytest.mark.parametrize(
    "error",
    [
        BusyError(),
        ChangedBySomeoneElseError(),
        psycopg.OperationalError("the server closed the connection at db.example:5432"),
    ],
    ids=["busy", "changed", "connection"],
)
def test_a_database_error_while_sending_is_a_passing_one(
    fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
):
    read(fcon, project, "orders", {"order_id": 1001})

    def broken(*_: object) -> None:
        raise error

    monkeypatch.setattr(delivering, "send_block", broken)

    code, out, _ = fcon("data", "deliver", WAREHOUSE)

    assert code == 0 and ": applying" in out
    [attempt] = deliveries(fcon)[0]["attempts"]
    assert attempt["error_kind"] == "passing"
    assert "the server closed" not in attempt["error_message"]  # an address it names is never kept


def test_an_error_recorded_after_the_lease_was_lost_leaves_the_delivery_to_the_next_run(
    fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch
):
    read(fcon, project, "orders", {"order_id": 1001})
    read(fcon, project, "orders", {"order_id": 1002})
    (project / "fail").touch()

    def lease_lost(_: object, attempt: Started, *__: object, **___: object) -> str:
        raise server_sending.LeaseLostError(attempt)

    monkeypatch.setattr("fcon_server.delivery.recording.fail", lease_lost)

    code, out, err = fcon("data", "deliver", WAREHOUSE)

    assert code == 0, err
    assert out.count(": applying") == 1 and "Traceback" not in err


def test_a_reverse_undoes_every_block_even_one_a_search_first_destination_finds(fcon: Fcon, project: Path):
    read(fcon, project, "orders", {"order_id": 1001})
    fcon("data", "deliver", WAREHOUSE)
    fcon("data", "reverse", deliveries(fcon)[0]["id"], "--reason", "posted twice")
    (project / "found").touch()

    fcon("data", "deliver", WAREHOUSE)

    assert sent(project)[-1] == {"route": "warehouse", "kind": "reversed", "key": "1001"}


def test_a_delivery_another_runner_finished_meanwhile_is_passed_over(
    fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch
):
    read(fcon, project, "orders", {"order_id": 1001})
    fcon("data", "deliver", WAREHOUSE)
    applied = UUID(deliveries(fcon)[0]["id"])

    def listed_before_it_was_applied(*_: object) -> list[UUID]:
        return [applied]

    monkeypatch.setattr("fcon_server.delivery.order.startable", listed_before_it_was_applied)

    code, out, err = fcon("data", "deliver", WAREHOUSE)

    assert (code, out, err) == (0, "", "")


def test_a_delivery_whose_slice_cannot_be_read_is_said_and_passed_over(
    fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch
):
    read(fcon, project, "orders", {"order_id": 1001})

    def unreadable(*_: object) -> None:
        raise SnapshotError("the base of commit 1 expired")

    monkeypatch.setattr("fcon_server.delivery.order.start", unreadable)

    code, out, _ = fcon("data", "deliver", WAREHOUSE)

    assert code == 0 and "the base of commit 1 expired" in out


def test_a_renewal_the_database_refuses_is_tried_again(fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch):
    read(fcon, project, "orders", {"order_id": 1001})
    (project / "slow").touch()
    monkeypatch.setattr(delivering, "LEASE", timedelta(milliseconds=60))
    tries: list[str] = []

    def busy_then_fine(*_: object) -> bool:
        tries.append("try")
        if len(tries) == 1:
            raise BusyError
        if len(tries) == 2:
            raise psycopg.OperationalError("the server at db.example:5432 is gone")
        return True

    monkeypatch.setattr(server_sending, "keep_alive", busy_then_fine)

    fcon("data", "deliver", WAREHOUSE)

    assert len(tries) >= 3 and [each["state"] for each in deliveries(fcon)] == ["applied"]


def test_a_delivery_whose_blocks_cannot_be_listed_fails_as_lasting(
    fcon: Fcon, project: Path, monkeypatch: pytest.MonkeyPatch
):
    read(fcon, project, "orders", {"order_id": 1001})

    def unreadable(*_: object) -> None:
        raise SnapshotError("the base of commit 1 expired")

    monkeypatch.setattr("fcon_server.delivery.sending.blocks_to_send", unreadable)

    code, out, err = fcon("data", "deliver", WAREHOUSE)

    assert code == delivering.SOME_FAILED and ": failed" in out and "Traceback" not in err


def test_the_help_says_workers_deliver_and_this_command_sends_without_one(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        main(["data", "deliver", "--help"])

    text = " ".join(capsys.readouterr().out.split())
    assert "without a worker" in text and "On workers, the deliver task does this" in text


def test_a_lookup_outside_a_delivery_is_a_programming_error():
    with pytest.raises(KeyError, match="no dataset lines to look up outside a delivery"):
        delivering.DestinationContext(None, "warehouse").lookup("lines")
