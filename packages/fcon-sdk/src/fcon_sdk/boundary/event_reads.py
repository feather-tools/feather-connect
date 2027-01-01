"""The package host's reads for an event seal (events-and-readiness, design decision 4): events given, or keys fetched.

An event seal's `read` frame carries, instead of a position, either the claimed full events,
their keys in `events` and their records in the frame's body as a crossing block, so numbers stay
exact decimals (an event with no record deletes its key), or the
distinct keys trigger events named (`fetch`), which the dataset's source fetches in batches of
`fetch_batch_size`, once per key. A batch that raises is logged, never with its keys, and its
keys are left unanswered; its block names them under `failed`, with how the error ended it as a
task's `end` frame would (`endings.ended`): for good (`fc.Fail`, a programming error), its keys
set aside at once, or for now, its keys tried again on the schedule, or after the source's wait
when longer (the owner, 18-Dec-2026). A key the source neither returned nor said was deleted is
left unanswered too, and a record of a key not asked for is left out. A key the fetch answers
more than once takes its last answer (`last_answers`); a block that both gives and deletes one
key fails its batch for good, since nothing says which came last. Either way the records go
through the dataset's transforms and shape check (`crossing`), and each block's header names
the keys it answers (`answered`) and those deleted (`deleted_keys`), and the latest time its
fetch said it closed through (`closed_through`), when one did. The host waits for the
supervisor's answer after each block, as on any read. Called by `host.py`.
"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import batched

from fcon_sdk.boundary.blocks import CrossingRecord, closing, decode_block, encode_block, latest
from fcon_sdk.boundary.context import HostContext, Wire, masked_record
from fcon_sdk.boundary.crossing import crossing
from fcon_sdk.boundary.endings import ended
from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.boundary.labels import SliceLabeller
from fcon_sdk.boundary.signing_in import SignInFail, TokenRejected
from fcon_sdk.changes import Fail, Record, Retry
from fcon_sdk.core.order import last_answers
from fcon_sdk.declarations import Dataset
from fcon_sdk.values import JsonValue, Partition

EVENTS_PER_BLOCK = 100  # events crossing in one block: a block's body stays under its cap for records of a few KiB


@dataclass(frozen=True)
class EventRecord:
    """One event as the supervisor hands it over: its record's key, and the record, or None when it was deleted."""

    key: str
    record: Record | None


def events_of(spelled: JsonValue, body: bytes) -> tuple[EventRecord, ...] | None:
    """The events a `read` frame gives: its `events` field lists each key and whether it was deleted, in order.

    The records travel in the frame's body as a crossing block, beside their keys, so their
    numbers stay exact decimals (owner, 18-Dec-2026); a field a record lacks, null in the block,
    is left out again, but for those the event names in `nulls`, which the source sent as null.
    None when the frame has no events. Raises `ProtocolError` for events
    spelled wrong, or a record the body does not hold.
    """
    if spelled is None:
        return None
    if not isinstance(spelled, list):
        raise ProtocolError("a read's events are a list")
    records = {each.source_key: each.record for each in decode_block(body)}
    return tuple(_event(each, records) for each in spelled)


def _event(spelled: JsonValue, records: Mapping[str, Mapping[str, object]]) -> EventRecord:
    """One event as the frame spells it, `{"key": ..., "deleted": true or false, "nulls": [...]}`, with its record."""
    if not isinstance(spelled, dict) or not isinstance(spelled.get("key"), str):
        raise ProtocolError("an event names its key as a text")
    key = str(spelled["key"])
    if spelled.get("deleted") is True:
        return EventRecord(key, None)
    if key not in records:
        raise ProtocolError("the record of an event is not in the frame's body")
    nulls = spelled.get("nulls", [])
    if not isinstance(nulls, list):
        raise ProtocolError("an event's nulls are a list")
    return EventRecord(key, {name: value for name, value in records[key].items() if value is not None or name in nulls})


def spelled_event(event: EventRecord) -> dict[str, object]:
    """How a `read` frame's header spells an event: its key, whether it was deleted, and its fields sent as null."""
    spelled: dict[str, object] = {"key": event.key, "deleted": event.record is None}
    nulls = [name for name, value in (event.record or {}).items() if value is None]
    if nulls:
        spelled["nulls"] = nulls
    return spelled


def events_body(events: Sequence[EventRecord]) -> tuple[list[dict[str, object]], bytes]:
    """The `events` field and the body of a `read` frame handing these events over: the supervisor's half of `events_of`."""
    spelled = [spelled_event(each) for each in events]
    body = encode_block([CrossingRecord(each.key, each.record) for each in events if each.record is not None])
    return spelled, body


@dataclass
class _Answer:
    """What one block answers: the records crossing, the keys deleted, the keys answered, its batch's failure if any."""

    records: list[Record] = field(default_factory=list[Record])
    deleted_keys: list[str] = field(default_factory=list[str])
    answered: list[str] = field(default_factory=list[str])
    failed: dict[str, object] | None = None  # the failing batch's keys, and how its error ended it
    closed_through: datetime | None = None  # the latest time the batch's fetch said it closed through


def _given(events: Sequence[EventRecord]) -> Iterator[_Answer]:
    """The events in blocks of `EVENTS_PER_BLOCK`, each answering every key it holds."""
    for chunk in batched(events, EVENTS_PER_BLOCK, strict=False):
        answer = _Answer(answered=[each.key for each in chunk])
        for each in chunk:
            if each.record is None:
                answer.deleted_keys.append(each.key)
            else:
                answer.records.append(each.record)
        yield answer


def _fetched(
    dataset: Dataset, keys: Sequence[str], batch_size: int, ctx: HostContext, partition: Partition | None
) -> Iterator[_Answer]:
    """A block per batch of keys, as the source fetched them; a batch that raises answers none, naming them as failed.

    A slice of a dataset read from a table fetches through its row's source, each record set to its row.
    """
    source = dataset.source_of(partition)
    for batch in batched(keys, batch_size, strict=False):
        answer = _Answer()
        try:
            fetched = list(source.fetch(ctx, list(batch)))  # a batch's few keys' answers
            answers = last_answers(fetched, dataset.key_field)
        except MemoryError, ProtocolError, TokenRejected, SignInFail:  # a sign-in turned down ends the whole task (B4)
            raise
        except Exception as err:  # noqa: BLE001  # a failing batch is the source's: classed, as `ended` says
            yield _failed(list(batch), err, ctx)
            continue
        for block in fetched:
            answer.closed_through = latest(answer.closed_through, block.closed_through)
        records = [record for record in answers.values() if record is not None]
        answer.records = _asked_for(dataset, batch, _owned(dataset, partition, records), ctx)
        # A delete of a key another batch asked about is not this batch's answer.
        answer.deleted_keys = [key for key, record in answers.items() if record is None and key in batch]
        answer.answered = _answered(dataset, batch, answer)
        yield answer


def _owned(dataset: Dataset, partition: Partition | None, records: Sequence[Record]) -> list[Record]:
    """The records, each set to the slice's row when the dataset is read from a table: what a row reads is its own."""
    table = dataset.table
    if table is None or partition is None:
        return list(records)
    return [{**record, table.field: partition.values[table.field]} for record in records]


def _failed(batch: list[str], err: Exception, ctx: HostContext) -> _Answer:
    """The block of a batch whose fetch raised `err`: none of its keys answered, all named as failed, and a log line.

    Its reason is the source's own for `Retry` and `Fail`, else the error's type and message in one line.
    """
    failed = ended(err, "the source asked to try again") | {"keys": batch}
    if not isinstance(err, Retry | Fail):  # kept on its keys' set-aside record: the error's line, not a traceback
        failed["reason"] = f"{type(err).__name__}: {err}"
    if failed["outcome"] == "lasting":
        ctx.log.warning("a fetch of %d keys failed for good; they are set aside: %s", len(batch), type(err).__name__)
    else:
        ctx.log.warning("a fetch of %d keys failed; they are fetched again later: %s", len(batch), type(err).__name__)
    return _Answer(failed=failed)


def _asked_for(dataset: Dataset, batch: Sequence[str], records: list[Record], ctx: HostContext) -> list[Record]:
    """The fetched records of the batch's keys; one of another key is left out and counted in a log line.

    The supervisor refuses a block holding a record of a key it did not ask about.
    """
    asked = set(batch)
    kept = [record for record in records if str(record.get(dataset.key_field)) in asked]
    if len(kept) < len(records):
        ctx.log.warning(
            "a fetch returned %d records of keys not asked for; they are left out", len(records) - len(kept)
        )
    return kept


def _answered(dataset: Dataset, batch: Sequence[str], answer: _Answer) -> list[str]:
    """The batch's keys the fetch answered, in the batch's order: those returned as a record or as a delete.

    A key the source left out, without raising, is not answered: it is fetched again later.
    """
    returned = {
        str(record[dataset.key_field]) for record in answer.records if record.get(dataset.key_field) is not None
    }
    returned |= set(answer.deleted_keys)
    return [key for key in batch if key in returned]


def _body(
    dataset: Dataset, records: Sequence[Mapping[str, object]], ctx: HostContext, wire: Wire, labeller: SliceLabeller
) -> tuple[bytes, list[dict[str, object]]]:
    """The block's records as they cross, masked of the task's secrets; the labels of slices the read has not labelled.

    A record a transform skipped does not cross; its key is answered all the same, so the hub
    notes its tickets (newest-version-wins, design decision 3).
    """
    crossed = [each for record in records if (each := crossing(dataset, record, ctx)) is not None]
    masked_records = [masked_record(wire.redactor, each) for each in crossed]
    return encode_block(masked_records), labeller.of(masked_records)


def _sent(
    dataset: Dataset, answers: Iterator[_Answer], blocks: int, ctx: HostContext, wire: Wire
) -> dict[str, object] | None:
    """Sends each of the `blocks` blocks, waiting for the supervisor's answer; the `end` frame's fields, or None when stopped.

    Raises `ProtocolError` for an answer that is neither, and `Fail` for a block over the cap.
    """
    labeller = SliceLabeller(dataset)
    for number, answer in enumerate(answers, start=1):
        body, labels = _body(dataset, answer.records, ctx, wire, labeller)
        if len(body) > wire.body_cap:
            raise Fail(f"a block of {len(body)} bytes is over the cap of {wire.body_cap}: records are too large")
        wire.send_block(
            body,
            cursor=None,
            deletes=0,
            deleted_keys=answer.deleted_keys,
            answered=answer.answered,
            failed=answer.failed,
            last=number == blocks,
            read=len(answer.records),
            **closing(answer.closed_through),
            **({"labels": labels} if labels else {}),
        )
        reply = wire.receive()
        if reply.type == "stop":
            return None
        if reply.type != "ack":
            raise ProtocolError(f"a block was answered with {reply.type}")
        ctx.next_block()
    return {"outcome": "done", "complete": True}


def _blocks(count: int, per_block: int) -> int:
    """How many blocks `count` events or keys take at `per_block` a block."""
    return -(-count // per_block)


def read_events(
    dataset: Dataset, events: Sequence[EventRecord], ctx: HostContext, wire: Wire
) -> dict[str, object] | None:
    """Sends the events' records, transformed, and their deletes; the `end` frame's fields, or None when stopped."""
    return _sent(dataset, _given(events), _blocks(len(events), EVENTS_PER_BLOCK), ctx, wire)


def read_fetched(  # noqa: PLR0913  # the dataset and its keys, how many a batch, the context, the wire, the slice
    dataset: Dataset, keys: Sequence[str], batch_size: int, ctx: HostContext, wire: Wire, partition: Partition | None
) -> dict[str, object] | None:
    """Fetches the keys in batches and sends what came, transformed; the `end` frame's fields, or None when stopped.

    `partition` is the slice whose source fetches: a complete read's own, checking what it lacked.
    """
    blocks = _blocks(len(keys), batch_size)
    return _sent(dataset, _fetched(dataset, keys, batch_size, ctx, partition), blocks, ctx, wire)
