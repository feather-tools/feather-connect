"""A route's record transforms: the pieces a route sends for one source change (#49 rounds 3 to 6; `fcon_core`).

A route transform, `fn(change, ctx)`, returns a change, a list of changes (pieces), `Skip` or
`Delete()`. The route's transforms run in order, each on every piece the one before made; the
pieces are then numbered, so each has the `change_id` of its source key and index and its own
idempotency key. Nothing is deleted at the destination unless the record was deleted at the
source or a transform returned `Delete()` (owner, #55, 13-Dec-2026): a record the transforms
skip, and a stored piece the record no longer makes, stay there as they were, and their
cross-references are kept, so a later delete still reaches them. `Delete()` turns the change
into a delete of every stored piece, sent with no record; the transforms after it do not run,
and a `Delete()` for one piece while another is kept fails, since it is ambiguous. A delete
arrives with the key's last stored content: `Skip` skips every stored piece, a change becomes
one delete per stored piece, and a list fails, since a delete cannot be split. A route's table
transforms run between the record transforms and the numbering, on the whole block's upserts
(`block_pieces`, `core.table_transforms`). A destination that skips deletes is sent none, so a
deleted record never reaches the transforms and a transform's `Delete()` sends nothing (#146).
`block_pieces` also names the source keys left with no
piece, which a host answers beside the pieces, and logs a block's count of pieces deleted by
`Delete()`; `shaped` logs a transform's error too. The in-memory engine and the package host and
`fcon data deliver` all call these (design decisions 1 to 3), so the two cannot drift. Never sends
anything itself.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from fcon_sdk.changes import Change, ChangeBlock
from fcon_sdk.connectors import Context, Destination
from fcon_sdk.core.keys import change_id, idem_key, key_of
from fcon_sdk.core.table_transforms import table_transformed
from fcon_sdk.declarations import Route, Transform
from fcon_sdk.values import Delete, Skip


@dataclass(frozen=True)
class RouteShaping:
    """How a route shapes what it sends: its record transforms, its table transforms, the dataset's key field.

    `skips_deletes` says its destination is sent no delete.
    """

    transforms: Sequence[Transform]
    table_transforms: Sequence[Transform]
    key_field: str
    skips_deletes: bool = False

    @classmethod
    def of(cls, route: Route, destination: Destination, key_field: str) -> RouteShaping:
        """How `route` shapes what it sends to `destination`: its own, or the one that takes its place in a test."""
        return cls(route.transforms, route.table_transforms, key_field, destination.deletes == "skip")

    def leaves_out(self, change: Change) -> bool:
        """Whether the change, or the piece, is a delete the destination skips."""
        return self.skips_deletes and change.op == "delete"


@dataclass(frozen=True)
class RoutePieces:
    """What a route makes of a block's source changes: the pieces to send, and the source keys it sends nothing for.

    Each such key is in one of the two: `undeleted` when the destination skips its delete, else
    `skipped`, when the transforms left it with no piece.
    """

    sent: tuple[Change, ...]
    skipped: tuple[str, ...] = ()
    undeleted: tuple[str, ...] = ()


def _pieces_of(result: object, change: Change) -> list[Change] | Delete:
    """What one transform made of `change`: a list of pieces, or `Delete()`; raises `TypeError` for a split delete or a wrong value."""
    if result is Skip:
        return []
    if isinstance(result, Delete):
        return result
    if isinstance(result, Change):
        return [result]
    if isinstance(result, list) and all(isinstance(each, Change) for each in result):  # pyright: ignore[reportUnknownVariableType]
        if change.op == "delete":
            raise TypeError(
                f"{change.key}: a route transform returned a list for a delete, and a delete cannot be split"
            )
        return list(result)  # pyright: ignore[reportUnknownArgumentType]
    raise TypeError(
        f"{change.key}: a route transform returned {result!r}, not a change, a list of changes, Skip or Delete()"
    )


def _deleted(change: Change) -> Change:
    """`change` turned into a delete of its key with no record, as a transform's `Delete()` asks."""
    return replace(change, op="delete", record=None)


def transformed(change: Change, transforms: Sequence[Transform], ctx: Context) -> tuple[Change, list[Change]]:
    """The change the route works on and the pieces its transforms made of it, not yet numbered.

    Each transform runs on every piece the one before made. When a transform returns
    `Delete()` for any piece and keeps none (a skipped piece is not kept), the change becomes a
    delete with no record (`_deleted`), its one piece, and the transforms after it do not run. Raises `TypeError` when a transform splits a
    delete, returns `Delete()` for one piece while it keeps another, or returns something else.
    """
    pieces = [change]
    for transform in transforms:
        results = [(piece, _pieces_of(transform(piece, ctx), piece)) for piece in pieces]
        if any(isinstance(made, Delete) for _, made in results):
            if any(isinstance(made, list) and made for _, made in results):
                raise TypeError(f"{change.key}: a route transform returned Delete() for one piece and kept another")
            deleted = _deleted(change)
            return deleted, [deleted]
        pieces = [each for _, made in results if isinstance(made, list) for each in made]
    return change, pieces


def numbered_pieces(change: Change, pieces: Sequence[Change], block: str) -> list[Change]:
    """What the route sends for `change` once its transforms made `pieces`, in the block whose idempotency key is `block`.

    `change.dest_ids` holds the key's stored pieces. An upsert's piece n gets the `change_id` of
    the source key and n, and its idempotency key from `block`; a stored piece it no longer makes
    gets nothing, so it stays at the destination. A delete the transforms kept (its first piece)
    becomes one delete per stored piece, each with that piece's record: the transformed one for a
    source delete, none for a transform's `Delete()`.
    """
    if change.op == "delete":
        if not pieces:  # the transform skipped the delete: no stored piece gets one
            return []
        mapped = pieces[0]
        return [replace(mapped, change_id=piece, idem_key=idem_key(block, piece)) for piece in change.dest_ids]
    numbered = [change_id(change.key, n) for n in range(len(pieces))]
    return [
        replace(piece, change_id=at, idem_key=idem_key(block, at)) for piece, at in zip(pieces, numbered, strict=True)
    ]


def route_pieces(change: Change, transforms: Sequence[Transform], ctx: Context, block: str) -> list[Change]:
    """The pieces the route sends for one source change of the block whose idempotency key is `block`.

    Runs the route's transforms (`transformed`), then numbers what they made, or the deletes
    of its stored pieces (`numbered_pieces`). Raises `TypeError`, a programming error that fails
    the delivery, for what a transform must not return (`transformed`).
    """
    return numbered_pieces(*transformed(change, transforms, ctx), block)


def block_pieces(changes: Sequence[Change], shaping: RouteShaping, ctx: Context, block: str) -> RoutePieces:
    """What the route makes of a block's source changes, in their order, the block's idempotency key being `block`.

    Each change goes through the record transforms, except a delete the destination skips, then the
    block's upserts through the table transforms at once, then each change's pieces are numbered, or
    its stored pieces deleted (`numbered_pieces`). Logs on `ctx.log` how many stored pieces the transforms' `Delete()`
    deletes, when any, by count only. Raises `TypeError`, a programming error that fails the
    delivery, for what either kind of transform must not return.
    """
    undeleted = {change.key for change in changes if shaping.leaves_out(change)}
    sources = [change for change in changes if not shaping.leaves_out(change)]
    made = [transformed(change, shaping.transforms, ctx) for change in sources]
    made = table_transformed(made, shaping.table_transforms, ctx, shaping.key_field)
    sent: list[Change] = []
    deleted_by_transform = 0
    for source, (change, pieces) in zip(sources, made, strict=True):
        numbered = numbered_pieces(change, pieces, block)
        if any(shaping.leaves_out(piece) for piece in numbered):
            undeleted.add(source.key)
            numbered = [piece for piece in numbered if not shaping.leaves_out(piece)]
        if source.op == "upsert" and change.op == "delete":
            deleted_by_transform += len(numbered)
        sent += numbered
    if deleted_by_transform:
        ctx.log.info("block %s: %d pieces deleted by Delete()", block, deleted_by_transform)
    answered = {key_of(piece.change_id) for piece in sent}
    unsent = dict.fromkeys(change.key for change in changes if change.key not in answered)
    return RoutePieces(
        tuple(sent),
        skipped=tuple(key for key in unsent if key not in undeleted),
        undeleted=tuple(key for key in unsent if key in undeleted),
    )


def shaped(block: ChangeBlock, shaping: RouteShaping, ctx: Context) -> RoutePieces:
    """What the route makes of the block's source changes (`block_pieces`), for a sender of the server's.

    A transform's error is logged on `ctx.log`, whose name is the route's, by its kind only,
    never a record or a key (they can hold personal data), then raised.
    """
    try:
        return block_pieces(block.changes, shaping, ctx, block.block_key)
    except Exception as err:
        ctx.log.warning("a route transform failed with %s", type(err).__name__)
        raise
