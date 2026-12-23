"""What a hold would change, as an approver looks at it before deciding (approval-gate; server-commands).

Each change still waiting is shown as it was kept: what would be sent, what the destination had, how
that was known, and why it waits. One who may not see personal data gets its key and the kind of
rule only. `holds` checks who asks; this module reads what the hold keeps, in the caller's tenant.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fcon_sdk.changes import Op, Record
from fcon_server.delivery import kept
from fcon_server.delivery.following import Following
from fcon_server.delivery.kept import KeptChange, KnownFrom
from fcon_server.store.transaction import Transaction

type CurrentIs = Literal["read", "last sent", "not known"]
_IS: dict[KnownFrom, CurrentIs] = {"destination": "read", "last sent": "last sent", "not known": "not known"}


@dataclass(frozen=True)
class ChangeShown:
    """A waiting change: its key, what would be done, the rule that holds it and why, and both records.

    `why` holds the values that matched, or without the right to see them the rule's own text; it is
    None for a change that waits only with the others. `record` is None for a delete and `current`
    for a record the destination lacks; both, with `current_is`, how that is known, for one who may not
    see them. `behind` is how many later changes of the record wait behind it.
    """

    key: str
    op: Op
    rule: str | None
    why: str | None = field(repr=False)
    record: dict[str, object] | None = field(repr=False)
    current: dict[str, object] | None = field(repr=False)
    current_is: CurrentIs | None
    behind: int


def _plain(record: Record | None) -> dict[str, object] | None:
    """The record as JSON can carry it with no number changed: a decimal as its text."""
    if record is None:
        return None
    return {name: str(value) if isinstance(value, Decimal) else value for name, value in record.items()}


def _shown(change: KeptChange, behind: int, *, may_see_personal_data: bool) -> ChangeShown:
    """The change as this caller may see it."""
    if not may_see_personal_data:
        return ChangeShown(change.key, change.op, change.rule, change.line, None, None, None, behind)
    records = _plain(change.record), _plain(change.current)
    return ChangeShown(change.key, change.op, change.rule, change.why, *records, _IS[change.known_from], behind)


@dataclass(frozen=True)
class _Where:
    """Where a waiting record's change is kept."""

    kept_block_id: UUID
    kept_row: int


_WAITING = """
    SELECT w.kept_block_id, w.kept_row FROM fcon.waiting_record w
    JOIN fcon.kept_change_block k ON k.tenant_id = %(tenant_id)s AND k.id = w.kept_block_id
    WHERE w.tenant_id = %(tenant_id)s AND w.hold_id = %(hold_id)s AND w.state = 'waiting'
    ORDER BY k.block_number, k.id, w.kept_row
"""


def _of_records_hold(tx: Transaction, hold_id: UUID) -> Iterable[KeptChange]:
    """The changes of a hold of records that still wait, in the order they would have gone."""
    rows = tx.fetch_all(_Where, _WAITING, {"hold_id": hold_id})
    blocks = kept.read(tx, {row.kept_block_id for row in rows})
    return [blocks[row.kept_block_id][row.kept_row] for row in rows]


def _of_delivery_hold(tx: Transaction, delivery_id: UUID) -> Iterable[KeptChange]:
    """The changes of a delivery that waits whole, the records its slice would lose too; not a delete that does nothing."""
    blocks = kept.of_whole_delivery(tx, delivery_id)
    return [change for block in blocks for change in block.changes if change.role != "undeleted"]


def changes_of(
    tx: Transaction, hold_id: UUID, held_whole: UUID | None, following: Following, *, may_see_personal_data: bool
) -> list[ChangeShown]:
    """What the waiting hold would change; `held_whole` is the delivery it holds as one, None for a hold of records.

    `following` says what waits behind it.
    """
    found = _of_records_hold(tx, hold_id) if held_whole is None else _of_delivery_hold(tx, held_whole)
    return [
        _shown(change, following.by_key[change.key], may_see_personal_data=may_see_personal_data) for change in found
    ]
