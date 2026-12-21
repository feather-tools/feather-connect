"""The package host: a process that runs only a package's code, one task at a time, for its supervisor (#42 point 6; R2.17).

It is started as `python -m fcon_sdk.boundary` with no database address and no server secret in
its environment, and speaks frames on its standard input and output; at start it keeps a private
copy of its output for the frames and points file descriptor 1 at standard error, so anything
the package prints cannot corrupt them (host-boundary decision 2).

For a `read` task it imports the package, refuses a contract it does not support, resolves the
source's settings with the secrets handed over, and reads, or, for a pushed dataset's scheduled
comparison (`list_all`), lists every record and keeps the slice's own, passing on no closed-through
time, as each bucket lists for itself (an event seal's read, of events given
or keys fetched, is `event_reads.py`'s): a slice of a dataset read from a table
through its row's source, the table's field set on each record to the row's name (#94). Each block's records go through the
dataset transforms and the shape check (an invalid record is marked with its reason, not dropped,
#49 round 5), are masked of the task's secrets and sent beside their source keys (round 6); then
the host waits for the supervisor's answer before reading on (decision 3). It ends the task with
an `end` frame saying how (decision 7), or a `crash` frame when it runs out of memory.

A `test` task runs a dataset's source's or a route's destination's `test` with the connection's
values, and ends `ok`, `failed` with the reason masked, or `no_test` for a connector without one
(connection-secrets decision 6). A `check` task runs a connector package's self-check
(`self_check.py`) with both sides' values, and ends `ok` or `failed` with its lines.

A connector bound from a connector package's stream or operation is refused before its first
call when its task was given no value of its side: "read not configured" or "write not
configured" (`fcon_sdk.kit.sides`; connector-packages, design decision 4).

A `read` or `deliver` frame naming a `budget` gives the task a web client that asks the supervisor
for calls (`context.web_client`); a read from a position whose source estimates its calls sends the
estimate first. A wait ends the read, or the delivery's block, `waiting` for the budget until its
time, and a never ends it lasting (`endings.budget_ended`). Every ending of a read and every answer
to a block carries `calls`, those counted since the last report, so the supervisor gives back
exactly what a block did not spend (call-budgets, design decisions 6 and 7).
"""

import os
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import IO, cast

from fcon_sdk.boundary.blocks import CrossingRecord, closing, encode_block
from fcon_sdk.boundary.context import HostContext, Wire, cut, masked, masked_record, web_client
from fcon_sdk.boundary.crossing import crossing
from fcon_sdk.boundary.delivering import decode_changes, encode_outcomes
from fcon_sdk.boundary.endings import ended
from fcon_sdk.boundary.event_reads import EventRecord, events_of, read_events, read_fetched
from fcon_sdk.boundary.frames import BLOCK_CAP, Frame, ProtocolError, read_frame
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.boundary.self_check import CheckTask, run_check
from fcon_sdk.boundary.web import BudgetStop, SignIn
from fcon_sdk.changes import (
    Block,
    BlockKind,
    Change,
    ChangeBlock,
    Fail,
    Outcome,
    Outcomes,
    Record,
)
from fcon_sdk.connectors import Destination, Source, implements
from fcon_sdk.contract import check_contract
from fcon_sdk.core.keys import record_key
from fcon_sdk.core.partitions import slice_values, values_key
from fcon_sdk.core.route_pieces import RouteShaping, shaped_block, skipped_keys
from fcon_sdk.core.sending import outcomes_of
from fcon_sdk.declarations import Dataset, Route
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit.sides import check_side
from fcon_sdk.reading import import_declarations
from fcon_sdk.settings import Settings
from fcon_sdk.values import JsonValue, Partition, Position, is_count

OUT_OF_MEMORY_EXIT = 3  # the host's exit status after it reported running out of memory


@dataclass(frozen=True)
class ReadTask:
    """A `read` task as the supervisor sends it: whose package, which dataset, from where, with what settings and secrets."""

    package: str
    contract: int
    modules: tuple[str, ...]
    dataset: str
    position: Position
    partition: Partition | None
    settings: Mapping[str, Mapping[str, object]]  # by layer: "project", "environment"
    secrets: Mapping[str, str]
    block_cap: int
    events: tuple[EventRecord, ...] | None = None  # an event seal's full events, in the source's order
    fetch: tuple[str, ...] | None = None  # an event seal's keys to fetch
    fetch_batch_size: int = 1
    list_all: bool = False  # a pushed dataset's scheduled comparison: every record listed, the slice's kept
    sign_in: JsonValue = None  # a connection that signs in: its scheme and base origin (`web.SignIn`)
    budget: str | None = None  # the budget its dataset reads through, when it names one

    @classmethod
    def from_header(cls, header: Mapping[str, JsonValue], body: bytes = b"") -> ReadTask:
        """The task a `read` frame's header describes; an event seal's events' records are in its `body`."""
        spelled = cast(dict[str, JsonValue] | None, header.get("partition"))
        return cls(
            package=cast(str, header["package"]),
            contract=cast(int, header["contract"]),
            modules=tuple(cast(list[str], header["modules"])),
            dataset=cast(str, header["dataset"]),
            position=header.get("position"),
            partition=None if spelled is None else _partition(spelled),
            settings=cast(dict[str, dict[str, object]], header.get("settings") or {}),
            secrets=cast(dict[str, str], header.get("secrets") or {}),
            block_cap=cast(int, header.get("block_cap") or BLOCK_CAP),
            events=events_of(header.get("events"), body),
            fetch=None if header.get("fetch") is None else tuple(cast(list[str], header["fetch"])),
            fetch_batch_size=cast(int, header.get("fetch_batch_size") or 1),
            list_all=header.get("list_all") is True,
            sign_in=header.get("sign_in"),
            budget=cast(str | None, header.get("budget")),
        )


def _partition(spelled: Mapping[str, JsonValue]) -> Partition:
    """A partition as the supervisor spells it: its values, and its range in ISO 8601."""
    starts, ends = (cast(str | None, spelled.get(name)) for name in ("starts_at", "ends_at"))
    return Partition(
        cast(dict[str, JsonValue], spelled["values"]),
        None if starts is None else datetime.fromisoformat(starts),
        None if ends is None else datetime.fromisoformat(ends),
    )


@dataclass(frozen=True)
class DeliverTask:
    """A `deliver` task as the supervisor sends it: whose package, which route, its settings and secrets, and the block.

    The block's changes come in the frame's body; the header describes the block: its delivery,
    number, slice, kind and key, and whether the delivery is being reversed.
    """

    package: str
    contract: int
    modules: tuple[str, ...]
    route: str  # its name in the package
    settings: Mapping[str, Mapping[str, object]]  # by layer: "project", "environment"
    secrets: Mapping[str, str]
    block_cap: int
    delivery_id: str
    block_no: int
    partition: Partition
    kind: BlockKind
    block_key: str
    reverse: bool
    sign_in: JsonValue = None  # a connection that signs in: its scheme and base origin (`web.SignIn`)
    budget: str | None = None  # the budget its route writes through, when it names one

    @classmethod
    def from_header(cls, header: Mapping[str, JsonValue]) -> DeliverTask:
        """The task a `deliver` frame's header describes."""
        return cls(
            package=cast(str, header["package"]),
            contract=cast(int, header["contract"]),
            modules=tuple(cast(list[str], header["modules"])),
            route=cast(str, header["route"]),
            settings=cast(dict[str, dict[str, object]], header.get("settings") or {}),
            secrets=cast(dict[str, str], header.get("secrets") or {}),
            block_cap=cast(int, header.get("block_cap") or BLOCK_CAP),
            delivery_id=cast(str, header["delivery_id"]),
            block_no=cast(int, header["block_no"]),
            partition=_partition(cast(dict[str, JsonValue], header["partition"])),
            kind=cast(BlockKind, header["kind"]),
            block_key=cast(str, header["block_key"]),
            reverse=header.get("reverse") is True,
            sign_in=header.get("sign_in"),
            budget=cast(str | None, header.get("budget")),
        )


@dataclass(frozen=True)
class TestTask:
    """A `test` task as the command sends it: whose package, which dataset's or route's connector, its values."""

    package: str
    contract: int
    modules: tuple[str, ...]
    kind: str  # "dataset" for its source, "route" for its destination
    name: str  # the entry's name in the package
    settings: Mapping[str, Mapping[str, object]]  # by layer: "project", "environment"
    secrets: Mapping[str, str]
    slice: Partition | None = None  # the row whose source is tested, for a dataset read from a table (#94)

    @classmethod
    def from_header(cls, header: Mapping[str, JsonValue]) -> TestTask:
        """The task a `test` frame's header describes."""
        return cls(
            package=cast(str, header["package"]),
            contract=cast(int, header["contract"]),
            modules=tuple(cast(list[str], header["modules"])),
            kind=cast(str, header["kind"]),
            name=cast(str, header["name"]),
            settings=cast(dict[str, dict[str, object]], header.get("settings") or {}),
            secrets=cast(dict[str, str], header.get("secrets") or {}),
            slice=None if header.get("slice") is None else Partition(cast(dict[str, JsonValue], header["slice"])),
        )


def _owned(dataset: Dataset, partition: Partition | None, records: Sequence[Record]) -> Sequence[Record]:
    """The records, each set to the slice's row when the dataset is read from a table: what a row reads is its own."""
    table = dataset.table
    if table is None or partition is None:
        return records
    row = partition.values[table.field]
    return [{**record, table.field: row} for record in records]


def _of_slice(dataset: Dataset, partition: Partition | None, records: Sequence[Record]) -> Sequence[Record]:
    """The records `list_all` gave that are the slice's own, by their key's slice; one without a key crosses, set aside."""
    if partition is None:
        return records
    wanted = values_key(partition.values)
    return [
        record
        for record in records
        if record.get(dataset.key_field) is None
        or values_key(slice_values(dataset.scheme, record, record_key(record, dataset.key_field))) == wanted
    ]


def _block_body(
    task: ReadTask, dataset: Dataset, block: Block, ctx: HostContext, redactor: Redactor
) -> tuple[bytes, list[str]]:
    """The block's records as they cross: the slice's when listed, their row's, transformed, checked, masked.

    And the keys of those a transform skipped, masked: read all the same, so a complete read keeps them.
    """
    listed = _of_slice(dataset, task.partition, block.records) if task.list_all else block.records
    records = _owned(dataset, task.partition, listed)
    crossed: list[CrossingRecord] = []
    skipped: list[str] = []
    for record in records:
        each = crossing(dataset, record, ctx)
        if each is None:
            skipped.append(redactor.text(str(record[dataset.key_field])))
        else:
            crossed.append(each)
    return encode_block([masked_record(redactor, each) for each in crossed]), skipped


def _read(task: ReadTask, dataset: Dataset, ctx: HostContext, wire: Wire) -> dict[str, object] | None:
    """Reads the dataset block by block, waiting for the supervisor's answer after each.

    Gives the `end` frame's fields, or None when the supervisor said `stop`. Raises what the
    source or the transforms raise, and `ProtocolError` for an answer that is neither.
    """
    source = dataset.source_of(task.partition)
    blocks: Iterator[Block] = source.list_all(ctx) if task.list_all else source.read(ctx, task.position, task.partition)
    try:
        for block in blocks:
            body, skipped = _block_body(task, dataset, block, ctx, wire.redactor)
            if len(body) > task.block_cap:
                raise Fail(f"a block of {len(body)} bytes is over the cap of {task.block_cap}: yield smaller blocks")
            calls = ctx.http.take_calls()
            wire.send(
                "block",
                body,
                cursor=block.cursor,
                deletes=len(block.deletes),  # a count: the supervisor cannot store them yet (#53)
                last=block.last,
                read=len(block.records),
                calls=calls,
                # a listing read is one bucket's: its source's word would close the whole dataset (webhooks review 2)
                **closing(None if task.list_all else block.closed_through),
                **({"skipped": skipped} if skipped else {}),
            )
            answer = wire.receive()
            if answer.type == "stop":
                return None
            if answer.type != "ack":
                raise ProtocolError(f"a block was answered with {answer.type}")
            ctx.next_block()
            if answer.header.get("cancel") is True:
                ctx.cancelled = True
                return {"outcome": "cancelled", "complete": False}
            if block.last:
                return {"outcome": "done", "complete": True}
        return {"outcome": "done", "complete": False}
    finally:
        close = getattr(blocks, "close", None)
        if close is not None:
            close()


def _read_of(task: ReadTask, dataset: Dataset, ctx: HostContext, wire: Wire) -> dict[str, object] | None:
    """Runs the read the task asks for: of the events given, of the keys to fetch, or from its position."""
    if task.events is not None:
        return read_events(dataset, task.events, ctx, wire)
    if task.fetch is not None:
        return read_fetched(dataset, task.fetch, task.fetch_batch_size, ctx, wire)
    if task.budget is not None and not task.list_all:
        _send_estimate(dataset.source_of(task.partition), task, ctx)
    return _read(task, dataset, ctx, wire)


def _send_estimate(source: Source, task: ReadTask, ctx: HostContext) -> None:
    """Sends the supervisor the calls the source expects the read to make, when it says (R6.12).

    Raises `FlowCodeError` for an estimate that is not a whole number of 0 or more, and
    `BudgetStop` when the supervisor says to wait or that the read never fits.
    """
    estimate = source.estimate_calls(ctx, task.position, task.partition)
    if estimate is None:
        return
    if not is_count(estimate, 0):
        raise FlowCodeError(
            "bad-estimate",
            f"dataset {task.dataset}",
            f"the source estimated {estimate!r} calls",
            "Return a whole number of 0 or more from estimate_calls, or None when it cannot tell.",
        )
    ctx.http.estimate(estimate)


def _dataset(task: ReadTask) -> Dataset:
    """The task's dataset, from the package's declarations; raises `FlowCodeError` when it is not declared."""
    check_contract(task.package, task.contract)
    found = next((each for each in import_declarations(*task.modules).datasets if each.name == task.dataset), None)
    if found is None:
        raise FlowCodeError(
            "dataset-not-declared",
            task.package,
            f"the package declares no dataset {task.dataset}",
            "Install the package version that declares it.",
        )
    return found


def _settings(task: ReadTask | DeliverTask | TestTask, connector: Source | Destination) -> Settings | None:
    """A connector's settings in force for this task: the claim's values and the handed-over secrets.

    The fields a package's sign-in names but its base address are the worker's alone: they are
    not needed (oauth2-tokens, design decision 6). Raises `FlowCodeError` for a package's
    connector whose side the task was given no value of, and for values its settings refuse.
    """
    check_side(connector, task.settings, task.secrets)
    settings_class = connector.settings
    if settings_class is None:
        return None
    sign_in = None if connector.binding is None else connector.binding.package.sign_in
    return settings_class.resolve(
        project=task.settings.get("project", {}),
        environment=cast(Mapping[str, str], task.settings.get("environment", {})),
        secrets=task.secrets,
        worker_only=frozenset() if sign_in is None else sign_in.worker_only(),
    ).values


def _run_read(task: ReadTask, wire: Wire) -> dict[str, object] | None:
    """Runs the read task and gives how it ended, as the `end` frame's fields with its calls; None when stopped.

    Raises `ProtocolError` when the supervisor breaks the protocol, and `MemoryError`.
    """
    http = web_client(wire, SignIn.of_task(task.sign_in, task.secrets), task.budget)
    try:
        dataset = _dataset(task)
        settings = _settings(task, dataset.source_of(task.partition))
        with HostContext(settings, dataset.name, wire, http) as ctx:
            ending = _read_of(task, dataset, ctx, wire)
    except ProtocolError, MemoryError:  # a broken wire, or no memory left, ends the host (never an `end` frame)
        raise
    except (Exception, BudgetStop) as err:  # noqa: BLE001  # every error of the package's, and a budget's stop, classed as `ended` says
        ending = ended(err, "the source asked to try again")
    return None if ending is None else ending | {"calls": http.take_calls()}


def _route(task: DeliverTask) -> tuple[Route, RouteShaping]:
    """The task's route, from the package's declarations, and how it shapes what it sends.

    Raises `FlowCodeError` when the route is not declared.
    """
    check_contract(task.package, task.contract)
    flows = import_declarations(*task.modules).flows
    found = next(((flow, route) for flow in flows for route in flow.routes if route.local_name == task.route), None)
    if found is None:
        raise FlowCodeError(
            "route-not-declared",
            task.package,
            f"the package declares no route {task.route}",
            "Install the package version that declares it.",
        )
    flow, route = found
    return route, RouteShaping(route.transforms, route.table_transforms, flow.dataset.key_field)


def _tested_connector(task: TestTask) -> Source | Destination:
    """The connector the test task names: a dataset's source or a route's destination.

    Raises `ProtocolError` for a kind that is neither, and `FlowCodeError` for an entry the
    package does not declare.
    """
    if task.kind not in ("dataset", "route"):
        raise ProtocolError(f"a test of a {task.kind}, not of a dataset or a route")
    check_contract(task.package, task.contract)
    declared = import_declarations(*task.modules)
    found: Source | Destination | None
    if task.kind == "dataset":  # a table dataset's slice tests its row's source (#94)
        dataset = next((dataset for dataset in declared.datasets if dataset.name == task.name), None)
        found = None if dataset is None else dataset.source_of(task.slice)
    else:
        routes = {route.local_name: route.connector for flow in declared.flows for route in flow.routes}
        found = routes.get(task.name)
    if found is None:
        raise FlowCodeError(
            f"{task.kind}-not-declared",
            task.package,
            f"the package declares no {task.kind} {task.name}",
            "Install the package version that declares it.",
        )
    return found


def _run_test(task: TestTask, wire: Wire) -> dict[str, object]:
    """Runs the connector's test and gives how it ended, as the `end` frame's fields.

    `ok` when it returns, `no_test` when the connector has none, else `failed` with the reason:
    a `Fail`'s own, a flow code error's code and message, any other error's kind and text.
    Raises `ProtocolError` and `MemoryError`, which end the host.
    """
    try:
        connector = _tested_connector(task)
        if not implements(connector, "test"):
            return {"outcome": "no_test"}
        with HostContext(_settings(task, connector), task.name, wire) as ctx:
            connector.test(ctx)
    except ProtocolError, MemoryError:  # a broken wire, or no memory left, ends the host (never an `end` frame)
        raise
    except Fail as err:
        return {"outcome": "failed", "reason": err.reason}
    except FlowCodeError as err:
        return {"outcome": "failed", "reason": f"{err.code}: {err}"}
    except Exception as err:  # noqa: BLE001  # any error of the package's is the test's failure, said as it came
        return {"outcome": "failed", "reason": f"{type(err).__name__}: {err}"}
    return {"outcome": "ok"}


def _masked_outcomes(redactor: Redactor, outcomes: Outcomes) -> Outcomes:
    """The outcomes with every secret masked in their destination ids and reasons, each cut to a header's text."""
    return Outcomes(
        {
            change_id: Outcome(
                each.status,
                None if each.dest_id is None else cut(redactor.text(each.dest_id)),
                reason=None if each.reason is None else cut(redactor.text(each.reason)),
            )
            for change_id, each in outcomes.items()
        }
    )


def _masked_pieces(redactor: Redactor, pieces: Sequence[Change]) -> list[Change]:
    """The pieces sent with every secret masked in their keys and records, as the ledger will keep them."""
    return [
        replace(
            piece,
            key=redactor.text(piece.key),
            record=None if piece.record is None else masked(redactor, piece.record),
        )
        for piece in pieces
    ]


def _run_deliver(task: DeliverTask, body: bytes, wire: Wire) -> tuple[str, bytes, dict[str, object]]:
    """Sends the block to the route's destination and gives the frame that answers: `outcomes`, or `end`.

    The block's source changes go through the route's transforms first (`shaped_block`); a
    reverse sends the pieces the ledger recorded as they come, never transformed again. The
    outcomes answer each piece sent, beside the piece itself, then name the source keys the
    transforms skipped (`skipped_keys`). Either frame carries the block's `calls`. Raises
    `ProtocolError` for a body the hub never sends, and `MemoryError`.
    """
    changes = tuple(decode_changes(body))
    block = ChangeBlock(task.delivery_id, task.block_no, task.partition, task.kind, task.block_key, changes)
    http = web_client(wire, SignIn.of_task(task.sign_in, task.secrets), task.budget)
    try:
        route, shaping = _route(task)
        with HostContext(_settings(task, route.connector), route.local_name, wire, http) as ctx:
            sent = block if task.reverse else shaped_block(block, shaping, ctx)
            outcomes = outcomes_of(route.connector, ctx, sent, reversing=task.reverse)
    except ProtocolError, MemoryError:  # a broken wire, or no memory left, ends the host (never an `end` frame)
        raise
    except (Exception, BudgetStop) as err:  # noqa: BLE001  # every error of the package's, and a budget's stop, classed as `ended` says
        return "end", b"", ended(err, "the destination asked to try again") | {"calls": http.take_calls()}
    pieces = _masked_pieces(wire.redactor, sent.changes)
    skipped = skipped_keys(block, sent)  # keys the supervisor sent: echoed as they came, to be matched
    answer = encode_outcomes(pieces, _masked_outcomes(wire.redactor, outcomes), skipped)
    return "outcomes", answer, {"calls": http.take_calls()}


def _run(frame: Frame, wire: Wire) -> tuple[str, bytes, dict[str, object]] | None:
    """Runs the task the frame asks for, and gives the frame that ends it; None for a read the supervisor stopped.

    Raises `ProtocolError` for a frame that is not a task.
    """
    if frame.type == "read":
        task = ReadTask.from_header(frame.header, frame.body)
        wire.body_cap, wire.redactor = task.block_cap, Redactor(task.secrets.values())
        ending = _run_read(task, wire)
        return None if ending is None else ("end", b"", ending)
    if frame.type == "deliver":
        task = DeliverTask.from_header(frame.header)
        wire.body_cap, wire.redactor = task.block_cap, Redactor(task.secrets.values())
        return _run_deliver(task, frame.body, wire)
    if frame.type == "test":
        task = TestTask.from_header(frame.header)
        wire.redactor = Redactor(task.secrets.values())
        return "end", b"", _run_test(task, wire)
    if frame.type == "check":
        check = CheckTask.from_header(frame.header)
        wire.redactor = Redactor(check.secrets())
        return "end", b"", run_check(check, wire)
    raise ProtocolError(f"the host was asked for {frame.type}, not a task")


def serve(incoming: IO[bytes], outgoing: IO[bytes]) -> None:
    """Serves `read`, `deliver`, `test` and `check` tasks one after another until the supervisor closes the wire.

    Raises `ProtocolError` for a frame that is not a task or an answer it expects, and
    `SystemExit` after reporting that it ran out of memory.
    """
    wire = Wire(incoming, outgoing)
    while (frame := read_frame(incoming)) is not None:
        try:
            answer = _run(frame, wire)
            if answer is not None:
                kind, body, fields = answer
                reason = fields.get("reason")
                wire.send(kind, body, **fields | ({} if reason is None else {"reason": cut(str(reason))}))
        except MemoryError:
            wire.send("crash", kind="out_of_memory")
            raise SystemExit(OUT_OF_MEMORY_EXIT) from None
        finally:
            wire.redactor = Redactor()


def main() -> None:
    """Runs the host on its standard input and output, with file descriptor 1 moved to standard error."""
    frames = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    serve(sys.stdin.buffer, frames)
