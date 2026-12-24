"""Which of a hold's changes a decision is about: a rule's, a group's, some keys', deletes or the rest (dashboard-pages, 12).

`Part` is what an approver names, on a page, with `fcon holds` or through the API; `chosen` finds the
waiting changes it names, in the caller's transaction and among rows it locked, so what was shown is
never taken for what waits now. A group is named by where one of its changes is kept, never by its
value, which is a record's, nor by the digest the gate knows it by, from which a value with few
possible ones could be guessed (design decision 11).
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from fcon_sdk.core.gate_judging import group_digest
from fcon_sdk.core.gate_policy import BY_SLICE
from fcon_server.delivery import kept
from fcon_server.delivery.hold_changes import Place, place_of
from fcon_server.delivery.kept import ChangeKind, KeptChange
from fcon_server.delivery.releasing import Waiting
from fcon_server.delivery.routes import route
from fcon_server.store.transaction import Transaction

type Kind = Literal["changes", "deletes"]
"""What a decision tells apart: deletes, and every other change."""

CHANGES: frozenset[Kind] = frozenset({"changes"})
DELETES: frozenset[Kind] = frozenset({"deletes"})
BOTH = CHANGES | DELETES
NO_RULE = "-"  # names the changes that no rule of their own holds; no rule can be called so
_GROUP = re.compile(r"(?P<field>.+)=(?P<place>[0-9.a-f-]+)", re.DOTALL)


class NothingOfItWaitsError(LookupError):
    """No change of the part named, or of one of the named keys, waits in the hold."""


@dataclass(frozen=True)
class Group:
    """One group of a hold: the route's group field, and where one of the changes that share its value is kept."""

    field: str
    place: Place

    @property
    def text(self) -> str:
        """The group as a form, a command and the API name it, `<field>=<place>`; `group_of` reads it back."""
        return f"{self.field}={self.place.text}"


def group_of(text: str) -> Group | None:
    """The group `Group.text` wrote, or None for a text that names none."""
    found = _GROUP.fullmatch(text)
    if found is None:
        return None
    place = place_of(found["place"])
    return Group(found["field"], place) if place.text == found["place"] else None


@dataclass(frozen=True)
class Part:
    """Which changes of a hold of records are decided: those all of its names fit; of none, all that wait.

    `rule` is a rule's name, `NO_RULE` for what no rule of its own holds; `kinds` says whether deletes, the
    other changes or both are decided, None when it was not said.
    """

    rule: str | None = None
    keys: frozenset[str] = frozenset()
    group: Group | None = None
    kinds: frozenset[Kind] | None = None

    @property
    def is_all(self) -> bool:
        """Whether no rule, group or key is named, so that all of the hold is meant."""
        return self.rule is None and self.group is None and not self.keys


@dataclass(frozen=True, kw_only=True)
class Held(Waiting):
    """A change waiting in a hold of records: with the rule that holds it, and its row in the block that keeps it."""

    rule: str | None
    kept_row: int | None
    kept_number: int | None
    change_kind: ChangeKind | None

    @property
    def place(self) -> Place | None:
        """Where the change is kept; None for one held before changes were kept."""
        if self.kept_number is None or self.kept_block_id is None or self.kept_row is None:
            return None
        return Place(self.kept_number, self.kept_block_id, self.kept_row)


_WAITING_OF_HOLD = """
    SELECT w.id, w.route_id, d.id AS delivery_id, w.version_id, w.block_number, w.row_index, w.key, w.row_version,
        coalesce(v.commit_number, d.commit_number) AS commit_number, w.change_id, w.kept_block_id, w.rule, w.kept_row,
        k.block_number AS kept_number, w.change_kind
    FROM fcon.waiting_record w
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = w.version_id
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = coalesce(w.origin_delivery_id, w.delivery_id)
    LEFT JOIN fcon.kept_change_block k ON k.tenant_id = %(tenant_id)s AND k.id = w.kept_block_id
    WHERE w.tenant_id = %(tenant_id)s AND w.hold_id = %(hold_id)s AND w.state = 'waiting'
    ORDER BY w.id
"""


def waiting_of(tx: Transaction, hold_id: UUID, *, locked: bool) -> list[Held]:
    """Every change that still waits in the hold, in the order it was held; `locked` for a decision."""
    return tx.fetch_all(Held, _WAITING_OF_HOLD + (" FOR UPDATE OF w" if locked else ""), {"hold_id": hold_id})


def group_field(tx: Transaction, route_id: UUID | None) -> str | None:
    """The field the route groups by now; None when it groups by slice, or is no longer in the code."""
    if route_id is None:
        return None
    try:
        field = route(tx, route_id).policy.group
    except LookupError:
        return None
    return None if field == BY_SLICE else field


def group_value(change: KeptChange, field: str) -> object:
    """The value a kept change is grouped by: what it would send, else what the destination has, as the gate groups it."""
    return {**(change.current or {}), **(change.record or {})}.get(field)


@dataclass(frozen=True)
class Chosen:
    """The changes a part names, and which of them, by row id, are deletes."""

    records: list[Held]
    deletes: frozenset[UUID]


def chosen(tx: Transaction, waiting: Sequence[Held], part: Part, route_id: UUID | None) -> Chosen:
    """The waiting changes the part names; raises `NothingOfItWaitsError` when it, or one of its keys, has none."""
    found = [each for each in waiting if part.rule in (None, each.rule or NO_RULE)]
    if part.rule is not None and not found:
        raise NothingOfItWaitsError(f"nothing in the hold waits because of the rule {part.rule}")
    if part.group is not None:
        found = _of_group(tx, waiting, found, part.group, route_id)
    missing = part.keys - {each.key for each in found}
    if missing:
        raise NothingOfItWaitsError(f"no change of these waits in it: {', '.join(sorted(missing))}")
    found = [each for each in found if not part.keys or each.key in part.keys]
    return _of_kinds(found, _deletes_of(tx, found), part.kinds)


def _of_kinds(found: list[Held], deletes: frozenset[UUID], kinds: frozenset[Kind] | None) -> Chosen:
    """Those of the changes that are of the kinds named."""
    if kinds is None or kinds == BOTH:
        return Chosen(found, deletes)
    named = [each for each in found if (each.id in deletes) == ("deletes" in kinds)]
    if not named:
        raise NothingOfItWaitsError(f"no {' or '.join(sorted(kinds))} of it wait in the hold")
    return Chosen(named, deletes & {each.id for each in named})


def _of_group(
    tx: Transaction, waiting: Sequence[Held], found: list[Held], group: Group, route_id: UUID | None
) -> list[Held]:
    """Those of `found` that share the value of the change the group is named by, which must wait in the hold too.

    None do when the route no longer groups by its field, so no other field's values can be compared by naming one.
    """
    named = next((each for each in waiting if each.place == group.place), None)
    if named is not None and group.field == group_field(tx, route_id):
        changes = {each: digest_of(change, group.field) for each, change in kept_of(tx, [*found, named]).items()}
        found = [each for each in found if each.id in changes and changes[each.id] == changes.get(named.id)]
        if found:
            return found
    raise NothingOfItWaitsError(f"nothing in the hold waits of this group by {group.field}")


def digest_of(change: KeptChange, field: str) -> str:
    """The digest the gate knows the kept change's group by: two of one group have the same."""
    return group_digest(group_value(change, field))


def _deletes_of(tx: Transaction, found: Sequence[Held]) -> frozenset[UUID]:
    """Which of the waiting changes delete their record: as counted when they were held, else as they are kept."""
    counted = {each.id for each in found if each.change_kind == "delete"}
    changes = kept_of(tx, [each for each in found if each.change_kind is None])
    return frozenset(counted | {each for each, change in changes.items() if change.op == "delete"})


def kept_of(tx: Transaction, found: Sequence[Held]) -> dict[UUID, KeptChange]:
    """What is kept of each of the waiting changes, by the row's id."""
    places = {each.id: place for each in found if (place := each.place) is not None}
    blocks = kept.read(tx, {place.kept_block_id for place in places.values()}) if places else {}
    return {each: blocks[place.kept_block_id][place.row] for each, place in places.items()}
