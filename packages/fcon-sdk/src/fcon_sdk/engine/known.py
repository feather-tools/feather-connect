"""What a route's destination has of the pieces to send, for the in-memory engine's approval gate (approval-gate, decision 6).

Read from the destination where its connector can say, else what the route last sent it.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta

from fcon_sdk.changes import Change, Record, Retry
from fcon_sdk.connectors import implements
from fcon_sdk.core.current_values import current_values
from fcon_sdk.engine.results import CurrentIs
from fcon_sdk.engine.route_work import Sending


class CannotReadError(Exception):
    """The destination could not be asked what it has: a passing error, with the wait it asked for, if it did."""

    def __init__(self, reason: str, after: timedelta | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.after = after


@dataclass(frozen=True)
class Known:
    """What the destination has of a piece, None when it lacks it, and how that is known."""

    record: Record | None
    current_is: CurrentIs


def read(sending: Sending, pieces: Sequence[Change]) -> Mapping[str, Record | None]:
    """What the destination says it has of the pieces, by change id; nothing of those it can't say.

    Raises `CannotReadError` when it could not be read.
    """
    if not pieces or not implements(sending.destination, "current"):
        return {}
    try:
        return current_values(sending.destination, sending.ctx, pieces)
    except Retry as err:
        raise CannotReadError(err.reason or "the destination could not be read", err.after) from None
    except Exception as err:
        raise CannotReadError(f"{type(err).__name__}: {err}") from err


def known(sending: Sending, slice_key: str, pieces: Sequence[Change]) -> dict[str, Known]:
    """What the destination has of each piece, for the slice: as it says, else as the route last sent it; raises as `read` does."""
    said = read(sending, pieces)
    return {
        each.change_id: Known(said[each.change_id], "read")
        if each.change_id in said
        else last_sent(sending, slice_key, each.change_id)
        for each in pieces
    }


def shown(sending: Sending, slice_key: str, pieces: Sequence[Change]) -> dict[str, Known]:
    """`known`, for an approver to see: when the destination can't be read, what was last sent."""
    try:
        return known(sending, slice_key, pieces)
    except CannotReadError:
        return {each.change_id: last_sent(sending, slice_key, each.change_id) for each in pieces}


def last_sent(sending: Sending, slice_key: str, change: str) -> Known:
    """What the route last sent of the piece; None when it sent none, or deleted it since."""
    return Known(sending.store.last_sent(sending.route_id, slice_key, change), "last sent")
