"""The connector kit: checks a connector's own tests call to prove it is safe after a crash (#49 rounds 1, 2 and 6).

- `check_resend_after_crash`: the destination writes part of a block, the process "dies" before
  its outcomes are kept, and the hub sends the whole block again, its changes marked maybe sent;
  no record may be at the destination twice, and none missing.
- `check_resend_after_retry`: the same, where the destination wrote part and asked to try again.
- `check_source_resumes`: the source is read once, then resumed from every read cursor it gave;
  no record after that cursor may be lost.
- `check_current`: a destination that can be read says what it has now without changing it: None
  before a record is written and once it is deleted, and in between what was written.
- `check_fetch`: a source that fetches by key gives each record as its read gives it, and says
  `Deleted` for a key it has no record of, and only for that one.

The resend follows the hub's own rules (`fcon_sdk.core`): the same block and idempotency keys,
`find()` first for a "search_first" destination, by `change_id`. Records that share a key are
sent as that key's pieces, as a route transform's split sends them (`1001#0`, `1001#1`), so a
`find()` that searches by the shared key rather than the `change_id` is caught (#49 round 6). A
failed check raises `KitFailure` saying which key and why. `read_back` gives the key of every copy
of a record at the destination (its value or its text), one entry per copy, so a check can count
them: a key must be there once per piece.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace

from fcon_sdk.changes import Change, ChangeBlock, Outcomes, Record
from fcon_sdk.connectors import Context, Destination, Source, implements
from fcon_sdk.core.current_values import current_values
from fcon_sdk.core.fingerprints import canonical_json
from fcon_sdk.core.gate import is_same
from fcon_sdk.core.keys import block_key, change_id, idem_key, record_key
from fcon_sdk.core.sending import find_before_write, outcomes_or_retry
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.engine.context import context_for
from fcon_sdk.values import Partition

KIT_DELIVERY = "connector-kit"  # the delivery id of the kit's block


class KitFailure(AssertionError):
    """A connector failed one of the kit's checks; the message names the key and what happened."""


def _context(connector: Source | Destination, ctx: Context | None) -> Context:
    """The context a check gives the connector: the caller's, else one with its settings' code defaults."""
    return ctx if ctx is not None else context_for(connector, "connector-kit", ControlledClock(), {}, {})


def _changes_block(number: int, changes: Sequence[Change]) -> ChangeBlock:
    """The kit's block of that number, holding the changes with the block's own idempotency keys."""
    key = block_key(KIT_DELIVERY, number)
    keyed = tuple(replace(change, idem_key=idem_key(key, change.change_id)) for change in changes)
    return ChangeBlock(KIT_DELIVERY, number, Partition({}), "changes", key, keyed)


def _block(records: Sequence[Record], key: str) -> ChangeBlock:
    """The kit's block of upserts of the records, with the keys the hub gives them; records sharing a key are its pieces."""
    changes: list[Change] = []
    pieces_so_far: Counter[str] = Counter()
    for record in records:
        source_key = record_key(record, key)
        piece = change_id(source_key, pieces_so_far[source_key])
        pieces_so_far[source_key] += 1
        changes.append(Change(piece, "upsert", source_key, record, idem_key=""))  # the block gives it its own
    return _changes_block(0, changes)


def _resend(
    destination: Destination, context: Context, whole: ChangeBlock, read_back: Callable[[], Iterable[object]], what: str
) -> None:
    """Writes the first half of the block and drops its outcomes, sends the block again maybe sent, and counts the copies."""
    destination.write(context, replace(whole, changes=whole.changes[: max(1, len(whole.changes) // 2)]))
    again = replace(whole, changes=tuple(replace(change, maybe_sent=True) for change in whole.changes))
    found, rest = find_before_write(destination, context, again)
    written = destination.write(context, rest) if rest.changes else Outcomes()
    outcomes_or_retry(again, Outcomes({**written, **found}))
    copies = Counter(str(each) for each in read_back())
    pieces = Counter(change.key for change in again.changes)
    for source_key, expected in pieces.items():
        if copies[source_key] != expected:
            count = copies[source_key]
            raise KitFailure(f"{source_key} is at {destination.name} {count} times after {what}, sent again")


def check_resend_after_crash(
    destination: Destination,
    records: Sequence[Record],
    read_back: Callable[[], Iterable[object]],
    *,
    key: str,
    ctx: Context | None = None,
) -> None:
    """Crashes the destination halfway through writing `records` and sends them again; each must be there once (records sharing a key are its pieces).

    Raises `KitFailure` naming the first key at the destination more or fewer times than it has pieces.
    """
    _resend(destination, _context(destination, ctx), _block(records, key), read_back, "a crash halfway through a write")


def check_resend_after_retry(
    destination: Destination,
    records: Sequence[Record],
    read_back: Callable[[], Iterable[object]],
    *,
    key: str,
    ctx: Context | None = None,
) -> None:
    """Has the destination write the first half of `records` and ask to try again, then sends them all again.

    Raises `KitFailure` naming the first key at the destination more or fewer times than it has pieces.
    """
    what = "asking to try again halfway through a write"
    _resend(destination, _context(destination, ctx), _block(records, key), read_back, what)


def check_current(
    destination: Destination,
    records: Sequence[Record],
    read_back: Callable[[], Iterable[object]],
    *,
    key: str,
    ctx: Context | None = None,
) -> None:
    """Asks what the destination has now of `records`, none of them there yet: before they are written, after, and once deleted.

    Here `read_back` gives everything the destination holds, whole rows and not only keys, so a
    read that changes one is caught. A destination that skips deletes is sent none, and one without
    `current` passes, asked nothing. Raises `KitFailure` naming the change, by its `change_id`, and
    the field where one was not given back; never a value.
    """
    if not implements(destination, "current"):
        return
    context = _context(destination, ctx)
    block = _block(records, key)
    _refuse_unless_absent(destination, _asked(destination, context, block, read_back), block)
    outcomes = outcomes_or_retry(block, destination.write(context, block))
    dest_ids = {each: outcome.dest_id for each, outcome in outcomes.items()}
    sent = replace(block, changes=tuple(replace(change, dest_ids=dest_ids) for change in block.changes))
    _refuse_unless_given_back(destination, _asked(destination, context, sent, read_back), sent)
    if destination.deletes == "skip":
        return
    deletes = _changes_block(1, [replace(change, op="delete", record=None) for change in sent.changes])
    outcomes_or_retry(deletes, destination.write(context, deletes))
    _refuse_unless_absent(destination, _asked(destination, context, deletes, read_back), deletes)


def _asked(
    destination: Destination, context: Context, block: ChangeBlock, read_back: Callable[[], Iterable[object]]
) -> dict[str, Record | None]:
    """What `current()` says of the block's changes; raises `KitFailure` when asking changed what the destination has."""
    before = Counter(map(repr, read_back()))
    answered = current_values(destination, context, block.changes)
    if Counter(map(repr, read_back())) != before:
        raise KitFailure(f"current() changed what {destination.name} has: it may only read")
    return answered


def _refuse_unless_absent(destination: Destination, answered: Mapping[str, Record | None], block: ChangeBlock) -> None:
    """Raises `KitFailure` for a change of the block, none of whose records is there, not answered None."""
    for change in block.changes:
        if change.change_id not in answered or answered[change.change_id] is not None:
            raise KitFailure(f"{change.change_id} is not at {destination.name}, and current() did not say None for it")


def _refuse_unless_given_back(
    destination: Destination, answered: Mapping[str, Record | None], block: ChangeBlock
) -> None:
    """Raises `KitFailure` for a record of the block not given back with every field as it was written.

    Values compare as the approval gate compares them, whatever type the destination keeps them in.
    """
    for change in block.changes:
        now = answered.get(change.change_id)
        if now is None:
            raise KitFailure(
                f"{change.change_id} was written to {destination.name}, and current() gave no record for it"
            )
        for name, value in (change.record or {}).items():
            if name not in now or not is_same(now[name], value):
                raise KitFailure(
                    f"the {name} of {change.change_id} is not what was written to {destination.name}: "
                    "current() gives each field under the name it was sent with"
                )


def check_source_resumes(source: Source, *, key: str, ctx: Context | None = None) -> None:
    """Reads the source whole, then resumes it from each read cursor it gave; every later record must come again.

    Raises `KitFailure` when the read does not end with its last block, or names the first key
    lost when the read resumes, and the key it resumed after.
    """
    context = _context(source, ctx)
    blocks = list(source.read(context, None))
    if not blocks or not blocks[-1].last:
        raise KitFailure("the read did not end with a last block, so the hub would decide no deletes")
    for at, block in enumerate(blocks[:-1]):
        resumed = {record_key(record, key) for each in source.read(context, block.cursor) for record in each.records}
        later = [record_key(record, key) for each in blocks[at + 1 :] for record in each.records]
        if lost := [each for each in later if each not in resumed]:
            after = record_key(block.records[-1], key) if block.records else f"block {at + 1}"
            raise KitFailure(f"{lost[0]} is lost when the read resumes after {after}")


def check_fetch(source: Source, *, key: str, missing: str, ctx: Context | None = None) -> None:
    """Reads the source whole, then fetches every key it gave and `missing`, a key it has no record of.

    Each record must come as the read gave it, spelled as the hub's fingerprint spells it (12.00 is
    not 12.0), or a record fetched unchanged would look changed;
    `missing` alone must be `Deleted`. Raises `KitFailure` naming the key; never a value.
    """
    context = _context(source, ctx)
    read = {record_key(record, key): record for block in source.read(context, None) for record in block.records}
    blocks = list(source.fetch(context, [*read, missing]))
    if not blocks or not blocks[-1].last:
        raise KitFailure("the fetch did not end with a last block")
    fetched = {record_key(record, key): record for block in blocks for record in block.records}
    deleted = {each.key for block in blocks for each in block.deletes}
    for each, record in read.items():
        if each in deleted:
            raise KitFailure(f"{each} is at the source, and fetch() said Deleted for it")
        if each not in fetched:
            raise KitFailure(f"{each} is at the source, and fetch() gave no record for it")
        if canonical_json(fetched[each]) != canonical_json(record):  # as the hub's fingerprint tells them apart
            raise KitFailure(f"{each} is not fetched as it is read: an unchanged record would look changed")
    not_asked = sorted(deleted - {*read, missing})
    if not_asked:
        raise KitFailure(f"{not_asked[0]} was not asked for, and fetch() said Deleted for it")
    if missing in fetched or missing not in deleted:
        raise KitFailure(f"{missing} is not at the source, and fetch() did not say Deleted for it")
