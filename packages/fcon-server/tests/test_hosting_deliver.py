"""One block of a deliver task through a package host, from the supervisor's side (engine-tasks, decision 7; task 3.7).

The supervisor sends one `deliver` frame per block and reads the answer: the destination's
outcomes, checked against the block's change ids and statuses, or an `end` saying why it could
not. Most tests start a real host process on a package module written for the test; a host that
breaks the rules is a scripted stand-in (`ScriptedHost`), since the real host keeps them.
"""

# pyarrow ships no type information; the tests write a host's forged outcomes with it.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

import json
import logging
import threading
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pyarrow as pa
import pytest
from server_kit import ScriptedHost, a_delivery

from fcon_sdk.boundary.blocks import arrow_stream
from fcon_sdk.boundary.delivering import CrossingOutcome, SentPiece, decode_changes
from fcon_sdk.boundary.host import TOO_LATE
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.changes import Change, ChangeBlock, Outcome, Outcomes
from fcon_sdk.values import Partition
from fcon_server.data.lookups import LookupFailedError
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.hosting import session
from fcon_server.hosting.process import Crash, HostProcess, start_host
from fcon_server.hosting.session import DeliverEnding, DeliverRequest, PackageLog, run_deliver, run_ready
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

TOKEN = "tok-3f9a-secret"

WAREHOUSE = """
import os, time
from datetime import timedelta
import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

class WarehouseSettings(fc.Settings):
    token: fc.Secret = fc.Secret("shop_token")

class Warehouse(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"
    settings = WarehouseSettings
    # DELETES

    def reverse(self, ctx, block):
        return fc.Outcomes.all_applied(block)

    def write(self, ctx, block):
        ctx.log.info("writing with %s", ctx.settings.token.reveal())
        # BODY
        return fc.Outcomes({change.change_id: fc.Outcome("applied", dest_id="W-" + change.key) for change in block.changes})

orders = fc.Dataset("orders", source=MemorySource([], key="order_id"), key="order_id", change=fc.Full())
flow = fc.Flow("orders-copy", orders, to=[Warehouse("warehouse")])
"""

BLOCK = ChangeBlock(
    "d-1",
    0,
    Partition({}),
    "changes",
    "d-1:0",
    (
        Change("1#0", "upsert", "1", {"order_id": 1}, "d-1:0:1"),
        Change("2#0", "delete", "2", None, "d-1:0:2", {"2#0": "W-2"}),
    ),
)


@dataclass
class Package:
    """A package folder for the test, and the module it holds."""

    folder: Path
    module: str = ""

    def write(self, body: str = "", adding: str = "", keeps_deleted: bool = False) -> None:
        """The module: the warehouse with `body` in its `write`, and `adding` after its flow; or one that skips deletes."""
        self.module = f"shop_flows_{uuid.uuid4().hex}"
        code = WAREHOUSE.replace("        # BODY", "\n".join(" " * 8 + line for line in body.splitlines())) + adding
        code = code.replace("# DELETES", 'deletes = "skip"' if keeps_deleted else "")
        (self.folder / f"{self.module}.py").write_text(code, encoding="utf-8")

    def request(self, **changes: object) -> DeliverRequest:
        request = DeliverRequest("shop-flows", 1, (self.module,), "warehouse", secrets={"shop_token": TOKEN})
        return replace(request, **changes)  # pyright: ignore[reportArgumentType]  # the test's own changes


@pytest.fixture
def package(tmp_path: Path) -> Package:
    return Package(tmp_path)


@pytest.fixture
def host(package: Package) -> Iterator[HostProcess]:
    running = start_host([str(package.folder)])
    yield running
    running.close()


@pytest.fixture
def claimed(store: Store, tenant: Context, flow_id: UUID) -> ClaimedTask:
    with store.transaction(tenant) as tx:
        add_task(tx, NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=a_delivery(tx)))
    with store.transaction(tenant) as tx:
        found = claim(tx, default_settings())
    assert found is not None
    return found


class TestARealHost:
    def test_the_destinations_outcomes_come_back_by_change(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write()

        ending = run_deliver(host, claimed, package.request(), BLOCK)

        assert ending.outcomes == Outcomes(
            {"1#0": Outcome("applied", dest_id="W-1"), "2#0": Outcome("applied", dest_id="W-2")}
        )

    def test_a_block_whose_task_has_no_time_left_to_send_is_not_handed_to_the_package(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write()

        ending = run_deliver(host, claimed, package.request(send_within=lambda: 0.0), BLOCK)

        assert (ending.outcome, ending.reason) == ("passing", TOO_LATE)

    def test_a_block_with_time_left_goes_with_that_time(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write()

        ending = run_deliver(host, claimed, package.request(send_within=lambda: 30.0), BLOCK)

        assert ending.outcome == "done"

    def test_the_pieces_sent_come_back_beside_their_outcomes(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write()

        ending = run_deliver(host, claimed, package.request(), BLOCK)

        assert ending.pieces == (
            SentPiece("1#0", "upsert", "1", {"order_id": 1}),
            SentPiece("2#0", "delete", "2", None),
        )

    def test_the_deletes_a_destination_skips_come_back_named(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write(keeps_deleted=True)

        ending = run_deliver(host, claimed, package.request(), BLOCK)

        assert ([piece.change_id for piece in ending.pieces], ending.undeleted) == (["1#0"], ("2",))

    def test_a_reverse_of_a_piece_sent_under_another_key_is_answered(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write()
        sent = replace(BLOCK, changes=(Change("1#0", "upsert", "W-1", {"order_id": 1}, "d-1:0:1"),))

        ending = run_deliver(host, claimed, package.request(reverse=True), sent)

        assert (ending.outcome, ending.outcomes["1#0"].status) == ("done", "applied")

    def test_the_host_delivers_one_block_after_another(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write()

        run_deliver(host, claimed, package.request(), BLOCK)
        again = run_deliver(host, claimed, package.request(), replace(BLOCK, block_no=1))

        assert again.outcome == "done"

    def test_a_log_line_is_logged_masked(
        self, host: HostProcess, package: Package, claimed: ClaimedTask, caplog: pytest.LogCaptureFixture
    ) -> None:
        package.write()

        with caplog.at_level(logging.INFO, logger="fcon.hosting"):
            run_deliver(host, claimed, package.request(), BLOCK)

        assert f"task {claimed.id}, fcon.flow.warehouse: writing with ****" in caplog.text
        assert TOKEN not in caplog.text

    def test_a_retry_ends_passing_with_its_wait_and_its_reason_masked(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write("raise fc.Retry(timedelta(seconds=90), 'busy ' + ctx.settings.token.reveal())")

        ending = run_deliver(host, claimed, package.request(), BLOCK)

        assert ending == DeliverEnding("passing", reason="busy ****", retry_after=timedelta(seconds=90))

    def test_a_host_that_dies_mid_block_is_a_crash_the_task_caused(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write("os._exit(5)")

        ending = run_deliver(host, claimed, package.request(), BLOCK)

        assert ending == DeliverEnding("crashed", crash=Crash("exited", caused_by_task=True, exit_status=5))

    def test_a_host_stopped_for_its_time_limit_is_a_crash_the_task_caused(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write("time.sleep(60)")
        timer = threading.Timer(1.0, host.stop, args=("time_limit",))
        timer.start()

        ending = run_deliver(host, claimed, package.request(), BLOCK)

        assert ending.crash is not None
        assert (ending.outcome, ending.crash.kind, ending.crash.caused_by_task) == ("crashed", "time_limit", True)


def outcomes(
    *answers: CrossingOutcome, skipped: tuple[str, ...] = (), undeleted: tuple[str, ...] = ()
) -> tuple[dict[str, object], bytes]:
    """An `outcomes` frame of these answers and source keys sent nothing, written as a host would, whatever they say."""
    names = ("change_id", "status", "dest_id", "reason", "op", "key")
    columns: dict[str, list[str | None]] = {name: [getattr(each, name) for each in answers] for name in names}
    columns["record"] = [None if each.record is None else json.dumps(each.record) for each in answers]
    columns = {name: values + [None] * len(skipped + undeleted) for name, values in columns.items()}
    columns["skipped_key"] = [None] * len(answers) + list(skipped) + [None] * len(undeleted)
    columns["undeleted_key"] = [None] * len(answers + skipped) + list(undeleted)
    fields = [pa.field(name, pa.string()) for name in columns]
    return {"type": "outcomes"}, arrow_stream(fields, [pa.array(values, pa.string()) for values in columns.values()])


BOTH = (
    CrossingOutcome("1#0", "applied", key="1", record={"order_id": 1}),
    CrossingOutcome("2#0", "already_current", op="delete", key="2"),
)


SKIPPED_NINE = "9"  # a source key, listed as skipped, of a change the block does not have
SKIPPED_ONE = "1"
LOOKUP: tuple[dict[str, object], bytes] = ({"type": "lookup", "dataset": "customers", "keys": ["c1"]}, b"")


class TestAHostThatBreaksTheRules:
    def test_the_block_crosses_with_its_description_and_changes(self, claimed: ClaimedTask, package: Package) -> None:
        host = ScriptedHost(outcomes(*BOTH))

        run_deliver(host, claimed, package.request(reverse=True, settings={"environment": {"region": "in"}}), BLOCK)

        (sent,) = host.told()
        assert {key: value for key, value in sent.header.items() if key not in ("modules", "secrets")} == {
            "type": "deliver",
            "package": "shop-flows",
            "contract": 1,
            "route": "warehouse",
            "settings": {"environment": {"region": "in"}},
            "block_cap": 32 * 1024 * 1024,
            "delivery_id": "d-1",
            "block_no": 0,
            "partition": {"values": {}, "starts_at": None, "ends_at": None},
            "kind": "changes",
            "block_key": "d-1:0",
            "reverse": True,
        }
        assert decode_changes(sent.body) == list(BLOCK.changes)

    @pytest.mark.parametrize(
        ("answers", "reason"),
        [
            ((*BOTH, CrossingOutcome("9#0", "applied", key="9")), "the piece 9#0 is of a key the block does not have"),
            ((*BOTH, CrossingOutcome("1#0", "refused", key="1")), "the piece 1#0 was answered twice"),
            (
                (CrossingOutcome("1#0", "applied", key="1"), CrossingOutcome("2#0", "lost", key="2")),
                "a piece cannot be lost",
            ),
            ((BOTH[0],), "the source key 2 was neither answered nor skipped"),
            ((*BOTH, SKIPPED_NINE), "the skipped key 9 is not one the block has"),
            ((*BOTH, SKIPPED_ONE), "the source key 1 was answered and skipped"),
            ((BOTH[0], "2", "2"), "the source key 2 was skipped twice"),
        ],
        ids=[
            "unknown-key",
            "twice",
            "status",
            "unanswered",
            "skipped-unknown",
            "answered-and-skipped",
            "skipped-twice",
        ],
    )
    def test_outcomes_that_do_not_answer_the_block_break_the_protocol(
        self, claimed: ClaimedTask, package: Package, answers: tuple[CrossingOutcome | str, ...], reason: str
    ) -> None:
        pieces = tuple(each for each in answers if isinstance(each, CrossingOutcome))
        host = ScriptedHost(outcomes(*pieces, skipped=tuple(each for each in answers if isinstance(each, str))))

        ending = run_deliver(host, claimed, package.request(), BLOCK)

        assert (ending.outcome, ending.reason) == ("lasting", f"the package host broke the protocol: {reason}")
        assert host.stopped_for == "protocol"

    @pytest.mark.parametrize(
        ("undeleted", "reason"),
        [
            (("2", "9"), "the skipped key 9 is not one the block has"),
            (("1", "2"), "the source key 1 was answered and skipped"),
        ],
        ids=["unknown", "answered"],
    )
    def test_deletes_said_skipped_that_do_not_fit_the_block_break_the_protocol(
        self, claimed: ClaimedTask, package: Package, undeleted: tuple[str, ...], reason: str
    ) -> None:
        host = ScriptedHost(outcomes(BOTH[0], undeleted=undeleted))

        ending = run_deliver(host, claimed, package.request(), BLOCK)

        assert ending.reason == f"the package host broke the protocol: {reason}"

    @pytest.mark.parametrize(
        ("frame", "reason"),
        [
            (({"type": "block"}, b""), "the host sent block"),
            (({"type": "end", "outcome": "done"}, b""), "a block cannot end done"),
            (({"type": "end", "outcome": "passing", "retry_after_s": -1}, b""), "a wait of -1 seconds"),
            (({"type": "outcomes"}, b"not arrow"), "the block is not Arrow IPC"),
        ],
        ids=["frame", "end", "wait", "body"],
    )
    def test_a_forged_frame_breaks_the_protocol(
        self, claimed: ClaimedTask, package: Package, frame: tuple[dict[str, object], bytes], reason: str
    ) -> None:
        host = ScriptedHost(frame)

        ending = run_deliver(host, claimed, package.request(), BLOCK)

        assert ending.outcome == "lasting"
        assert reason in str(ending.reason)

    def test_dest_ids_and_reasons_are_masked_and_cut(self, claimed: ClaimedTask, package: Package) -> None:
        host = ScriptedHost(
            outcomes(
                CrossingOutcome("1#0", "applied", f"id {TOKEN}", key="1"),
                CrossingOutcome("2#0", "refused", None, "x" * 5000, key="2"),
            )
        )

        ending = run_deliver(host, claimed, package.request(), BLOCK)

        assert ending.outcomes["1#0"].dest_id == "id ****"
        assert len(ending.outcomes["2#0"].reason or "") == 2_000

    def test_a_pieces_key_and_record_are_masked_again(self, claimed: ClaimedTask, package: Package) -> None:
        sent = CrossingOutcome("1#0", "applied", key=f"1 {TOKEN}", record={"note": f"for {TOKEN}"})

        ending = run_deliver(ScriptedHost(outcomes(sent, skipped=("2",))), claimed, package.request(), BLOCK)

        assert ending.pieces == (SentPiece("1#0", "upsert", "1 ****", {"note": "for ****"}),)

    def test_a_source_change_the_route_skipped_needs_no_outcome(self, claimed: ClaimedTask, package: Package) -> None:
        host = ScriptedHost(outcomes(BOTH[0], skipped=("2",)))

        ending = run_deliver(host, claimed, package.request(), BLOCK)

        assert (ending.outcome, list(ending.outcomes)) == ("done", ["1#0"])

    def test_a_lasting_end_keeps_its_reason_masked(self, claimed: ClaimedTask, package: Package) -> None:
        host = ScriptedHost(({"type": "end", "outcome": "lasting", "reason": f"refused {TOKEN}"}, b""))

        assert run_deliver(host, claimed, package.request(), BLOCK) == DeliverEnding("lasting", reason="refused ****")

    def test_a_crash_frame_is_a_crash(self, claimed: ClaimedTask, package: Package) -> None:
        host = ScriptedHost(({"type": "crash", "kind": "out_of_memory"}, b""))

        assert run_deliver(host, claimed, package.request(), BLOCK).outcome == "crashed"

    def test_a_host_that_sends_nothing_has_crashed(self, claimed: ClaimedTask, package: Package) -> None:
        assert run_deliver(ScriptedHost(), claimed, package.request(), BLOCK).outcome == "crashed"

    def test_a_host_gone_while_the_supervisor_talks_to_it_has_crashed(
        self, claimed: ClaimedTask, package: Package
    ) -> None:
        assert run_deliver(ScriptedHost(broken=True), claimed, package.request(), BLOCK).outcome == "crashed"


# -- pieces ready to be written (approval-gate, decision 1) --------------------------------------------

READY = replace(
    BLOCK,
    changes=(
        Change("1#1", "upsert", "1-B", {"price": Decimal("9.50"), "note": f"for {TOKEN}"}, "first-idem-1"),
        Change("1#0", "upsert", "1-A", {"line": 1}, "first-idem-0"),
    ),
)
WRITTEN = (CrossingOutcome("1#1", "applied", key="1-B"), CrossingOutcome("1#0", "applied", key="1-A"))
NOT_TRANSFORMED = """
@flow.route("warehouse").transform
def broken(change, ctx):
    raise TypeError("a ready piece is never transformed")
"""


class TestReadyPieces:
    def test_they_are_written_as_they_are(self, host: HostProcess, package: Package, claimed: ClaimedTask) -> None:
        seen = "[(c.change_id, c.key, c.idem_key, sorted(c.record)) for c in block.changes]"
        package.write(f"raise fc.Fail(str({seen}))", adding=NOT_TRANSFORMED)

        ending = run_ready(host, claimed, package.request(), READY)

        assert ending.reason == str(
            [("1#1", "1-B", "first-idem-1", ["note", "price"]), ("1#0", "1-A", "first-idem-0", ["line"])]
        )

    def test_their_outcomes_come_back_by_change(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write()

        ending = run_ready(host, claimed, package.request(), READY)

        assert ending.outcomes == Outcomes(
            {"1#1": Outcome("applied", dest_id="W-1-B"), "1#0": Outcome("applied", dest_id="W-1-A")}
        )

    def test_an_emptied_slice_is_sent_as_one_empty_complete_block(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write("raise fc.Fail(f'{block.kind} {len(block.changes)}')")

        ending = run_ready(host, claimed, package.request(), replace(BLOCK, kind="complete", changes=()))

        assert ending.reason == "complete 0"

    def test_the_pieces_given_back_are_those_sent_masked_whatever_the_host_says_of_them(
        self, claimed: ClaimedTask, package: Package
    ) -> None:
        forged = replace(WRITTEN[1], op="delete", key="another", record={"line": 99})

        ending = run_ready(ScriptedHost(outcomes(WRITTEN[0], forged)), claimed, package.request(), READY)

        assert ending.pieces == (
            SentPiece("1#1", "upsert", "1-B", {"price": "9.50", "note": "for ****"}),
            SentPiece("1#0", "upsert", "1-A", {"line": 1}),
        )

    @pytest.mark.parametrize(
        ("frame", "reason"),
        [
            (outcomes(WRITTEN[0]), "the piece 1#0 was not answered"),
            (outcomes(*WRITTEN, CrossingOutcome("1#2", "applied", key="1")), "the piece 1#2 is not one the block has"),
            (outcomes(*WRITTEN, WRITTEN[0]), "the piece 1#1 was answered twice"),
            (outcomes(WRITTEN[0], replace(WRITTEN[1], status="lost")), "a piece cannot be lost"),
            (outcomes(*WRITTEN, skipped=("1",)), "a block sent as it is has nothing to skip"),
            (outcomes(*WRITTEN, undeleted=("1",)), "a block sent as it is has nothing to skip"),
        ],
        ids=["unanswered", "unknown", "twice", "status", "skipped", "undeleted"],
    )
    def test_an_answer_that_does_not_fit_the_pieces_breaks_the_protocol(
        self, claimed: ClaimedTask, package: Package, frame: tuple[dict[str, object], bytes], reason: str
    ) -> None:
        host = ScriptedHost(frame)

        ending = run_ready(host, claimed, package.request(), READY)

        assert (ending.outcome, ending.reason) == ("lasting", f"the package host broke the protocol: {reason}")
        assert host.stopped_for == "protocol"

    def test_a_lookup_breaks_the_protocol(self, claimed: ClaimedTask, package: Package) -> None:
        ending = run_ready(ScriptedHost(LOOKUP), claimed, package.request(), READY)

        assert ending.reason == "the package host broke the protocol: the host sent lookup"


def test_the_cap_on_a_packages_log_lines_counts_across_a_tasks_blocks(
    claimed: ClaimedTask, package: Package, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(session, "LOGGED_LINES", 2)
    header: dict[str, object] = {"type": "log", "level": "INFO", "logger": "fcon.flow.warehouse", "message": "writing"}
    line = (header, b"")
    package_log = PackageLog(claimed, Redactor())

    with caplog.at_level(logging.INFO, logger="fcon.hosting"):
        for _ in range(2):
            run_deliver(ScriptedHost(line, line, outcomes(*BOTH)), claimed, package.request(), BLOCK, package_log)

    assert f"task {claimed.id} logged more than 2 lines; the rest are dropped" in caplog.text
    assert caplog.text.count("fcon.flow.warehouse: writing") == 2


# -- lookups (route-transforms, decision 4) ----------------------------------------------------------

ADDS_NAME = """
from dataclasses import replace

@flow.route("warehouse").transform
def add_name(change, ctx):
    if change.op == "delete":
        return change
    customer = ctx.lookup("customers").get("c1")
    return replace(change, record={**change.record, "customer": customer["name"]})
"""


class Customers:
    """The lookups a test's supervisor serves: one customer, of that name."""

    def __init__(self, name: str = "Ada") -> None:
        self.name = name

    def records(self, dataset: str, keys: Sequence[str]) -> Mapping[str, Mapping[str, object]]:
        return {"c1": {"id": "c1", "name": self.name}} if "c1" in keys else {}


class NoCustomers:
    """The lookups of a package that has no dataset "customers"."""

    def records(self, dataset: str, keys: Sequence[str]) -> Mapping[str, Mapping[str, object]]:
        raise LookupFailedError(f"no dataset {dataset} to look up")


class TestLookups:
    def test_a_route_transforms_lookup_is_answered_by_the_supervisor(
        self, host: HostProcess, package: Package, claimed: ClaimedTask
    ) -> None:
        package.write(adding=ADDS_NAME)

        ending = run_deliver(host, claimed, package.request(), BLOCK, lookups=Customers())

        assert [piece.record for piece in ending.pieces if piece.op == "upsert"] == [{"order_id": 1, "customer": "Ada"}]

    def test_a_lookup_that_cannot_be_answered_is_refused_naming_why(
        self, claimed: ClaimedTask, package: Package
    ) -> None:
        host = ScriptedHost(LOOKUP, outcomes(*BOTH))

        run_deliver(host, claimed, package.request(), BLOCK, lookups=NoCustomers())

        refused = [frame for frame in host.told() if frame.type == "lookup_failed"]
        assert [frame.header.get("reason") for frame in refused] == ["no dataset customers to look up"]

    def test_a_lookups_answer_over_the_block_cap_ends_the_block_lasting(
        self, claimed: ClaimedTask, package: Package
    ) -> None:
        host = ScriptedHost(LOOKUP)

        long_named = Customers("A" * 10_000)

        ending = run_deliver(host, claimed, package.request(block_cap=8_000), BLOCK, lookups=long_named)

        assert (ending.outcome, ending.reason, host.stopped_for) == (
            "lasting",
            "the answer to a lookup of customers is over the block cap of 8000 bytes",
            "protocol",
        )


SIGN_IN = {"scheme": "Bearer", "origin": "https://erp.example.test", "allow_http": False}
REJECTED: tuple[dict[str, object], bytes] = (
    {"type": "end", "outcome": "token_rejected", "reason": "the system turned down the access token"},
    b"",
)


class TestASignedInDelivery:
    def test_the_deliver_frame_carries_the_tasks_sign_in(self, claimed: ClaimedTask, package: Package) -> None:
        host = ScriptedHost(REJECTED)

        run_deliver(host, claimed, package.request(sign_in=SIGN_IN), BLOCK)

        assert host.told()[0].header["sign_in"] == SIGN_IN

    def test_a_block_that_signs_in_may_end_with_its_token_rejected(
        self, claimed: ClaimedTask, package: Package
    ) -> None:
        ending = run_deliver(ScriptedHost(REJECTED), claimed, package.request(sign_in=SIGN_IN), BLOCK)

        assert ending.outcome == "token_rejected"

    def test_a_block_that_signs_in_no_way_ending_with_its_token_rejected_breaks_the_protocol(
        self, claimed: ClaimedTask, package: Package
    ) -> None:
        ending = run_deliver(ScriptedHost(REJECTED), claimed, package.request(), BLOCK)

        assert ending.outcome == "lasting"
        assert "a block cannot end token_rejected" in str(ending.reason)
