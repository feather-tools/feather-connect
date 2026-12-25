"""The holds a page at a time, for the dashboard: those that wait first, oldest on top, then those decided (approvals).

Each line says why the hold waits, by its rules' names and the mass delete's count, and how many changes
it holds, so an approver sees what to look at first; none of it is a record's value. The list goes on
from a key, which says whether it is among the waiting holds, listed oldest first, or the decided
ones, newest first (convention 14). `fcon holds` and the API still give every hold (`holds.list_holds`).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fcon_sdk.core.gate_judging import MASS_DELETE
from fcon_server.dashboard.paging import Key, parse_key
from fcon_server.delivery.holds import HOLDS, HoldShown, Listed, shown_of
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.names import names_of
from fcon_server.users.rights import Caller, require_hold_approver

PAGE = 25
STATES = ("waiting", "approved", "rejected", "withdrawn")  # each a hold can be in, by its table's CHECK
_WAITING, _DECIDED = "waiting", "decided"
NO_RULE = "every change waits for a person"  # why a change waits that no rule of its own holds


@dataclass(frozen=True)
class HoldsFilter:
    """What the list is narrowed to: a route, by its full name, and a state; None for any."""

    route: str | None = None
    state: str | None = None


@dataclass(frozen=True)
class HoldKey:
    """Where a page ends: its last hold's key, and whether that one waits."""

    is_waiting: bool
    key: Key

    @property
    def text(self) -> str:
        """The key as it goes in an address; `hold_key` reads it back."""
        return f"{_WAITING if self.is_waiting else _DECIDED}~{self.key.text()}"


def hold_key(text: str | None) -> HoldKey | None:
    """The key `HoldKey.text` wrote, or None for none or one that does not read back."""
    part, _, rest = (text or "").partition("~")
    key = parse_key(rest)
    return None if key is None or part not in (_WAITING, _DECIDED) else HoldKey(part == _WAITING, key)


@dataclass(frozen=True)
class HoldLine:
    """A hold as the list shows it: why it waits, or waited, how many changes it holds or held, and since when.

    A decided one of a whole delivery held what its decision covered. `decided_by` is the name a page shows who decided it by. `is_route_in_code` says whether its route has a page.
    """

    hold: HoldShown
    why: tuple[str, ...]
    changes: int
    held_at: datetime
    decided_at: datetime | None
    decided_by: str | None = None
    is_route_in_code: bool = True


@dataclass(frozen=True)
class HoldsPage:
    """A page of holds, where the next one starts, how many wait in all, and the routes that have one."""

    holds: tuple[HoldLine, ...]
    next: HoldKey | None
    waiting: int
    routes: tuple[str, ...]


_NARROWED = HOLDS + " AND (%(route)s::text IS NULL OR e.name = %(route)s)"
_WAITING_PAGE = (
    _NARROWED
    + """ AND h.state = 'waiting'
        AND (%(at)s::timestamptz IS NULL OR (h.created_at, h.id) > (%(at)s, %(id)s))
    ORDER BY h.created_at, h.id LIMIT %(limit)s
"""
)
_DECIDED_PAGE = (
    _NARROWED
    + """ AND h.state <> 'waiting' AND (%(state)s::text IS NULL OR h.state = %(state)s)
        AND (%(at)s::timestamptz IS NULL OR (h.created_at, h.id) < (%(at)s, %(id)s))
    ORDER BY h.created_at DESC, h.id DESC LIMIT %(limit)s
"""
)


@dataclass(frozen=True)
class _Said:
    """Why a hold waits, as its rows say, and how much it holds."""

    id: UUID
    decided_by: str | None
    decided_at: datetime | None
    whole_why: str | None
    mass_delete: str | None
    rules: list[str | None] | None
    changes: int


# What still waits of a waiting hold; of a decided one, the rules of all it held and how much that was.
_SAID = """
    SELECT h.id, h.decided_by, h.decided_at,
        CASE WHEN h.kind = 'delivery' THEN d.verdict ->> 'why' END AS whole_why,
        d.verdict ->> 'mass_delete' AS mass_delete,
        (SELECT array_agg(DISTINCT w.rule ORDER BY w.rule) FROM fcon.waiting_record w
            WHERE w.tenant_id = %(tenant_id)s AND w.hold_id = h.id
                AND (h.state <> 'waiting' OR w.state = 'waiting')) AS rules,
        CASE WHEN h.state <> 'waiting' AND h.kind = 'delivery'
                THEN coalesce((h.decided_totals ->> 'changes')::integer, 0)
            WHEN h.kind = 'delivery' THEN (
                SELECT coalesce(sum(k.new_count + k.update_count + k.delete_count), 0) FROM fcon.kept_change_block k
                WHERE k.tenant_id = %(tenant_id)s AND k.delivery_id = h.delivery_id AND NOT EXISTS (
                    SELECT FROM fcon.waiting_record w WHERE w.tenant_id = %(tenant_id)s AND w.kept_block_id = k.id))
            ELSE (SELECT count(*) FROM fcon.waiting_record w
                WHERE w.tenant_id = %(tenant_id)s AND w.hold_id = h.id
                    AND (h.state <> 'waiting' OR w.state = 'waiting'))
        END::integer AS changes
    FROM fcon.hold h
    LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = h.delivery_id
    WHERE h.tenant_id = %(tenant_id)s AND h.id = ANY(%(ids)s)
"""


@dataclass(frozen=True)
class _Count:
    """How many rows there are."""

    count: int


@dataclass(frozen=True)
class _Name:
    """A route's full name."""

    name: str


_HOW_MANY_WAIT = "SELECT count(*) AS count FROM fcon.hold WHERE tenant_id = %(tenant_id)s AND state = 'waiting'"
_ROUTES = """
    SELECT e.name FROM fcon.catalog_entry e WHERE e.tenant_id = %(tenant_id)s
        AND EXISTS (SELECT FROM fcon.hold h WHERE h.tenant_id = %(tenant_id)s AND h.route_id = e.id)
    ORDER BY e.name
"""


def holds_page(store: Store, caller: Caller, narrowed: HoldsFilter, after: HoldKey | None = None) -> HoldsPage:
    """The page of holds after `after` (else the first), narrowed as asked; for an approver (`require_hold_approver`)."""
    require_hold_approver(store, caller)
    with store.transaction(caller.context) as tx:
        found = _page(tx, narrowed, after)
        shown = shown_of(tx, found[:PAGE], may_see=caller.may_see_personal_data)
        said = {row.id: row for row in tx.fetch_all(_Said, _SAID, {"ids": [row.id for row in found[:PAGE]]})}
        people = names_of(tx, {row.decided_by for row in said.values() if row.decided_by is not None})
        waiting = tx.fetch_one(_Count, _HOW_MANY_WAIT)
        routes = tuple(row.name for row in tx.fetch_all(_Name, _ROUTES))
    lines = tuple(_line(hold, row, said[hold.id], people) for hold, row in zip(shown, found, strict=False))
    last = found[PAGE - 1] if len(found) > PAGE else None
    following = None if last is None else HoldKey(last.state == "waiting", Key(last.created_at, last.id))
    return HoldsPage(lines, following, 0 if waiting is None else waiting.count, routes)


def _page(tx: Transaction, narrowed: HoldsFilter, after: HoldKey | None) -> list[Listed]:
    """A page's holds and one more: from the waiting ones while they last, then from the decided ones."""
    found: list[Listed] = []
    is_in_waiting = after is None or after.is_waiting
    asked = {"route": narrowed.route, "state": narrowed.state}
    if is_in_waiting and narrowed.state in (None, "waiting"):
        found = tx.fetch_all(Listed, _WAITING_PAGE, {**asked, **_from(after), "limit": PAGE + 1})
    if narrowed.state != "waiting" and len(found) <= PAGE:
        since = None if is_in_waiting else after
        found += tx.fetch_all(Listed, _DECIDED_PAGE, {**asked, **_from(since), "limit": PAGE + 1 - len(found)})
    return found


def _from(after: HoldKey | None) -> dict[str, object]:
    """The key's time and id, as the queries take them."""
    return {"at": None, "id": None} if after is None else {"at": after.key.at, "id": after.key.id}


def _line(hold: HoldShown, row: Listed, said: _Said, people: Mapping[str, str]) -> HoldLine:
    """A hold's line, who decided it by the name `people` gives."""
    if hold.kind == "delivery":
        why = () if said.whole_why is None else (said.whole_why,)
    else:
        why = tuple(_reason(rule, said.mass_delete) for rule in said.rules or [])
    decided_by = None if said.decided_by is None else people[said.decided_by]
    return HoldLine(hold, why, said.changes, row.created_at, said.decided_at, decided_by, row.is_route_in_code)


def _reason(rule: str | None, mass_delete: str | None) -> str:
    """Why a rule's changes wait: the mass delete's count, the rule's name, or that every change does."""
    if rule == MASS_DELETE and mass_delete is not None:
        return mass_delete
    return NO_RULE if rule is None else rule
