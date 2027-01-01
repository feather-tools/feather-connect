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
#49 round 5), are masked of the task's secrets and sent beside their source keys (round 6), with the keys the
source says are gone (http-connector, design decision 7) and the labels the flow gives the slices
they name (`labels.py`); then the host waits for the supervisor's answer before reading on (decision 3). It ends the task with
an `end` frame saying how (decision 7), or a `crash` frame when it runs out of memory.

A `deliver` task sends a block of a route's changes to its destination, shaped by the route's
transforms first unless it is marked `ready` or a reverse. For the approval gate, a `shape` task
runs the transforms alone and answers with the pieces, and a `current` task asks the destination
what it has now (approval-gate, decisions 1 and 6): both answers cross unmasked (`judging`), as
they are compared and sent later, so the supervisor masks what it keeps of them.

A `test` task runs a dataset's source's or a route's destination's `test` with the connection's
values, and ends `ok`, `failed` with the reason masked, or `no_test` for a connector without one
(connection-secrets decision 6). A `check` task runs a connector package's self-check
(`self_check.py`) with both sides' values, and ends `ok` or `failed` with its lines.

A connector bound from a connector package's stream or operation is refused before its first
call when its task was given no value of its side: "read not configured" or "write not
configured" (`fcon_sdk.kit.sides`; connector-packages, design decision 4).

A `read` or `deliver` frame naming a `budget` gives the task a web client that asks the supervisor
for calls (`context.web_client`). A wait ends the read, or the delivery's block, `waiting` for the budget until its
time, and a never ends it lasting (`endings.ended`). Every ending of a read and every answer
to a block carries `calls`, those counted since the last report, so the supervisor gives back
exactly what a block did not spend (call-budgets, design decisions 6 and 7).
"""

import json
import os
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from time import monotonic
from typing import IO, cast

from fcon_sdk.boundary.blocks import CrossingRecord, closing, encode_block
from fcon_sdk.boundary.context import HostContext, Wire, cut, masked, masked_record, web_client
from fcon_sdk.boundary.crossing import crossing
from fcon_sdk.boundary.delivering import decode_changes, encode_outcomes
from fcon_sdk.boundary.endings import ended
from fcon_sdk.boundary.event_reads import EventRecord, events_of, read_events, read_fetched
from fcon_sdk.boundary.frames import BLOCK_CAP, DELETED_KEYS_CAP, Frame, ProtocolError, read_frame
from fcon_sdk.boundary.judging import ShapedBlock, encode_current, encode_shaped
from fcon_sdk.boundary.labels import SliceLabeller
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.boundary.self_check import CheckTask, run_check
from fcon_sdk.boundary.signing_in import hidden_values, sign_in_of_task
from fcon_sdk.boundary.web import BudgetStop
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
from fcon_sdk.core.current_values import current_values
from fcon_sdk.core.keys import record_key
from fcon_sdk.core.partitions import slice_of, values_key
from fcon_sdk.core.preconditions import declared, saying_yes
from fcon_sdk.core.route_pieces import RoutePieces, RouteShaping, shaped
from fcon_sdk.core.sending import outcomes_of
from fcon_sdk.declarations import Dataset, Route
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit.sides import check_side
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
    settings: Mapping[str, Mapping[str, object]]  # by layer: "environment", the operator's values
    secrets: Mapping[str, str]
    block_cap: int
    events: tuple[EventRecord, ...] | None = None  # an event seal's full events, in the source's order
    fetch: tuple[str, ...] | None = None  # an event seal's keys to fetch
    fetch_batch_size: int = 1
    list_all: bool = False  # a pushed dataset's scheduled comparison: every record listed, the slice's kept
    sign_in: JsonValue = None  # a connection that signs in: how, and its base origin (`signing_in`)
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
    """A task about a block, `deliver`, `shape` or `current`: whose package, which route, its settings and secrets, the block.

    The block's changes come in the frame's body; the header describes the block: its delivery,
    number, slice, kind and key, and whether it goes as it is: pieces `ready` to be written, or the
    pieces of a delivery being reversed. A `shape` task names the `preconditions` of the route to ask
    of each piece: those that count now, so not one an operator switched off.
    """

    package: str
    contract: int
    modules: tuple[str, ...]
    route: str  # its name in the package
    settings: Mapping[str, Mapping[str, object]]  # by layer: "environment", the operator's values
    secrets: Mapping[str, str]
    block_cap: int
    delivery_id: str
    block_no: int
    partition: Partition
    kind: BlockKind
    block_key: str
    reverse: bool
    ready: bool = False
    preconditions: tuple[str, ...] = ()
    sign_in: JsonValue = None  # a connection that signs in: how, and its base origin (`signing_in`)
    budget: str | None = None  # the budget its route writes through, when it names one
    send_by: float | None = None  # a `deliver` task's end of time to send, on the machine's steady clock (#255)

    @classmethod
    def from_header(cls, header: Mapping[str, JsonValue]) -> DeliverTask:
        """The task the header of a frame about a block describes."""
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
            ready=header.get("ready") is True,
            preconditions=tuple(cast(list[str], header.get("preconditions") or [])),
            sign_in=header.get("sign_in"),
            budget=cast(str | None, header.get("budget")),
            send_by=cast(float | None, header.get("send_by")),
        )

    def block(self, body: bytes) -> ChangeBlock:
        """The task's block, its changes read from the frame's `body`; raises `ProtocolError` for one the hub never sends."""
        changes = tuple(decode_changes(body))
        return ChangeBlock(self.delivery_id, self.block_no, self.partition, self.kind, self.block_key, changes)


@dataclass(frozen=True)
class TestTask:
    """A `test` task as the command sends it: whose package, which dataset's or route's connector, its values."""

    package: str
    contract: int
    modules: tuple[str, ...]
    kind: str  # "dataset" for its source, "route" for its destination
    name: str  # the entry's name in the package
    settings: Mapping[str, Mapping[str, object]]  # by layer: "environment", the operator's values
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
        or values_key(slice_of(dataset.scheme, record_key(record, dataset.key_field), record)) == wanted
    ]


def _last_of_each_key(dataset: Dataset, records: Sequence[Record]) -> Sequence[Record]:
    """Each key's last copy in the block, before the transforms: a later answer the transforms skip still wins.

    The rule of `last_copies`, which the engine reads by; records without their key all stay, each
    set aside on its own.
    """
    field = dataset.key_field
    last = {record_key(record, field): at for at, record in enumerate(records) if record.get(field) is not None}
    return [
        record
        for at, record in enumerate(records)
        if record.get(field) is None or last[record_key(record, field)] == at
    ]


def _block_body(
    task: ReadTask, dataset: Dataset, block: Block, ctx: HostContext, redactor: Redactor
) -> tuple[bytes, list[str], list[CrossingRecord]]:
    """The block's records as they cross: the slice's when listed, their row's, transformed, checked, masked.

    And the keys of those a transform skipped, masked: read all the same, so a complete read keeps them;
    and the records that crossed, masked, whose slices the read labels (`labels.SliceLabeller`).
    """
    listed = _of_slice(dataset, task.partition, block.records) if task.list_all else block.records
    records = _last_of_each_key(dataset, _owned(dataset, task.partition, listed))
    crossed: list[CrossingRecord] = []
    skipped: list[str] = []
    for record in records:
        each = crossing(dataset, record, ctx)
        if each is None:
            skipped.append(redactor.text(str(record[dataset.key_field])))
        else:
            crossed.append(each)
    masked_records = [masked_record(redactor, each) for each in crossed]
    return encode_block(masked_records), skipped, masked_records


def _deleted_keys(dataset: Dataset, block: Block) -> list[str]:
    """The keys the source says are gone in this block; the wire masks them.

    Raises `Fail` for a block that also gives one of them, since nothing says which came last, and
    for more than a frame can name.
    """
    deleted = [each.key for each in block.deletes]
    if both := set(deleted) & {str(record.get(dataset.key_field)) for record in block.records}:
        raise Fail(
            f"a block both gives and deletes {len(both)} of its records: "
            "give each record's last state only, or a block for each"
        )
    if len(json.dumps(deleted)) > DELETED_KEYS_CAP:
        raise Fail(
            f"a block deletes {len(deleted)} records, more than the {DELETED_KEYS_CAP} bytes of keys one may name: "
            "yield smaller blocks"
        )
    return deleted


def _in_headers(keys: list[str]) -> list[list[str]]:
    """The keys, in order, in runs whose list takes at most half of `DELETED_KEYS_CAP`, as `json.dumps` spells it; one run at least.

    A block's skipped keys are its dataset's, whatever key its source measured its blocks by
    (check of round 5, level 2.2): the last run rides with the block, beside its deletes.
    """
    runs: list[list[str]] = [[]]
    size = 2
    for key in keys:
        more = len(json.dumps(key)) + 2
        if runs[-1] and size + more > DELETED_KEYS_CAP // 2:
            runs.append([])
            size = 2
        runs[-1].append(key)
        size += more
    return runs


_GO_ON: dict[str, object] = {"outcome": "go on"}  # a block's answer that lets the read go on


def _answered(wire: Wire, ctx: HostContext) -> dict[str, object] | None:
    """The supervisor's answer to a block: None for `stop`, the end of a cancelled read, else `_GO_ON`.

    Raises `ProtocolError` for an answer that is neither.
    """
    answer = wire.receive()
    if answer.type == "stop":
        return None
    if answer.type != "ack":
        raise ProtocolError(f"a block was answered with {answer.type}")
    ctx.next_block()
    if answer.header.get("cancel") is True:
        ctx.cancelled = True
        return {"outcome": "cancelled", "complete": False}
    return _GO_ON


def _read(task: ReadTask, dataset: Dataset, ctx: HostContext, wire: Wire) -> dict[str, object] | None:
    """Reads the dataset block by block, waiting for the supervisor's answer after each.

    Gives the `end` frame's fields, or None when the supervisor said `stop`. Raises what the
    source or the transforms raise, and `ProtocolError` for an answer that is neither.
    """
    source = dataset.source_of(task.partition)
    blocks: Iterator[Block] = source.list_all(ctx) if task.list_all else source.read(ctx, task.position, task.partition)
    labeller = SliceLabeller(dataset)
    try:
        for block in blocks:
            body, skipped, crossed = _block_body(task, dataset, block, ctx, wire.redactor)
            if len(body) > task.block_cap:
                raise Fail(f"a block of {len(body)} bytes is over the cap of {task.block_cap}: yield smaller blocks")
            deleted_keys = _deleted_keys(dataset, block)
            *earlier, skipped = _in_headers(skipped)
            *ahead, labels = labeller.runs(crossed)
            # more skipped keys or labels than the block's header takes: theirs cross first, in empty blocks
            for extra in [{"skipped": keys} for keys in earlier] + [{"labels": run} for run in ahead]:
                wire.send_block(b"", cursor=None, deletes=0, last=False, read=0, **extra)
                if (end := _answered(wire, ctx)) is not _GO_ON:
                    return end
            wire.send_block(
                body,
                cursor=block.cursor,
                deletes=len(deleted_keys),  # beside the keys, so a supervisor that takes none refuses the block
                last=block.last,
                read=len(block.records),
                # a listing read is one bucket's: its source's word would close the whole dataset (webhooks review 2)
                **closing(None if task.list_all else block.closed_through),
                **({"deleted_keys": deleted_keys} if deleted_keys else {}),
                **({"skipped": skipped} if skipped else {}),
                **({"labels": labels} if labels else {}),
            )
            if (end := _answered(wire, ctx)) is not _GO_ON:
                return end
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
        return read_fetched(dataset, task.fetch, task.fetch_batch_size, ctx, wire, task.partition)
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
        environment=task.settings.get("environment", {}),
        secrets=task.secrets,
        worker_only=frozenset() if sign_in is None else sign_in.worker_only(),
    ).values


def _run_read(task: ReadTask, wire: Wire) -> dict[str, object] | None:
    """Runs the read task and gives how it ended, as the `end` frame's fields with its calls; None when stopped.

    Raises `ProtocolError` when the supervisor breaks the protocol, and `MemoryError`.
    """
    http = web_client(wire, sign_in_of_task(task.sign_in, task.secrets), task.budget)
    try:
        dataset = _dataset(task)
        settings = _settings(task, dataset.source_of(task.partition))
        with HostContext(settings, dataset.name, wire, http) as ctx:
            ending = _read_of(task, dataset, ctx, wire)
    except ProtocolError, MemoryError:  # a broken wire, or no memory left, ends the host (never an `end` frame)
        raise
    except (Exception, BudgetStop) as err:  # noqa: BLE001  # every error of the package's, and a budget's stop, classed as `ended` says
        ending = ended(err, "the source asked to try again")
    finally:
        http.close()  # a connector that kept it spends nothing the supervisor gives back
    return None if ending is None else ending | {"calls": wire.meter.take()}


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
    return route, RouteShaping.of(route, route.connector, flow.dataset.key_field)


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


type _Answer = tuple[str, bytes, dict[str, object]]  # the frame that ends a task: its type, body and fields


def _on_the_route(
    task: DeliverTask, wire: Wire, work: Callable[[Route, RouteShaping, HostContext], tuple[str, bytes]]
) -> _Answer:
    """Runs `work` on the task's route with its destination's context, and gives the frame it answers with, or an `end`.

    Either frame carries the block's `calls`, for a budget as for none (call-budgets, decision 6).
    Raises `ProtocolError` and `MemoryError`, which end the host; any other error is the
    package's, or a budget's stop, classed as `ended` says.
    """
    http = web_client(wire, sign_in_of_task(task.sign_in, task.secrets), task.budget)
    fields: dict[str, object] = {}
    try:
        route, shaping = _route(task)
        with HostContext(_settings(task, route.connector), route.local_name, wire, http) as ctx:
            kind, body = work(route, shaping, ctx)
    except ProtocolError, MemoryError:  # a broken wire, or no memory left, ends the host (never an `end` frame)
        raise
    except (Exception, BudgetStop) as err:  # noqa: BLE001  # every error of the package's, and a budget's stop, classed as `ended` says
        kind, body, fields = "end", b"", ended(err, "the destination asked to try again")
    finally:
        http.close()  # before the count: a connector that kept it, or another thread of its, spends nothing more
    return kind, body, fields | {"calls": wire.meter.take()}


def _crossing(encoded: Callable[[], bytes], block_cap: int) -> bytes:
    """An answer's body, given how to encode it.

    Raises `Fail`, saying why, for a value of the package's the encoding has no form for, and for a
    body over the block cap.
    """
    try:
        body = encoded()
    except (TypeError, ValueError) as err:
        raise Fail(f"the hub cannot take a value: {err}") from err
    if len(body) > block_cap:
        raise Fail(f"a block's answer of {len(body)} bytes is over the cap of {block_cap}: send smaller records")
    return body


def _run_shape(task: DeliverTask, body: bytes, wire: Wire) -> _Answer:
    """Shapes the block's source changes by the route's transforms, writing nothing, and gives the `shaped` frame, or `end`.

    Each piece goes with the names of the route's preconditions, of those asked for, that say a
    person must approve it. The pieces are not masked: they are sent later as they are. Raises as
    `_run_deliver`.
    """
    block = task.block(body)

    def shape(route: Route, shaping: RouteShaping, ctx: HostContext) -> tuple[str, bytes]:
        """The block's pieces, what holds each, and the source keys sent nothing."""
        preconditions = declared(route, task.preconditions)
        made = shaped(block, shaping, ctx)
        held = {piece.change_id: saying_yes(preconditions, piece, ctx) for piece in made.sent}
        answer = ShapedBlock(made.sent, made.skipped, made.undeleted, held)
        return "shaped", _crossing(lambda: encode_shaped(answer), task.block_cap)

    return _on_the_route(task, wire, shape)


def _run_current(task: DeliverTask, body: bytes, wire: Wire) -> _Answer:
    """Asks the route's destination what it has now for the block's changes, and gives the `current` frame, or `end`.

    `no_current` when the destination has no such method. The records are not masked: they are
    compared with pieces that aren't. Raises as `_run_deliver`.
    """
    block = task.block(body)

    def read(route: Route, _: RouteShaping, ctx: HostContext) -> tuple[str, bytes]:
        """The destination's records by change."""
        if not implements(route.connector, "current"):
            return "no_current", b""
        records = current_values(route.connector, ctx, block.changes)
        return "current", _crossing(lambda: encode_current(records), task.block_cap)

    return _on_the_route(task, wire, read)


def _run_deliver(task: DeliverTask, body: bytes, wire: Wire) -> _Answer:
    """Sends the block to the route's destination and gives the frame that answers: `outcomes`, or `end`.

    The block's source changes go through the route's transforms first (`shaped`). Pieces marked
    ready (approval-gate, decision 1), and those the ledger recorded, for a reverse, are sent as
    they come, never transformed again nor a delete left out. The outcomes answer each piece sent,
    beside the piece itself, masked, then name the source keys sent nothing. Raises `ProtocolError`
    for a body the hub never sends, and `MemoryError`. Nothing is sent once the task's time to send,
    `send_by` on the steady clock it shares with its worker on the one machine, has passed: checked
    as the block comes, before the route's transforms (#255, #202 group 1 B), so a pause of either
    process since the worker set it counts, and transforms that take long never use up a healthy
    task's time. A block that started in time is shaped and written whole.
    """
    block = task.block(body)
    send_by = task.send_by

    def send(route: Route, shaping: RouteShaping, ctx: HostContext) -> tuple[str, bytes]:
        """The block's outcomes, once shaped and sent."""
        in_time(send_by)
        made = RoutePieces(block.changes) if task.reverse or task.ready else shaped(block, shaping, ctx)
        outcomes = outcomes_of(route.connector, ctx, replace(block, changes=made.sent), reversing=task.reverse)
        pieces = _masked_pieces(wire.redactor, made.sent)
        masked_outcomes = _masked_outcomes(wire.redactor, outcomes)
        # The keys sent nothing are the supervisor's own: echoed as they came, to be matched.
        return "outcomes", encode_outcomes(pieces, masked_outcomes, made.skipped, made.undeleted)

    return _on_the_route(task, wire, send)


TOO_LATE = "the task's time to send ran out: the worker gave it up, and another sends it"


def in_time(send_by: float | None) -> None:
    """Raises `Retry`, saying so, once `send_by`, a time on the steady clock, has passed (#255, #202 group 1 B)."""
    if send_by is not None and monotonic() >= send_by:
        raise Retry(reason=TOO_LATE)


_ON_A_BLOCK = {"deliver": _run_deliver, "shape": _run_shape, "current": _run_current}


def _run(frame: Frame, wire: Wire) -> _Answer | None:
    """Runs the task the frame asks for, and gives the frame that ends it; None for a read the supervisor stopped.

    Raises `ProtocolError` for a frame that is not a task.
    """
    if frame.type == "read":
        task = ReadTask.from_header(frame.header, frame.body)
        wire.body_cap, wire.redactor = task.block_cap, Redactor(hidden_values(task.sign_in, task.secrets))
        ending = _run_read(task, wire)
        return None if ending is None else ("end", b"", ending)
    if frame.type in _ON_A_BLOCK:
        task = DeliverTask.from_header(frame.header)
        wire.body_cap, wire.redactor = task.block_cap, Redactor(hidden_values(task.sign_in, task.secrets))
        return _ON_A_BLOCK[frame.type](task, frame.body, wire)
    if frame.type == "test":
        task = TestTask.from_header(frame.header)
        wire.redactor = Redactor(task.secrets.values())
        return "end", b"", _run_test(task, wire)
    if frame.type == "check":
        check = CheckTask.from_header(frame.header)
        wire.redactor = Redactor(check.hidden_values())
        return "end", b"", run_check(check, wire)
    raise ProtocolError(f"the host was asked for {frame.type}, not a task")


def serve(incoming: IO[bytes], outgoing: IO[bytes]) -> None:
    """Serves `read`, `deliver`, `shape`, `current`, `test` and `check` tasks one after another until the supervisor closes the wire.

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
