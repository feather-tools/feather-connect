"""What a hold would change, as an approver looks at it before deciding (approval-gate; server-commands).

Each change still waiting is shown as it was kept: what would be sent, what the destination had, how
that was known, and why it waits. One who may not see personal data gets its key and the kind of
rule only. `holds` checks who asks; this module reads what the hold keeps, in the caller's tenant.
"""

from dataclasses import astuple, dataclass, field, replace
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


HOLD_PAGE = 200  # changes on one page of a hold
_MOST_DIGITS = 12


@dataclass(frozen=True)
class Place:
    """Where a kept change is, as a hold's pages are ordered: the delivery's block, the kept block, its row.

    `text` is how a page says where the next one starts; `place_of` reads it back.
    """

    block_number: int
    kept_block_id: UUID
    row: int

    @property
    def text(self) -> str:
        """The place as one word, `<block>.<kept block id>.<row>`."""
        return f"{self.block_number}.{self.kept_block_id}.{self.row}"


_FIRST = Place(-1, UUID(int=0), 0)


def place_of(text: str | None) -> Place:
    """The place `Place.text` wrote; the first one for none, or for one that does not read back."""
    block, _, rest = (text or "").partition(".")
    kept_block, _, row = rest.partition(".")
    if not (block.isdigit() and row.isdigit() and len(block) + len(row) <= _MOST_DIGITS):
        return _FIRST
    try:
        return Place(int(block), UUID(kept_block), int(row))
    except ValueError:
        return _FIRST


@dataclass(frozen=True)
class _Where:
    """Where a waiting record's change is kept."""

    block_number: int
    kept_block_id: UUID
    kept_row: int


_WAITING = """
    SELECT k.block_number, w.kept_block_id, w.kept_row FROM fcon.waiting_record w
    JOIN fcon.kept_change_block k ON k.tenant_id = %(tenant_id)s AND k.id = w.kept_block_id
    WHERE w.tenant_id = %(tenant_id)s AND w.hold_id = %(hold_id)s AND w.state = 'waiting'
        AND (k.block_number, k.id, w.kept_row) >= (%(block_number)s, %(kept_block_id)s, %(row)s)
    ORDER BY k.block_number, k.id, w.kept_row
    LIMIT %(limit)s
"""


def _of_records_hold(tx: Transaction, hold_id: UUID, start: Place) -> list[tuple[Place, KeptChange]]:
    """A page and one more of the changes of a hold of records that still wait, from `start`, in the order they would go."""
    params = {"hold_id": hold_id, **vars(start), "limit": HOLD_PAGE + 1}
    rows = tx.fetch_all(_Where, _WAITING, params)
    blocks = kept.read(tx, {row.kept_block_id for row in rows})
    # A block a decision dropped since the rows were read was decided meanwhile: none of it waits now.
    return [
        (Place(row.block_number, row.kept_block_id, row.kept_row), blocks[row.kept_block_id][row.kept_row])
        for row in rows
        if row.kept_block_id in blocks
    ]


def _of_delivery_hold(tx: Transaction, delivery_id: UUID, start: Place) -> list[tuple[Place, KeptChange]]:
    """A page and one more of the changes of a delivery that waits whole, from `start`.

    The records its slice would lose are among them; a delete that does nothing is not. Reads one kept block at a time.
    """
    found: list[tuple[Place, KeptChange]] = []
    for block in kept.whole_blocks_from(tx, delivery_id, start.block_number, start.kept_block_id):
        at = Place(block.number, block.id, 0)
        found += [
            (replace(at, row=row), change)
            # A block a rejection dropped since it was listed was decided meanwhile: none of it waits now.
            for row, change in enumerate(kept.read(tx, [block.id]).get(block.id, []))
            if change.role != "undeleted" and (at.block_number, at.kept_block_id, row) >= astuple(start)
        ]
        if len(found) > HOLD_PAGE:
            break
    return found


@dataclass(frozen=True)
class KeptPage:
    """A page of a hold's changes as they are kept, and where the next page starts: None when this is the last."""

    changes: list[KeptChange]
    next: str | None


def kept_page(tx: Transaction, hold_id: UUID, held_whole: UUID | None, start: Place = _FIRST) -> KeptPage:
    """A page of the waiting hold's changes, from `start`, in the order they would go; `held_whole` as `changes_of` takes it."""
    if held_whole is None:
        found = _of_records_hold(tx, hold_id, start)
    else:
        found = _of_delivery_hold(tx, held_whole, start)
    following = found[HOLD_PAGE][0].text if len(found) > HOLD_PAGE else None
    return KeptPage([change for _, change in found[:HOLD_PAGE]], following)


@dataclass(frozen=True)
class ChangesPage:
    """A page of what a hold would change, and where the next page starts: None when this is the last."""

    changes: list[ChangeShown]
    next: str | None


def changes_of(  # noqa: PLR0913  # the hold, what it holds, what follows it, the page, and the caller's right
    tx: Transaction,
    hold_id: UUID,
    held_whole: UUID | None,
    following: Following,
    start: Place = _FIRST,
    *,
    may_see_personal_data: bool,
) -> ChangesPage:
    """A page of what the waiting hold would change, from `start`.

    `held_whole` is the delivery it holds as one, None for a hold of records; `following` says what waits behind it.
    """
    page = kept_page(tx, hold_id, held_whole, start)
    shown = [
        _shown(change, following.by_key[change.key], may_see_personal_data=may_see_personal_data)
        for change in page.changes
    ]
    return ChangesPage(shown, page.next)


@dataclass(frozen=True)
class Totals:
    """How much a hold holds, or a decision decided: its changes in all, of them how many are new, updates and deletes.

    Every page of a hold gives them, with how many `pages` it has, since an approver may approve every
    page without opening each (decision 9; the owner, 24-Dec-2026). They are counted from what was
    written as each change was kept, never from the kept blocks themselves.
    """

    changes: int
    new: int
    updates: int
    deletes: int
    pages: int | None = None  # how many pages `fcon holds show` gives them on; None in a decision's totals

    @classmethod
    def of(cls, changes: int, new: int, deletes: int, *, paged: bool = False) -> Totals:
        """The totals of so many changes, the rest of them updates; with `paged`, on how many pages."""
        pages = -(-changes // max(HOLD_PAGE, 1)) if paged else None
        return cls(changes, new, changes - new - deletes, deletes, pages)


@dataclass(frozen=True)
class _Counts:
    """Changes counted in all, new and deletes."""

    changes: int
    new: int
    deletes: int


# The changes a hold of records still holds that a page can show: those kept, as `_WAITING` reads them.
_RECORDS_COUNTED = """
    SELECT count(*) AS changes, count(*) FILTER (WHERE w.change_kind = 'new') AS new,
        count(*) FILTER (WHERE w.change_kind = 'delete') AS deletes
    FROM fcon.waiting_record w
    JOIN fcon.kept_change_block k ON k.tenant_id = %(tenant_id)s AND k.id = w.kept_block_id
    WHERE w.tenant_id = %(tenant_id)s AND w.hold_id = %(hold_id)s AND w.state = 'waiting'
"""

# What a delivery held as one keeps, as `kept.whole_blocks_from` reads it: deletes it skips left out.
_WHOLE_COUNTED = """
    SELECT coalesce(sum(k.new_count + k.update_count + k.delete_count), 0)::integer AS changes,
        coalesce(sum(k.new_count), 0)::integer AS new, coalesce(sum(k.delete_count), 0)::integer AS deletes
    FROM fcon.kept_change_block k
    WHERE k.tenant_id = %(tenant_id)s AND k.delivery_id = %(delivery_id)s
        AND NOT EXISTS (
            SELECT FROM fcon.waiting_record w WHERE w.tenant_id = %(tenant_id)s AND w.kept_block_id = k.id)
"""


@dataclass(frozen=True)
class _Unkept:
    """How many changes of a hold wait and are not kept, or whether its whole delivery has none kept."""

    records: int
    is_whole: bool


# A hold from before what waits was kept has nothing a page could show, though it can be decided.
_UNKEPT = """
    SELECT (SELECT count(*) FROM fcon.waiting_record w WHERE w.tenant_id = %(tenant_id)s
            AND w.hold_id = %(hold_id)s AND w.state = 'waiting' AND w.kept_block_id IS NULL) AS records,
        %(held_whole)s::uuid IS NOT NULL AND NOT EXISTS (SELECT FROM fcon.kept_change_block k
            WHERE k.tenant_id = %(tenant_id)s AND k.delivery_id = %(held_whole)s) AS is_whole
"""


def unkept_of(tx: Transaction, hold_id: UUID, held_whole: UUID | None) -> int | None:
    """How many of the waiting hold's changes were not kept, so can't be shown: 0 for none, None for a whole delivery's."""
    found = tx.fetch_one(_Unkept, _UNKEPT, {"hold_id": hold_id, "held_whole": held_whole})
    if found is None:  # pragma: no cover - a SELECT of values gives one row
        raise LookupError(hold_id)
    return None if found.is_whole else found.records


def totals_of(tx: Transaction, hold_id: UUID, held_whole: UUID | None, *, paged: bool = True) -> Totals:
    """How much the waiting hold holds: of the delivery `held_whole` when it is held as one, else of its waiting records."""
    if held_whole is None:
        counted = tx.fetch_one(_Counts, _RECORDS_COUNTED, {"hold_id": hold_id})
    else:
        counted = tx.fetch_one(_Counts, _WHOLE_COUNTED, {"delivery_id": held_whole})
    if counted is None:  # pragma: no cover - an aggregate gives one row
        raise LookupError(hold_id)
    return Totals.of(counted.changes, counted.new, counted.deletes, paged=paged)
