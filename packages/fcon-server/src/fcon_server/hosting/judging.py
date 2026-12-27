"""What the approval gate asks a package host about a block, checked: its pieces, and what the destination has now (approval-gate, decisions 1 and 6).

`run_shape` has the route's transforms run, writing nothing, and gives the pieces they made;
`run_current` gives the destination's records of the block's changes. The worker judges the pieces
and sends those that go with `session.run_ready`. Each asks in one frame (`session.ask_host`), and
gives the ending that says why when the host can't answer, as sending a block does.

What they give is as it would be written, so it may hold the task's secrets: whoever keeps, shows
or logs any of it masks it first, with the redactor of the request's secrets. An ending's reason is
masked here. What a host says is checked in full, as it may be a package's code talking.
"""

from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace

from fcon_sdk.boundary.delivering import encode_changes
from fcon_sdk.boundary.frames import Frame, ProtocolError
from fcon_sdk.boundary.judging import ShapedBlock, decode_current, decode_shaped
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.changes import Change, ChangeBlock, Record
from fcon_sdk.core.keys import change_id, idem_key, key_of
from fcon_server.engine.claims import ClaimedTask
from fcon_server.hosting.calls import Calls
from fcon_server.hosting.session import (
    DECODED_PER_BODY,
    BlockQuestion,
    DeliverEnding,
    DeliverRequest,
    Host,
    Lookups,
    PackageLog,
    ask_host,
    block_fields,
    check_unsent,
)


@dataclass(frozen=True)
class CurrentValues:
    """The destination's records of a block's changes, by change id: None for one it lacks; one left out is not known.

    They may hold the task's secrets, so they are left out when it is printed.
    """

    records: Mapping[str, Record | None] = field(repr=False)


@dataclass(frozen=True)
class NoCurrentValues:
    """The destination can't be read: its connector has no `current`."""


def _checked_piece(piece: Change, source: Change, block_key: str, pieces_of_key: int) -> Change:
    """The piece, when it is one the transforms can make of its source change, with what the hub knows of that change.

    An upsert's pieces are numbered from 0; a delete is of a piece the route sent before. The ids
    the destination gave and the maybe-sent mark are the hub's own, never the host's word. Raises
    `ProtocolError` otherwise.
    """
    can_have = source.dest_ids.keys() | {change_id(source.key, number) for number in range(pieces_of_key)}
    if piece.change_id not in can_have:
        raise ProtocolError(f"the piece {piece.change_id} is not one its change can have")
    if piece.idem_key != idem_key(block_key, piece.change_id):
        raise ProtocolError(f"the piece {piece.change_id} came with another idempotency key")
    return replace(piece, dest_ids=source.dest_ids, maybe_sent=source.maybe_sent)


def _checked_shape(block: ChangeBlock, shaped: ShapedBlock, preconditions: Collection[str]) -> ShapedBlock:
    """The shaped block, when each piece is of a source key the block holds, once, and every other key is said to be sent nothing.

    Raises `ProtocolError` otherwise, and for a piece held by a precondition not among those asked.
    """
    if {name for names in shaped.preconditions.values() for name in names} - set(preconditions):
        raise ProtocolError("a piece names a precondition it was not asked about")
    sources = {change.key: change for change in block.changes}
    counts = Counter(key_of(piece.change_id) for piece in shaped.pieces)
    seen: set[str] = set()
    pieces: list[Change] = []
    for piece in shaped.pieces:
        key = key_of(piece.change_id)
        if key not in sources:
            raise ProtocolError(f"the piece {piece.change_id} is of a key the block does not have")
        if piece.change_id in seen:
            raise ProtocolError(f"the piece {piece.change_id} came twice")
        seen.add(piece.change_id)
        pieces.append(_checked_piece(piece, sources[key], block.block_key, counts[key]))
    check_unsent(set(sources), set(counts), [*shaped.skipped, *shaped.undeleted])
    return replace(shaped, pieces=tuple(pieces))


def run_shape(  # noqa: PLR0913  # as `session.run_deliver`
    host: Host,
    claimed: ClaimedTask,
    request: DeliverRequest,
    block: ChangeBlock,
    *,
    preconditions: Collection[str],
    package_log: PackageLog | None = None,
    lookups: Lookups | None = None,
    calls: Calls | None = None,
) -> ShapedBlock | DeliverEnding:
    """Has the host shape a block of source changes, writing nothing: the pieces to judge, and the source keys sent nothing.

    Each piece keeps its change id, key and idempotency key when it is sent later, at once or once
    approved. A field it doesn't have is absent from its record, never None. **Not masked**: see
    this file's description. `preconditions` are the names of the route's own rules in force (a
    policy's `FlowCode` rules), each asked of every piece; one switched off is left out, so it is
    never run. One that raises ends the block as a transform's error does. `package_log` and `lookups` are the task's and the delivery's, as for
    `session.run_deliver`. Gives the ending, never "done", when the host can't answer, or answers
    with pieces that don't fit the block.
    """

    def read(frame: Frame, _: Redactor) -> ShapedBlock | None:
        """The block's pieces, checked, from the frame that answers with them."""
        if frame.type != "shaped":
            return None
        shaped = decode_shaped(frame.body, DECODED_PER_BODY * request.block_cap)
        return _checked_shape(block, shaped, preconditions)

    asked = block_fields(request, block) | {"preconditions": sorted(preconditions)}
    question = BlockQuestion("shape", asked, encode_changes(block.changes), read)
    return ask_host(host, claimed, request, question, package_log, lookups, calls)


def _checked_current(block: ChangeBlock, body: bytes, cap: int) -> CurrentValues:
    """The destination's records, when each is of a change the block holds, once; raises `ProtocolError` otherwise."""
    asked = {change.change_id for change in block.changes}
    records: dict[str, Record | None] = {}
    for change, record in decode_current(body, DECODED_PER_BODY * cap):
        if change not in asked:
            raise ProtocolError(f"a current record is of the change {change}, which was not asked about")
        if change in records:
            raise ProtocolError(f"the change {change} was answered twice")
        records[change] = record
    return CurrentValues(records)


def run_current(  # noqa: PLR0913  # as `session.run_deliver`
    host: Host,
    claimed: ClaimedTask,
    request: DeliverRequest,
    block: ChangeBlock,
    package_log: PackageLog | None = None,
    lookups: Lookups | None = None,
    calls: Calls | None = None,
) -> CurrentValues | NoCurrentValues | DeliverEnding:
    """Asks what the destination has now for each of the block's changes, or says it can't be read.

    The changes are pieces `run_shape` gave, by whose change ids the records come back. **Not
    masked**: see this file's description. Gives the ending, never "done", when the read failed or
    the host's answer doesn't fit the block.
    """

    def read(frame: Frame, _: Redactor) -> CurrentValues | NoCurrentValues | None:
        """The destination's records, checked, from the frame that answers with them."""
        if frame.type == "no_current":
            return NoCurrentValues()
        return _checked_current(block, frame.body, request.block_cap) if frame.type == "current" else None

    question = BlockQuestion("current", block_fields(request, block), encode_changes(block.changes), read)
    return ask_host(host, claimed, request, question, package_log, lookups, calls)
