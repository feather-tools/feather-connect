"""A block shaped for the approval gate, and what its destination has now, from the supervisor's side (approval-gate, decisions 1 and 6).

`run_shape` gives the pieces a route's transforms make of a block, `run_current` the destination's
records of its changes. Both are asked of a real host process on a package written for the test,
and of a scripted one that breaks the rules, since what a host sends is never trusted.
"""

import logging
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from server_kit import ScriptedHost, a_delivery

from fcon_sdk.boundary.judging import ShapedBlock, encode_current, encode_shaped
from fcon_sdk.changes import Change, ChangeBlock, Record
from fcon_sdk.core.keys import idem_key
from fcon_sdk.values import Partition
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.hosting.judging import CurrentValues, NoCurrentValues, run_current, run_shape
from fcon_server.hosting.process import HostProcess, start_host
from fcon_server.hosting.session import DeliverEnding, DeliverRequest
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

TOKEN = "tok-3f9a-secret"

PACKAGE = """
from dataclasses import replace
import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

class TillSettings(fc.Settings):
    token: fc.Secret = fc.Secret("till_token")

class Tills(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"
    deletes = "skip"
    settings = TillSettings

    def write(self, ctx, block):
        raise AssertionError("judging writes nothing")

    # CURRENT

prices = fc.Dataset("prices", source=MemorySource([], key="sku"), key="sku", change=fc.Full())
flow = fc.Flow("price-sync", prices, to=[Tills("tills")])

@flow.route("tills").transform
def shaped(change, ctx):
    secret = ctx.settings.token.reveal()
    if "unit" in change.record:
        ctx.log.info("unit of %s with %s", change.key, secret)
        unit = ctx.lookup("units").get(change.record["unit"])
        return replace(change, record={**change.record, "unit": unit["name"], "by": secret})
    if "broken" in change.record:
        raise TypeError("no price near " + secret)
    return fc.Skip if "hidden" in change.record else change

@flow.route("tills").needs_approval
def by_the_piece(change):
    return change.record["unit"] == "piece"

@flow.route("tills").needs_approval
def never_asked(change):
    raise AssertionError("a precondition switched off is never run")
"""

CURRENT = """def current(self, ctx, changes):
        secret = ctx.settings.token.reveal()
        # RAISES
        return {change.change_id: {"sku": change.key, "by": secret} for change in changes if change.op == "upsert"}
"""

BLOCK_KEY = "d-1:0"


def change(key: str, record: Record | None, op: str = "upsert") -> Change:
    """A source change of an item the route sent before, as the worker hands it over."""
    at = f"{key}#0"
    return Change(at, op, key, record, idem_key(BLOCK_KEY, at), {at: "T-1"}, maybe_sent=True)  # pyright: ignore[reportArgumentType]


PRICED = change("1", {"sku": "1", "price": Decimal("9.50"), "unit": "pc"})
HIDDEN = change("2", {"sku": "2", "hidden": True})
DELETED = change("3", None, "delete")
BLOCK = ChangeBlock("d-1", 0, Partition({}), "changes", BLOCK_KEY, (PRICED, HIDDEN, DELETED))


def request(module: str = "price_flows", **changes: object) -> DeliverRequest:
    asked = DeliverRequest("price-flows", 1, (module,), "tills", secrets={"till_token": TOKEN})
    return replace(asked, **changes)  # pyright: ignore[reportArgumentType]  # the test's own changes


class Units:
    """The lookups a test's supervisor serves: one unit."""

    def records(self, dataset: str, keys: Sequence[str]) -> Mapping[str, Mapping[str, object]]:
        return {"pc": {"id": "pc", "name": "piece"}}


@pytest.fixture
def host(tmp_path: Path) -> Iterator[HostProcess]:
    running = start_host([str(tmp_path)])
    yield running
    running.close()


@pytest.fixture
def written(tmp_path: Path) -> str:
    """The tills' package, its destination one that can be read; its module's name."""
    return write(tmp_path, CURRENT)


def write(folder: Path, current: str = "") -> str:
    module = f"price_flows_{uuid.uuid4().hex}"
    (folder / f"{module}.py").write_text(PACKAGE.replace("# CURRENT", current), encoding="utf-8")
    return module


@pytest.fixture
def claimed(store: Store, tenant: Context, flow_id: UUID) -> ClaimedTask:
    with store.transaction(tenant) as tx:
        add_task(tx, NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=a_delivery(tx)))
    with store.transaction(tenant) as tx:
        found = claim(tx, default_settings())
    assert found is not None
    return found


def lasting(reason: str) -> DeliverEnding:
    """The ending of a block whose host broke the protocol."""
    return DeliverEnding("lasting", reason=f"the package host broke the protocol: {reason}")


class TestShapingInARealHost:
    def test_a_package_that_brings_an_older_flow_library_is_hosted_with_the_servers(
        self, written: str, claimed: ClaimedTask, tmp_path: Path
    ) -> None:
        older = tmp_path / "fcon_sdk"  # as a library of the package's could: a host knowing none of these frames
        (older / "boundary").mkdir(parents=True)
        for module in ("__init__", "boundary/__init__", "boundary/host", "boundary/judging"):
            (older / f"{module}.py").write_text("raise ImportError('the older flow library')\n", encoding="utf-8")

        host = start_host([str(tmp_path)])
        try:
            shaped = run_shape(host, claimed, request(written), BLOCK, preconditions=(), lookups=Units())
        finally:
            host.close()

        assert isinstance(shaped, ShapedBlock)

    def test_the_pieces_come_back_as_they_would_be_written(
        self, host: HostProcess, written: str, claimed: ClaimedTask
    ) -> None:
        shaped = run_shape(host, claimed, request(written), BLOCK, preconditions={"by-the-piece"}, lookups=Units())

        piece = replace(PRICED, record={"sku": "1", "price": Decimal("9.50"), "unit": "piece", "by": TOKEN})
        held = {"1#0": frozenset({"by-the-piece"})}
        assert shaped == ShapedBlock((piece,), skipped=("2",), undeleted=("3",), preconditions=held)

    def test_a_line_the_transforms_log_is_logged_masked(
        self, host: HostProcess, written: str, claimed: ClaimedTask, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.INFO, logger="fcon.hosting"):
            run_shape(host, claimed, request(written), BLOCK, preconditions=(), lookups=Units())

        assert "unit of 1 with ****" in caplog.text
        assert TOKEN not in caplog.text

    def test_a_transforms_error_ends_the_block_its_secret_masked(
        self, host: HostProcess, written: str, claimed: ClaimedTask
    ) -> None:
        block = replace(BLOCK, changes=(change("1", {"broken": True}),))

        ending = run_shape(host, claimed, request(written), block, preconditions=())

        assert isinstance(ending, DeliverEnding) and ending.outcome == "lasting"
        assert "no price near ****" in str(ending.reason)
        assert TOKEN not in str(ending)


def shaped_answer(*pieces: Change, skipped: tuple[str, ...] = (), undeleted: tuple[str, ...] = ()) -> ScriptedHost:
    """A host that answers `shaped` with these pieces and source keys, whatever it is asked."""
    return ScriptedHost(({"type": "shaped"}, encode_shaped(ShapedBlock(pieces, skipped, undeleted))))


REST: dict[str, tuple[str, ...]] = {"skipped": ("2",), "undeleted": ("3",)}


class TestAShapedAnswerIsChecked:
    def test_the_frame_asks_about_the_block_and_marks_nothing_to_send(self, claimed: ClaimedTask) -> None:
        host = shaped_answer(PRICED, **REST)

        run_shape(host, claimed, request(), BLOCK, preconditions=())

        (sent,) = host.told()
        assert (sent.type, sent.header["block_key"], sent.header.get("ready")) == ("shape", BLOCK_KEY, None)

    @pytest.mark.parametrize(
        ("pieces", "unsent", "reason"),
        [
            ((change("9", {}),), REST, "the piece 9#0 is of a key the block does not have"),
            ((PRICED, PRICED), REST, "the piece 1#0 came twice"),
            (
                (replace(PRICED, change_id="1#7", idem_key=idem_key(BLOCK_KEY, "1#7")),),
                REST,
                "the piece 1#7 is not one its change can have",
            ),
            ((replace(PRICED, idem_key="another"),), REST, "the piece 1#0 came with another idempotency key"),
            ((PRICED,), {"skipped": ("2",)}, "the source key 3 was neither answered nor skipped"),
            ((PRICED,), {**REST, "skipped": ("2", "9")}, "the skipped key 9 is not one the block has"),
            ((PRICED,), {**REST, "undeleted": ("1", "3")}, "the source key 1 was answered and skipped"),
            ((), {"skipped": ("1", "2", "3"), "undeleted": ("3",)}, "the source key 3 was skipped twice"),
        ],
        ids=["unknown", "twice", "number", "idempotency-key", "missing", "skipped-unknown", "both", "skipped-twice"],
    )
    def test_one_that_does_not_fit_the_block_breaks_the_protocol(
        self, claimed: ClaimedTask, pieces: tuple[Change, ...], unsent: dict[str, tuple[str, ...]], reason: str
    ) -> None:
        host = shaped_answer(*pieces, **unsent)

        ending = run_shape(host, claimed, request(), BLOCK, preconditions=())

        assert isinstance(ending, DeliverEnding)
        assert (ending.outcome, host.stopped_for) == ("lasting", "protocol")
        assert reason in str(ending.reason)

    def test_what_the_hub_knows_of_a_change_is_never_the_hosts_word(self, claimed: ClaimedTask) -> None:
        forged = replace(PRICED, dest_ids={"1#0": "T-999"}, maybe_sent=False)

        shaped = run_shape(shaped_answer(forged, **REST), claimed, request(), BLOCK, preconditions=())

        assert isinstance(shaped, ShapedBlock)
        assert shaped.pieces == (PRICED,)

    def test_a_delete_may_be_of_any_piece_the_route_sent_before(self, claimed: ClaimedTask) -> None:
        sent_before = replace(DELETED, dest_ids={"3#0": "T-1", "3#4": "T-2"})
        last = replace(sent_before, change_id="3#4", idem_key=idem_key(BLOCK_KEY, "3#4"))

        block = replace(BLOCK, changes=(sent_before,))

        shaped = run_shape(shaped_answer(last), claimed, request(), block, preconditions=())

        assert shaped == ShapedBlock((last,))

    @pytest.mark.parametrize(
        ("frame", "reason"),
        [
            (({"type": "shaped"}, b"not arrow"), "the block is not Arrow IPC"),
            (({"type": "outcomes"}, b""), "the host sent outcomes"),
            (({"type": "end", "outcome": "done"}, b""), "a block cannot end done"),
        ],
        ids=["body", "another-answer", "end"],
    )
    def test_another_frame_breaks_the_protocol(
        self, claimed: ClaimedTask, frame: tuple[dict[str, object], bytes], reason: str
    ) -> None:
        assert run_shape(ScriptedHost(frame), claimed, request(), BLOCK, preconditions=()) == lasting(reason)

    def test_a_precondition_that_was_not_asked_breaks_the_protocol(self, claimed: ClaimedTask) -> None:
        said = ShapedBlock((PRICED,), **REST, preconditions={"1#0": frozenset({"by-the-piece", "made-up"})})
        host = ScriptedHost(({"type": "shaped"}, encode_shaped(said)))

        ending = run_shape(host, claimed, request(), BLOCK, preconditions={"by-the-piece"})

        assert ending == lasting("a piece names a precondition it was not asked about")

    def test_a_secret_in_what_the_host_got_wrong_is_masked(self, claimed: ClaimedTask) -> None:
        ending = run_shape(shaped_answer(change(TOKEN, {})), claimed, request(), BLOCK, preconditions=())

        assert ending == lasting("the piece ****#0 is of a key the block does not have")

    def test_a_block_larger_than_its_cap_once_read_breaks_the_protocol(self, claimed: ClaimedTask) -> None:
        many = tuple(replace(PRICED, change_id=f"1#{n}", record={"note": "x" * 400}) for n in range(40))

        ending = run_shape(shaped_answer(*many), claimed, request(block_cap=1_000), BLOCK, preconditions=())

        assert isinstance(ending, DeliverEnding) and "over the cap of 1000" in str(ending.reason)


class TestCurrentValuesFromARealHost:
    def test_the_destinations_records_come_back_by_change(
        self, host: HostProcess, written: str, claimed: ClaimedTask
    ) -> None:
        now = run_current(host, claimed, request(written), BLOCK)

        assert now == CurrentValues({"1#0": {"sku": "1", "by": TOKEN}, "2#0": {"sku": "2", "by": TOKEN}})

    def test_a_destination_that_cannot_be_read_is_told_apart(
        self, host: HostProcess, tmp_path: Path, claimed: ClaimedTask
    ) -> None:
        assert run_current(host, claimed, request(write(tmp_path)), BLOCK) == NoCurrentValues()

    def test_a_read_that_fails_is_a_passing_error_its_secret_masked(
        self, host: HostProcess, tmp_path: Path, claimed: ClaimedTask
    ) -> None:
        module = write(tmp_path, CURRENT.replace("# RAISES", 'raise ConnectionError("refused for " + secret)'))

        ending = run_current(host, claimed, request(module), BLOCK)

        assert isinstance(ending, DeliverEnding) and ending.outcome == "passing"
        assert "ConnectionError: refused for ****" in str(ending.reason)


class TestCurrentValuesAreChecked:
    def test_a_record_the_destination_lacks_is_none_and_one_not_known_left_out(self, claimed: ClaimedTask) -> None:
        host = ScriptedHost(({"type": "current"}, encode_current({"1#0": None})))

        assert run_current(host, claimed, request(), BLOCK) == CurrentValues({"1#0": None})

    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            (encode_current({"9#0": {}}), "a current record is of the change 9#0, which was not asked about"),
            (b"not arrow", "the block is not Arrow IPC"),
        ],
        ids=["not-asked", "body"],
    )
    def test_an_answer_that_does_not_fit_breaks_the_protocol(
        self, claimed: ClaimedTask, body: bytes, reason: str
    ) -> None:
        assert run_current(ScriptedHost(({"type": "current"}, body)), claimed, request(), BLOCK) == lasting(reason)

    def test_a_change_answered_twice_breaks_the_protocol(self, claimed: ClaimedTask) -> None:
        twice = encode_current(_Twice({"1#0": {"price": 1}, "2#0": {"price": 2}}))

        ending = run_current(ScriptedHost(({"type": "current"}, twice)), claimed, request(), BLOCK)

        assert ending == lasting("the change 1#0 was answered twice")

    def test_the_records_are_left_out_when_it_is_printed(self) -> None:
        assert "9.50" not in repr(CurrentValues({"1#0": {"price": "9.50"}}))


class _Twice(dict[str, Record | None]):
    """Records whose change ids all read as the first one's, as a forged answer names one change twice."""

    def __iter__(self) -> Iterator[str]:
        return iter(["1#0"] * len(self))
