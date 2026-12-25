"""What tells a hold from the others of its delivery: the group it is of, and what its decisions came to so far (approvals).

On a route approved by group each group waits under a hold of its own, so two holds of one slice look
alike without it. The group is named by its value, taken from a kept change, for one who may see
personal data; for anyone else, and past `MOST_BLOCKS` kept blocks, by its number among the
delivery's holds. A hold decided in parts was both approved and rejected, whatever its last decision was.
"""

from collections.abc import Collection
from dataclasses import dataclass, field
from uuid import UUID

from fcon_sdk.core.gate import value_text
from fcon_server.delivery import kept
from fcon_server.delivery.parts import digest_of, group_field, group_value
from fcon_server.store.transaction import Transaction

MOST_BLOCKS = 50  # kept blocks read to name the groups of a list


@dataclass(frozen=True)
class DecidedInAll:
    """How many of a hold's changes its decisions approved so far, and how many they rejected."""

    approved: int
    rejected: int

    @property
    def is_in_parts(self) -> bool:
        """Whether some were approved and others rejected."""
        return bool(self.approved and self.rejected)


@dataclass(frozen=True)
class HoldFacts:
    """What is told of a hold of records: its group, None for one of no single group, and its decisions so far.

    `decided` is None where it isn't known: a newer change replaced one of the hold's.
    """

    group: str | None = field(repr=False)
    decided: DecidedInAll | None


@dataclass(frozen=True)
class _Row:
    """What the rows of a hold's changes say, and its place among its delivery's holds of records."""

    id: UUID
    route_id: UUID | None
    number: int
    changes: int
    waiting: int
    approved: int
    rejected: int
    group_digest: str | None
    kept_block_id: UUID | None
    kept_row: int | None


# An approved change is released into a delivery, and says which even when that gave it back; a rejected one is
# set aside. One replaced by a newer change of its record may have been either, or decided by no one.
_FACTS = """
    WITH numbered AS (
        SELECT h.id, h.route_id, row_number() OVER (PARTITION BY h.delivery_id ORDER BY h.id) AS number
        FROM fcon.hold h WHERE h.tenant_id = %(tenant_id)s AND h.kind = 'records' AND h.delivery_id IN (
            SELECT o.delivery_id FROM fcon.hold o WHERE o.tenant_id = %(tenant_id)s AND o.id = ANY(%(ids)s))
    )
    SELECT n.id, n.route_id, n.number, count(*) AS changes, count(*) FILTER (WHERE w.state = 'waiting') AS waiting,
        count(w.released_delivery_id) AS approved,
        count(*) FILTER (WHERE w.released_delivery_id IS NULL AND w.state = 'set_aside') AS rejected,
        CASE WHEN count(w.group_digest) = count(*) AND min(w.group_digest) = max(w.group_digest)
            THEN min(w.group_digest) END AS group_digest,
        (array_agg(w.kept_block_id ORDER BY w.id) FILTER (WHERE w.state = 'waiting'))[1] AS kept_block_id,
        (array_agg(w.kept_row ORDER BY w.id) FILTER (WHERE w.state = 'waiting'))[1] AS kept_row
    FROM numbered n JOIN fcon.waiting_record w ON w.tenant_id = %(tenant_id)s AND w.hold_id = n.id
    WHERE n.id = ANY(%(ids)s) GROUP BY n.id, n.route_id, n.number ORDER BY n.id
"""


def facts_of(tx: Transaction, hold_ids: Collection[UUID], *, may_see: bool) -> dict[UUID, HoldFacts]:
    """The facts of those of the holds that are of records; a group's value only when `may_see`."""
    rows = tx.fetch_all(_Row, _FACTS, {"ids": list(hold_ids)}) if hold_ids else []
    fields = {each: group_field(tx, each) for each in {row.route_id for row in rows if row.group_digest is not None}}
    values = _values(tx, rows, fields) if may_see else {}
    return {row.id: HoldFacts(_group(row, fields.get(row.route_id), values), _decided(row)) for row in rows}


def _decided(row: _Row) -> DecidedInAll | None:
    """What the hold's decisions came to so far; None when what became of one of its changes is not known."""
    is_known = row.approved + row.rejected + row.waiting == row.changes
    return DecidedInAll(row.approved, row.rejected) if is_known else None


def _group(row: _Row, field_name: str | None, values: dict[UUID, str]) -> str | None:
    """What the hold's group is called: its field and value, or its number where that isn't known or shown."""
    if row.group_digest is None:
        return None
    named = "group" if field_name is None else field_name
    return f"{named} {values.get(row.id, row.number)}"


def _values(tx: Transaction, rows: list[_Row], fields: dict[UUID | None, str | None]) -> dict[UUID, str]:
    """The value of each hold's group, by the hold's id, from the change of it that waits first.

    None for a route that groups by another field since: the kept change's digest tells.
    """
    wanted = [row for row in rows if row.group_digest is not None and row.kept_block_id is not None]
    block_ids = list(dict.fromkeys(row.kept_block_id for row in wanted if row.kept_block_id is not None))
    blocks = kept.read(tx, block_ids[:MOST_BLOCKS])
    found: dict[UUID, str] = {}
    for row in wanted:
        field_name, changes = fields.get(row.route_id), blocks.get(row.kept_block_id) if row.kept_block_id else None
        if field_name is None or changes is None or row.kept_row is None:
            continue
        change = changes[row.kept_row]
        if digest_of(change, field_name) == row.group_digest:
            found[row.id] = value_text(group_value(change, field_name))
    return found
