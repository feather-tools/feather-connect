"""A hold's changes in groups: by the rule that holds each, or by the route's group field (design decision 11).

The groups come from the kept changes themselves, read for a hold of up to `MOST_READ` of them; of
a bigger one only those by rule are counted, in the database. A group is named by its rule or its
digest, which is how a decision names it (`parts.Part`); its value is a record's, given only to one
who may see personal data.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from fcon_sdk.core.gate import value_text
from fcon_sdk.core.gate_judging import group_digest
from fcon_server.delivery import kept
from fcon_server.delivery.hold_changes import totals_of
from fcon_server.delivery.kept import KeptChange
from fcon_server.delivery.parts import NO_RULE, Group, group_value, kept_of, waiting_of
from fcon_server.store.transaction import Transaction

type By = Literal["reason", "field"]
"""What a hold's changes are grouped by: the rule that holds each, or the route's group field."""

MOST_READ = 5_000  # changes a page reads at once, to group them and put the biggest first


@dataclass(frozen=True)
class ChangeGroup:
    """Some of a hold's changes, decided together: how many, and of them how many deletes.

    By reason, `rule` is the rule's name, `NO_RULE` for changes no rule of their own holds, and `says`
    its text. By a field, `group` names it as a decision does and `says` is the value, None for one who may
    not see it.
    """

    rule: str | None
    group: str | None
    says: str | None = field(repr=False)
    changes: int
    deletes: int


def all_of(tx: Transaction, hold_id: UUID, held_whole: UUID | None) -> list[KeptChange]:
    """Every change the waiting hold would make, as they are kept; of the delivery `held_whole` when it is held as one."""
    if held_whole is not None:
        blocks = kept.of_whole_delivery(tx, held_whole)
        return [each for block in blocks for each in block.changes if each.role != "undeleted"]
    waiting = waiting_of(tx, hold_id, locked=False)
    changes = kept_of(tx, waiting)
    return [changes[each.id] for each in waiting if each.id in changes]


def name_of(change: KeptChange, field_name: str | None) -> str:
    """What names the change's group: its rule, `NO_RULE` for none; or with a field, the digest of its value."""
    return change.rule or NO_RULE if field_name is None else group_digest(group_value(change, field_name))


def grouped(changes: Sequence[KeptChange], field_name: str | None, *, may_see: bool) -> list[ChangeGroup]:
    """The changes by reason, or by `field_name`, the largest group first; values only when `may_see`."""
    groups: dict[str, list[KeptChange]] = {}
    for change in changes:
        groups.setdefault(name_of(change, field_name), []).append(change)
    found = [_group(name, each, field_name, may_see=may_see) for name, each in groups.items()]
    return sorted(found, key=lambda group: -group.changes)


def _group(name: str, changes: list[KeptChange], field_name: str | None, *, may_see: bool) -> ChangeGroup:
    """The group of this name."""
    deletes = sum(each.op == "delete" for each in changes)
    if field_name is None:
        return ChangeGroup(name, None, changes[0].line, len(changes), deletes)
    says = value_text(group_value(changes[0], field_name)) if may_see else None
    return ChangeGroup(None, Group(field_name, name).text, says, len(changes), deletes)


@dataclass(frozen=True)
class _Counted:
    """How many of a hold's changes a rule holds."""

    rule: str | None
    changes: int
    deletes: int


_BY_RULE = """
    SELECT rule, count(*) AS changes, count(*) FILTER (WHERE change_kind = 'delete') AS deletes
    FROM fcon.waiting_record WHERE tenant_id = %(tenant_id)s AND hold_id = %(hold_id)s AND state = 'waiting'
    GROUP BY rule ORDER BY changes DESC, rule
"""


def counted_by_reason(tx: Transaction, hold_id: UUID) -> list[ChangeGroup]:
    """The groups by reason of a hold of records too big to read, by the rules' names alone."""
    found = tx.fetch_all(_Counted, _BY_RULE, {"hold_id": hold_id})
    return [ChangeGroup(row.rule or NO_RULE, None, None, row.changes, row.deletes) for row in found]


def groups_of(  # noqa: PLR0913  # the hold, what it holds, how to group it, and the caller's right
    tx: Transaction, hold_id: UUID, held_whole: UUID | None, by: By, grouped_by: str | None, *, may_see: bool
) -> list[ChangeGroup] | None:
    """The waiting hold's groups, for a command; None when it can't be grouped so.

    By a field only on a route that groups by one; a hold too big to read is grouped by reason alone,
    and a delivery held as one not at all.
    """
    if by == "field" and grouped_by is None:
        return None
    if totals_of(tx, hold_id, held_whole).changes <= MOST_READ:
        field_name = grouped_by if by == "field" else None
        return grouped(all_of(tx, hold_id, held_whole), field_name, may_see=may_see)
    return counted_by_reason(tx, hold_id) if by == "reason" and held_whole is None else None
