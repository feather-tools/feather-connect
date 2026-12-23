"""What an approver let go, against what its destination has just before it is written (approval-gate, design decision 8).

`read_again` asks the destination and says which of a block's approved changes it has already, and which
have to wait again since their value changed, each as it is then kept. `gate` sends the others. The
comparison itself is `fcon_sdk.core.gate_approved`'s.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import cast

from fcon_sdk.changes import ChangeBlock, Record
from fcon_sdk.core.gate import NoRecord, Piece
from fcon_sdk.core.gate_approved import CHANGED_SINCE, since_approved
from fcon_server.delivery.gate_host import GateHost
from fcon_server.delivery.kept import KeptChange


@dataclass(frozen=True)
class ReadAgain:
    """What a block's approved changes meet at the destination now, by change id: those not named go."""

    already: frozenset[str] = frozenset()
    changed: Mapping[str, KeptChange] = field(default_factory=dict[str, KeptChange])  # each as it waits again


def _seen(change: KeptChange) -> Record | NoRecord:
    """What the approver was shown of the destination's record."""
    if change.current is not None:
        return change.current
    return NoRecord.NOT_KNOWN if change.known_from == "not known" else NoRecord.NOT_THERE


def read_again(host: GateHost, block: ChangeBlock, approved: Mapping[str, KeptChange]) -> ReadAgain:
    """Reads the destination's records of the block's approved changes and compares each with what its approver saw.

    One the destination can't say goes, as do all where it can't be read. Raises `CannotReadError`
    when the read failed: nothing is then written.
    """
    now = host.current(block) if block.changes else None
    if now is None:
        return ReadAgain()
    since = {
        each.change_id: since_approved(
            Piece(each.op, each.record, _seen(approved[each.change_id])), now[each.change_id]
        )
        for each in block.changes
        if each.change_id in now
    }
    already = frozenset(each for each, became in since.items() if became == "already there")
    changed = {
        each: replace(
            approved[each],
            current=cast(Record | None, host.mask.value(now[each])),
            known_from="destination",
            line=CHANGED_SINCE,
            why=CHANGED_SINCE,
        )
        for each, became in since.items()
        if became == "changed"
    }
    return ReadAgain(already, changed)
