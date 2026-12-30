"""How the approval gate reaches a route's package, whoever sends the delivery (approval-gate, design decision 1).

`gate` asks a `GateHost` to shape a block, to say what the destination has and to write what goes:
a worker asks its package host (`fcon_server.worker.judging`); the tests give a host of their own.
Only workers deliver (#209). What a host gives is not masked but for what the ledger keeps: `mask` is what
the gate masks with before it keeps or logs anything.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

from fcon_sdk.boundary.delivering import SentPiece
from fcon_sdk.boundary.judging import ShapedBlock
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.changes import ChangeBlock, Outcomes, Record


class CannotReadError(Exception):
    """The destination could not be asked what it has now: a passing error, after which the host still works.

    `retry_after` is the wait the destination asked for, if it did.
    """

    def __init__(self, reason: str, retry_after: timedelta | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


@dataclass(frozen=True)
class Written:
    """What became of a block written: its pieces as the ledger keeps them, their secrets masked, and the outcomes."""

    pieces: Sequence[SentPiece]
    outcomes: Outcomes


class GateHost(Protocol):
    """A route's package, asked for one delivery; what it can't answer it raises, as its sender ends the delivery."""

    @property
    def mask(self) -> Redactor:
        """What masks the connection's secrets."""
        ...

    def shape(self, block: ChangeBlock, preconditions: frozenset[str]) -> ShapedBlock:
        """The pieces the route's transforms make of the block, not masked, and which of `preconditions` hold each."""
        ...

    def current(self, block: ChangeBlock) -> Mapping[str, Record | None] | None:
        """What the destination has of the block's pieces, by change id, not masked; None when it can't be asked at all.

        One it lacks is None, one it can't say is left out. Raises `CannotReadError` when the read failed.
        """
        ...

    def write(self, block: ChangeBlock) -> Written:
        """Writes the block's pieces as they are."""
        ...
