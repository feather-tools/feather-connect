"""The package host: a process that runs only a package's code, one task at a time, for its supervisor (#42 point 6; R2.17).

It is started as `python -m fcon_sdk.boundary` with no database address and no server secret in
its environment, and speaks frames on its standard input and output; at start it keeps a private
copy of its output for the frames and points file descriptor 1 at standard error, so anything
the package prints cannot corrupt them (host-boundary decision 2).

For a `read` task it imports the package, refuses a contract it does not support, resolves the
source's settings with the secrets handed over, and reads (an event seal's read, of events given
or keys fetched, is `event_reads.py`'s): a slice of a dataset read from a table
through its row's source, the table's field set on each record to the row's name (#94). Each block's records go through the
dataset transforms and the shape check (an invalid record is marked with its reason, not dropped,
#49 round 5), are masked of the task's secrets and sent beside their source keys (round 6); then
the host waits for the supervisor's answer before reading on (decision 3). It ends the task with
an `end` frame saying how (decision 7), or a `crash` frame when it runs out of memory.

A `test` task runs a dataset's source's or a route's destination's `test` with the connection's
values, and ends `ok`, `failed` with the reason masked, or `no_test` for a connector without one
(connection-secrets decision 6).
"""

import os
import sys
import traceback
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import IO, cast

from fcon_sdk.boundary.blocks import encode_block
from fcon_sdk.boundary.context import HostContext, Wire, cut, masked, masked_record
from fcon_sdk.boundary.crossing import RecordFailed, crossing
from fcon_sdk.boundary.delivering import decode_changes, encode_outcomes
from fcon_sdk.boundary.event_reads import EventRecord, events_of, read_events, read_fetched
from fcon_sdk.boundary.frames import BLOCK_CAP, Frame, ProtocolError, read_frame
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.changes import (
    Block,
    BlockKind,
    Change,
    ChangeBlock,
    Fail,
    Outcome,
    Outcomes,
    Record,
    Retry,
)
from fcon_sdk.connectors import Destination, Source, implements
from fcon_sdk.contract import check_contract
from fcon_sdk.core.route_pieces import RouteShaping, shaped_block, skipped_keys
from fcon_sdk.core.sending import outcomes_of
from fcon_sdk.declarations import Dataset, Route
from fcon_sdk.engine.delivering import PROGRAMMING_ERRORS
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.reading import import_declarations
from fcon_sdk.settings import Settings
from fcon_sdk.values import JsonValue, Partition, Position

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


def _block_body(task: ReadTask, dataset: Dataset, block: Block, ctx: HostContext, redactor: Redactor) -> bytes:
    """The block's records as they cross: their row's, transformed, checked, masked of the task's secrets."""
    records = _owned(dataset, task.partition, block.records)
    crossed = [each for record in records if (each := crossing(dataset, record, ctx)) is not None]
    return encode_block([masked_record(redactor, each) for each in crossed])


def _read(task: ReadTask, dataset: Dataset, ctx: HostContext, wire: Wire) -> dict[str, object] | None:
    """Reads the dataset block by block, waiting for the supervisor's answer after each.

    Gives the `end` frame's fields, or None when the supervisor said `stop`. Raises what the
    source or the transforms raise, and `ProtocolError` for an answer that is neither.
    """
    blocks: Iterator[Block] = dataset.source_of(task.partition).read(ctx, task.position, task.partition)
    try:
        for block in blocks:
            body = _block_body(task, dataset, block, ctx, wire.redactor)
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
    return _read(task, dataset, ctx, wire)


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


def _settings(task: ReadTask | DeliverTask | TestTask, settings_class: type[Settings] | None) -> Settings | None:
    """A connector's settings in force for this task: the claim's values and the handed-over secrets."""
    if settings_class is None:
        return None
    return settings_class.resolve(
        project=task.settings.get("project", {}),
        environment=cast(Mapping[str, str], task.settings.get("environment", {})),
        secrets=task.secrets,
    ).values


def _run_read(task: ReadTask, wire: Wire) -> dict[str, object] | None:
    """Runs the read task and gives how it ended, as the `end` frame's fields; None when stopped.

    Raises `ProtocolError` when the supervisor breaks the protocol, and `MemoryError`.
    """
    try:
        dataset = _dataset(task)
        with HostContext(_settings(task, dataset.source_of(task.partition).settings), dataset.name, wire) as ctx:
            ending = _read_of(task, dataset, ctx, wire)
            return None if ending is None else ending | {"calls": ctx.http.take_calls()}
    except ProtocolError, MemoryError:  # a broken wire, or no memory left, ends the host (never an `end` frame)
        raise
    except Exception as err:  # noqa: BLE001  # every error of the package's classed, as `_ended` says
        return _ended(err, "the source asked to try again")


def _ended(err: Exception, asked: str) -> dict[str, object]:
    """How a task its package's error stopped ended, as the `end` frame's fields.

    `Retry` is passing with its wait (`asked` its reason when it gives none); `Fail` (naming the
    record's key for a `RecordFailed`), a package
    that cannot be used and a programming error are lasting; any other error is passing (#49
    round 2 fix 1). A traceback is the reason of the last two.
    """
    if isinstance(err, Retry):
        wait = None if err.after is None else err.after.total_seconds()
        return {"outcome": "passing", "reason": err.reason or asked, "retry_after_s": wait}
    if isinstance(err, RecordFailed):
        return {"outcome": "lasting", "reason": err.reason, "key": err.key}
    if isinstance(err, Fail):
        return {"outcome": "lasting", "reason": err.reason}
    if isinstance(err, FlowCodeError):
        return {"outcome": "lasting", "reason": f"{err.code}: {err}"}
    traceback_text = "".join(traceback.format_exception(err)).strip()
    return {"outcome": "lasting" if isinstance(err, PROGRAMMING_ERRORS) else "passing", "reason": traceback_text}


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
        with HostContext(_settings(task, connector.settings), task.name, wire) as ctx:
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
    transforms skipped (`skipped_keys`). Raises `ProtocolError` for a body
    the hub never sends, and `MemoryError`.
    """
    changes = tuple(decode_changes(body))
    block = ChangeBlock(task.delivery_id, task.block_no, task.partition, task.kind, task.block_key, changes)
    try:
        route, shaping = _route(task)
        with HostContext(_settings(task, route.connector.settings), route.local_name, wire) as ctx:
            sent = block if task.reverse else shaped_block(block, shaping, ctx)
            outcomes = outcomes_of(route.connector, ctx, sent, reversing=task.reverse)
    except ProtocolError, MemoryError:  # a broken wire, or no memory left, ends the host (never an `end` frame)
        raise
    except Exception as err:  # noqa: BLE001  # every error of the package's classed, as `_ended` says
        return "end", b"", _ended(err, "the destination asked to try again")
    pieces = _masked_pieces(wire.redactor, sent.changes)
    skipped = skipped_keys(block, sent)  # keys the supervisor sent: echoed as they came, to be matched
    return "outcomes", encode_outcomes(pieces, _masked_outcomes(wire.redactor, outcomes), skipped), {}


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
    raise ProtocolError(f"the host was asked for {frame.type}, not a task")


def serve(incoming: IO[bytes], outgoing: IO[bytes]) -> None:
    """Serves `read`, `deliver` and `test` tasks one after another until the supervisor closes the wire.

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
