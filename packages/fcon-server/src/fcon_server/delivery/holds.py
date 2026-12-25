"""Holds as an approver sees them: the list, and one with what it would change (design decisions 7 and 9, nine rounds).

Only a caller with the approver grant lists or looks at one (`require_hold_approver`). What waits is held
by `holding`, when the delivery is first tried (approval-gate, decision 3); what an approver then
decides of it is `deciding`'s.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

from fcon_server.catalog.known_settings import Kind, length_of, setting_named
from fcon_server.data.masking import SliceNames, slice_names
from fcon_server.delivery.deciding import NoSuchHoldError
from fcon_server.delivery.following import Following, behind_delivery, behind_records
from fcon_server.delivery.hold_changes import ChangeShown, Totals, changes_of, place_of, totals_of
from fcon_server.delivery.hold_facts import DecidedInAll, facts_of
from fcon_server.delivery.hold_groups import By, ChangeGroup, groups_of
from fcon_server.delivery.parts import group_field
from fcon_server.delivery.routes import dataset_of, route
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, require_hold_approver


@dataclass(frozen=True)
class HoldShown:
    """A hold as `fcon holds` lists it: its route, slice and version, state, who decided and why.

    Who decided is by name: a user's, or a token's and its user's ("ci of alice"). A decision names the
    `row_version` its approver read. `waiting_too_long` marks one nobody decided within its route's
    `hold-alert-after`; it waits all the same. `group` and `decided` are those of a hold of records
    (`hold_facts`): the group it is of, on a route approved by group, and what its decisions came to so far.
    """

    id: UUID
    kind: str
    route: str | None
    slice: str | None
    version: int | None
    state: str
    decided_by: str | None
    reason: str | None
    row_version: int
    waiting_too_long: bool
    group: str | None = field(default=None, repr=False)
    decided: DecidedInAll | None = None


@dataclass(frozen=True, kw_only=True)
class HoldWithChanges(HoldShown):
    """A hold as `fcon holds show` shows it: as in the list, what of it still waits, and how many later changes do behind it."""

    behind: int
    changes: list[ChangeShown]
    next: str | None = None  # where the next page of its changes starts; None on the last
    totals: Totals | None = None  # how much it holds, on every page; None once decided
    groups: list[ChangeGroup] | None = (
        None  # its changes in the groups asked for; None when not asked, or not grouped so
    )


@dataclass(frozen=True)
class Listed:
    """A hold as the list's query reads it."""

    id: UUID
    kind: str
    route: str | None
    dataset_id: UUID
    values: dict[str, Any] | None
    labels: dict[str, str] | None
    version: int | None
    state: str
    decided_by: str | None
    reason: str | None
    row_version: int
    created_at: datetime
    delivery_id: UUID | None
    route_id: UUID | None
    is_route_in_code: bool


# The tenant's holds as they are listed; `hold_list` reads a page of them by it too.
HOLDS: LiteralString = """
    SELECT h.id, h.kind, e.name AS route, h.dataset_id, p."values", p.labels, v.number AS version, h.state,
        CASE WHEN u.name IS NULL THEN h.decided_by
            WHEN t.name IS NULL THEN u.name ELSE t.name || ' of ' || u.name END AS decided_by, h.reason,
        h.row_version, h.created_at, h.delivery_id, h.route_id,
        coalesce(e.is_in_code, false) AS is_route_in_code
    FROM fcon.hold h
    LEFT JOIN fcon.api_token t ON t.tenant_id = %(tenant_id)s AND h.decided_by = 'token:' || t.id::text
    LEFT JOIN fcon.user u ON u.tenant_id = %(tenant_id)s
        AND (u.id = t.user_id OR h.decided_by = 'user:' || u.id::text)
    LEFT JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = h.route_id
    LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = h.delivery_id
    LEFT JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = d.partition_id
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id
    WHERE h.tenant_id = %(tenant_id)s
"""
_ALL = HOLDS + " ORDER BY h.state <> 'waiting', h.created_at, h.id"
_ONE = HOLDS + " AND h.id = %(id)s"


def list_holds(store: Store, caller: Caller) -> list[HoldShown]:
    """The tenant's holds, waiting ones first, oldest first; for an approver (`require_hold_approver`)."""
    require_hold_approver(store, caller)
    with store.transaction(caller.context) as tx:
        return shown_of(tx, tx.fetch_all(Listed, _ALL), may_see=caller.may_see_personal_data)


def shown_of(tx: Transaction, found: Sequence[Listed], *, may_see: bool) -> list[HoldShown]:
    """The holds read, each as it is shown: its slice by its business name, and marked when it waits too long.

    A part of the name taken from a personal field, and a group's value, are given only to a caller who `may_see`
    personal data.
    """
    names = {each: slice_names(tx, dataset_of(tx, each), may_see=may_see) for each in {row.dataset_id for row in found}}
    limits = {each: _alert_after(tx, each) for each in {row.route_id for row in found if row.state == "waiting"}}
    now = tx.now()
    facts = facts_of(tx, [row.id for row in found], may_see=may_see)
    shown = [_shown(row, names[row.dataset_id], _is_late(row, limits, now)) for row in found]
    return [replace(each, **vars(facts[each.id])) if each.id in facts else each for each in shown]


_ALERT_AFTER = "hold-alert-after"


def _alert_after(tx: Transaction, route_id: UUID | None) -> timedelta:
    """How long a hold of the route may wait before it is marked; the product's default for a route no longer in the code."""
    default = length_of(setting_named(Kind.ROUTE, _ALERT_AFTER).default)
    if route_id is None:
        return default
    try:
        return route(tx, route_id).length(_ALERT_AFTER)
    except LookupError:
        return default


def _is_late(row: Listed, limits: Mapping[UUID | None, timedelta], now: datetime) -> bool:
    """Whether the hold waits longer than its route's limit."""
    return row.state == "waiting" and now - row.created_at > limits[row.route_id]


def _shown(row: Listed, names: SliceNames, waiting_too_long: bool) -> HoldShown:
    """The hold as it is shown, its slice by its business name."""
    name = None if row.values is None else names.of(row.values, row.labels)
    decided = (row.state, row.decided_by, row.reason, row.row_version, waiting_too_long)
    return HoldShown(row.id, row.kind, row.route, name, row.version, *decided)


def one_hold(store: Store, caller: Caller, hold_id: UUID) -> HoldShown:
    """One hold as the list shows it; for an approver. Raises `NoSuchHoldError` for none, and for another tenant's."""
    require_hold_approver(store, caller)
    with store.transaction(caller.context) as tx:
        [shown] = shown_of(tx, [_read(tx, hold_id)], may_see=caller.may_see_personal_data)
    return shown


def _read(tx: Transaction, hold_id: UUID) -> Listed:
    """The hold as the list's query reads it; raises `NoSuchHoldError` for none."""
    found = tx.fetch_one(Listed, _ONE, {"id": hold_id})
    if found is None:
        raise NoSuchHoldError(f"no hold {hold_id}")
    return found


def show_hold(  # the hold, the page of it, and how it is grouped
    store: Store, caller: Caller, hold_id: UUID, start: str | None = None, by: By | None = None
) -> HoldWithChanges:
    """One hold with a page of what it would change, from `start`, a page's `next`, and its groups by `by`; for an approver.

    A decided one has nothing left to change.

    The records' values are shown only to one who may see personal data. Raises `NotAllowedError` or
    `GrantMissingError` (audited), and `NoSuchHoldError`, for another tenant's too.
    """
    require_hold_approver(store, caller)
    with store.transaction(caller.context) as tx:
        found = _read(tx, hold_id)
        may_see = caller.may_see_personal_data
        [shown] = shown_of(tx, [found], may_see=may_see)
        if found.state != "waiting":
            return HoldWithChanges(**vars(shown), behind=0, changes=[])
        held_whole = found.delivery_id if found.kind == "delivery" else None
        following = following_of(tx, found)
        page = changes_of(tx, hold_id, held_whole, following, place_of(start), may_see_personal_data=may_see)
        totals = totals_of(tx, hold_id, held_whole)
        grouped_by = group_field(tx, found.route_id)
        groups = None if by is None else groups_of(tx, hold_id, held_whole, by, grouped_by, may_see=may_see)
    listed, behind = vars(shown), following.count
    return HoldWithChanges(**listed, behind=behind, changes=page.changes, next=page.next, totals=totals, groups=groups)


def following_of(tx: Transaction, hold: Listed) -> Following:
    """What waits behind the hold."""
    if hold.kind == "delivery" and hold.delivery_id is not None:
        return behind_delivery(tx, hold.delivery_id)
    return Following(0, Counter()) if hold.route_id is None else behind_records(tx, hold.id, hold.route_id)
