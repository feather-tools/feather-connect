"""The package host's answers for the approval gate (approval-gate, decisions 1 and 6): the `shape` and `current` frames.

A `shape` frame has the route's transforms run and nothing written; its pieces come back as they
would be written, not masked, since they are sent later. A `current` frame asks the destination
what it has now. The host is served in this process from frames written ahead, as in `test_host`.
"""

import io
import textwrap
import uuid
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest

from fcon_sdk.boundary.delivering import encode_changes
from fcon_sdk.boundary.frames import Frame, read_frame, write_frame
from fcon_sdk.boundary.host import serve
from fcon_sdk.boundary.judging import ShapedBlock, decode_current, decode_shaped
from fcon_sdk.changes import Change
from fcon_sdk.core.keys import idem_key

TOKEN = "tok-3f9a-secret"

TILLS = """
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

class TillSettings(fc.Settings):
    token: fc.Secret = fc.Secret("till_token")

class Tills(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"
    settings = TillSettings
    # DELETES

    def write(self, ctx, block):
        raise AssertionError("judging a block writes nothing")

    # CURRENT

prices = fc.Dataset("prices", source=MemorySource([], key="sku"), key="sku", change=fc.Full())
flow = fc.Flow("price-sync", prices, to=[Tills("tills")])
route = flow.route("tills")

@route.transform
def per_unit(change, ctx):
    if change.op == "delete":
        return change
    if change.record.get("hidden"):
        return fc.Skip
    if change.record.get("ended"):
        return fc.Delete()
    if change.record.get("scanned"):
        return replace(change, record={"scan": b"raw"})
    if change.record.get("broken"):
        raise ValueError("no unit for " + change.key + " with " + ctx.settings.token.reveal())
    note = {"note": "by " + ctx.settings.token.reveal()} if change.record.get("noted") else {}
    pieces = [replace(change, key=change.key + "-pc", record={"sku": change.key, "price": change.record["price"], **note})]
    if change.record.get("box"):
        pieces.append(replace(change, key=change.key + "-box", record={"sku": change.key, "box": change.record["box"]}))
    return pieces
"""

CURRENT = """
    def current(self, ctx, changes):
        ctx.log.info("reading with %s", ctx.settings.token.reveal())
        # ANSWER
        return {change.change_id: {"sku": change.key, "token": ctx.settings.token.reveal()} for change in changes}
"""

BLOCK = "d-1:0"


def priced(key: str, **record: object) -> Change:
    """An item's change as the route gets it, sent before as one piece."""
    fields = {"sku": key, "price": Decimal("9.50"), **record}
    return Change(f"{key}#0", "upsert", key, fields, idem_key(BLOCK, f"{key}#0"), {f"{key}#0": "T-1"}, maybe_sent=True)


def deleted(key: str) -> Change:
    return Change(f"{key}#0", "delete", key, {"sku": key}, idem_key(BLOCK, f"{key}#0"), {f"{key}#0": "T-1"})


type WritePackage = Callable[..., str]


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WritePackage:
    """Writes the tills' package under a name of its own and gives the name."""
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType]  # pytest leaves its type open

    def write(*, current: str = "", deletes: str = "apply", adding: str = "") -> str:
        name = f"price_flows_{uuid.uuid4().hex}"
        code = TILLS.replace("# DELETES", f'deletes = "{deletes}"').replace("    # CURRENT\n", current) + adding
        (tmp_path / f"{name}.py").write_text(textwrap.dedent(code), encoding="utf-8")
        return name

    return write


def ask(kind: str, module: str, *changes: Change, **header: object) -> list[Frame]:
    """Asks a host, about a block of these changes, what the frame `kind` asks; gives the frames it sent."""
    task: dict[str, object] = {
        "type": kind,
        "package": "price-flows",
        "contract": 1,
        "modules": [module],
        "route": "tills",
        "secrets": {"till_token": TOKEN},
        "delivery_id": "d-1",
        "block_no": 0,
        "partition": {"values": {}},
        "kind": "changes",
        "block_key": BLOCK,
    }
    incoming, outgoing = io.BytesIO(), io.BytesIO()
    write_frame(incoming, task | header, encode_changes(changes))
    incoming.seek(0)
    serve(incoming, outgoing)
    outgoing.seek(0)
    return list(iter(lambda: read_frame(outgoing), None))


def shaped(module: str, *changes: Change) -> ShapedBlock:
    (answer,) = [frame for frame in ask("shape", module, *changes) if frame.type == "shaped"]
    return decode_shaped(answer.body)


class TestShaping:
    def test_the_pieces_come_back_numbered_and_nothing_is_written(self, package: WritePackage) -> None:
        source = priced("1", box=6)

        pieces = shaped(package(), source).pieces

        assert pieces == (
            Change(
                "1#0",
                "upsert",
                "1-pc",
                {"sku": "1", "price": Decimal("9.50")},
                idem_key(BLOCK, "1#0"),
                {"1#0": "T-1"},
                True,
            ),
            Change("1#1", "upsert", "1-box", {"sku": "1", "box": 6}, idem_key(BLOCK, "1#1"), {"1#0": "T-1"}, True),
        )

    def test_a_secret_in_a_piece_comes_back_as_it_would_be_written(self, package: WritePackage) -> None:
        (piece,) = shaped(package(), priced("1", noted=True)).pieces

        assert (piece.record or {})["note"] == f"by {TOKEN}"

    def test_the_source_keys_sent_nothing_are_named_by_why(self, package: WritePackage) -> None:
        changes = [priced("1", hidden=True), deleted("2"), priced("3", ended=True)]

        answer = shaped(package(deletes="skip"), *changes)

        assert answer == ShapedBlock((), skipped=("1",), undeleted=("2", "3"))

    def test_a_transforms_error_ends_the_block_its_secret_masked(self, package: WritePackage) -> None:
        *_, end = ask("shape", package(), priced("1", broken=True))

        assert (end.type, end.header["outcome"]) == ("end", "passing")
        assert "no unit for 1 with ****" in str(end.header["reason"])
        assert TOKEN not in str(end.header)

    def test_a_value_that_cannot_cross_ends_the_block_lasting_saying_so(self, package: WritePackage) -> None:
        *_, end = ask("shape", package(), priced("1", scanned=True))

        assert (end.header["outcome"], end.header["reason"]) == (
            "lasting",
            "the hub cannot take a value: a bytes has no JSON form for a fingerprint",
        )

    def test_pieces_over_the_block_cap_end_the_block_lasting_saying_so(self, package: WritePackage) -> None:
        *_, end = ask("shape", package(), priced("1"), block_cap=300)

        assert end.header["outcome"] == "lasting"
        assert "bytes is over the cap of 300" in str(end.header["reason"])


PRECONDITIONS = """
@route.needs_approval
def boxed(change):
    return "box" in change.record

@route.needs_approval
def dear(change):
    if change.record["price"] > 90:
        raise TypeError("too dear to tell, " + change.record["note"])
    return False
"""


class TestPreconditions:
    def test_each_piece_is_named_with_those_that_hold_it(self, package: WritePackage) -> None:
        module = package(adding=PRECONDITIONS)

        (answer,) = ask("shape", module, priced("1", box=6), preconditions=["boxed"])

        assert decode_shaped(answer.body).preconditions == {"1#1": frozenset({"boxed"})}

    def test_none_is_run_that_was_not_asked_for(self, package: WritePackage) -> None:
        (answer,) = ask("shape", package(adding=PRECONDITIONS), priced("1", box=6))

        assert decode_shaped(answer.body).preconditions == {}

    def test_one_that_raises_ends_the_block_its_secret_masked(self, package: WritePackage) -> None:
        dear = priced("1", noted=True, price=100)

        log, end = ask("shape", package(adding=PRECONDITIONS), dear, preconditions=["dear"])

        assert log.header["message"] == "the precondition dear failed with TypeError"
        assert (end.type, end.header["outcome"]) == ("end", "lasting")
        assert "too dear to tell, by ****" in str(end.header["reason"])

    def test_one_the_route_does_not_have_ends_the_block_lasting(self, package: WritePackage) -> None:
        (end,) = ask("shape", package(), priced("1"), preconditions=["boxed"])

        assert end.header["outcome"] == "lasting"
        assert str(end.header["reason"]).startswith("precondition-not-declared: ")


class TestCurrentValues:
    def test_the_destinations_records_come_back_by_change_as_they_are(self, package: WritePackage) -> None:
        *_, answer = ask("current", package(current=CURRENT), priced("1"), deleted("2"))

        assert answer.type == "current"
        assert decode_current(answer.body) == [
            ("1#0", {"sku": "1", "token": TOKEN}),
            ("2#0", {"sku": "2", "token": TOKEN}),
        ]

    def test_a_destination_that_cannot_be_read_says_so(self, package: WritePackage) -> None:
        assert [frame.type for frame in ask("current", package(), priced("1"))] == ["no_current"]

    @pytest.mark.parametrize(
        ("raised", "outcome", "reason"),
        [
            ("fc.Retry(reason='busy with ' + secret)", "passing", "busy with ****"),
            ("fc.Fail('no such till, ' + secret)", "lasting", "no such till, ****"),
            ("fc.Retry(timedelta(seconds=9))", "passing", "the destination asked to try again"),
        ],
        ids=["retry", "fail", "bare-retry"],
    )
    def test_a_read_that_fails_ends_the_block_its_secret_masked(
        self, package: WritePackage, raised: str, outcome: str, reason: str
    ) -> None:
        code = CURRENT.replace("# ANSWER", f"secret = ctx.settings.token.reveal()\n        raise {raised}")

        *_, end = ask("current", package(current=code), priced("1"))

        assert (end.type, end.header["outcome"], end.header["reason"]) == ("end", outcome, reason)

    def test_an_answer_about_another_change_is_the_connectors_mistake(self, package: WritePackage) -> None:
        *_, end = ask("current", package(current=CURRENT.replace("# ANSWER", "return {'9#0': None}")), priced("1"))

        assert end.header["outcome"] == "lasting"
        assert "it was not asked about" in str(end.header["reason"])
