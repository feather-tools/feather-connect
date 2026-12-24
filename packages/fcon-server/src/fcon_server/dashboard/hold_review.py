"""One hold as its page shows it to an approver: what would happen, in groups, the biggest change first (approvals).

A hold of up to `hold_groups.MOST_READ` changes is read whole, so that it can be grouped, narrowed to a
group and sorted by how far the fields that matter moved; a bigger one is shown as it is kept. Each
change on the page is put beside its source's record. For an approver who may not see personal data
nothing holds a value, and the order is the one kept, since the biggest first would tell how big.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal
from uuid import UUID

from fcon_sdk.review import Review
from fcon_server.delivery import deciding, hold_changes, verdicts
from fcon_server.delivery.deciding import NoSuchHoldError
from fcon_server.delivery.hold_changes import Totals, kept_page, place_of, totals_of, unkept_of
from fcon_server.delivery.hold_groups import MOST_READ, ChangeGroup, Kept, all_of, counted_by_reason, grouped, of_group
from fcon_server.delivery.holds import HOLDS, HoldShown, Listed, following_of, shown_of
from fcon_server.delivery.kept import KeptChange
from fcon_server.delivery.parts import group_field
from fcon_server.delivery.seen import Missing, SeenChange, biggest_move, hidden, seen
from fcon_server.delivery.sources import SliceOf, review_of, sources_of
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, require_hold_approver

type By = Literal["reason", "field", "record"]
BYS: tuple[By, ...] = ("reason", "field", "record")
type Order = Literal["biggest first", "as kept", "too many"]
"""How the changes are ordered: the biggest first; as kept, for one who may not see values; or as kept, being too many."""

MOST_GROUPS = 100
SAMPLE = 10  # deleted records named at the top of a mass delete


@dataclass(frozen=True)
class Asked:
    """How a hold's page is asked for: grouped by what, narrowed to which group, and from where."""

    by: By = "reason"
    only: str | None = None
    start: str = ""


@dataclass(frozen=True)
class DecidedInAll:
    """How many changes the decisions of a hold of records approved, and how many they rejected."""

    approved: int
    rejected: int


@dataclass(frozen=True)
class HoldReview:
    """A hold's page: what it is of, how much of its delivery went, its groups and a page of its changes.

    `shown` is how many changes the page is of, `asked.only` narrowed; `previous` and `next` are where the
    pages beside it start. `grouped_by` is the route's group field, None when it has none.
    `may_delete_unseen` marks a delivery held as one whose deletes could not be counted; `gone` names a
    few of the records a mass delete would delete. `unkept` is how many of its changes were not kept, so
    can't be shown; None for a whole delivery kept nothing of. Once decided it has no changes, `totals`
    are those of its last decision, and `decided` what all its decisions came to, None when not known.
    """

    hold: HoldShown
    delivery_id: UUID | None
    held_at: datetime
    decided_at: datetime | None
    went: int
    totals: Totals
    asked: Asked = Asked()
    grouped_by: str | None = None
    groups: tuple[ChangeGroup, ...] = ()
    more_groups: int = 0
    order: Order = "as kept"
    changes: tuple[SeenChange, ...] = ()
    shown: int = 0
    previous: str | None = None
    next: str | None = None
    whole_why: str | None = None
    mass_delete: str | None = None
    may_delete_unseen: bool = False
    gone: tuple[SeenChange, ...] = ()
    behind: int = 0
    sees_values: bool = True
    unkept: int | None = 0
    decided: DecidedInAll | None = None
    is_route_in_code: bool = True


@dataclass(frozen=True)
class _Facts:
    """What the hold's own rows add to its line in the list."""

    decided_at: datetime | None
    decided_totals: dict[str, int] | None
    partition_id: UUID | None
    went: int


_FACTS = """
    SELECT h.decided_at, h.decided_totals, d.partition_id, coalesce(d.applied + d.already_current, 0)::integer AS went
    FROM fcon.hold h LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = h.delivery_id
    WHERE h.tenant_id = %(tenant_id)s AND h.id = %(id)s
"""


def review_hold(store: Store, caller: Caller, hold_id: UUID, asked: Asked) -> HoldReview:
    """The hold's page as it is asked for; for an approver, with values only for one who may see personal data.

    Raises `NotAllowedError` or `GrantMissingError` (audited), and `NoSuchHoldError`, for another tenant's too.
    """
    require_hold_approver(store, caller)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_one(Listed, HOLDS + " AND h.id = %(id)s", {"id": hold_id})
        facts = tx.fetch_one(_Facts, _FACTS, {"id": hold_id})
        if found is None or facts is None:
            raise NoSuchHoldError(f"no hold {hold_id}")
        [shown] = shown_of(tx, [found], may_see=caller.may_see_personal_data)
        base = HoldReview(
            shown, found.delivery_id, found.created_at, facts.decided_at, facts.went, _decided(facts.decided_totals)
        )
        base = replace(base, is_route_in_code=found.is_route_in_code)
        if found.state != "waiting":
            return replace(base, decided=_decided_in_all(tx, hold_id))
        return _waiting(tx, base, found, facts, asked, may_see=caller.may_see_personal_data)


def _decided(totals: dict[str, int] | None) -> Totals:
    """The totals of the hold's last decision, none for one before they were kept."""
    return Totals(0, 0, 0, 0) if totals is None else Totals(**totals)


@dataclass(frozen=True)
class _Outcomes:
    """How many of a hold's changes were approved, rejected, and in all."""

    approved: int
    rejected: int
    changes: int


# An approved change is released into a delivery, and says which even when that gave it back; a rejected one
# is set aside. One replaced by a newer change of its record may have been either, or decided by no one.
_OUTCOMES = """
    SELECT count(w.released_delivery_id) AS approved,
        count(*) FILTER (WHERE w.released_delivery_id IS NULL AND w.state = 'set_aside') AS rejected,
        count(*) AS changes
    FROM fcon.waiting_record w WHERE w.tenant_id = %(tenant_id)s AND w.hold_id = %(id)s
"""


def _decided_in_all(tx: Transaction, hold_id: UUID) -> DecidedInAll | None:
    """What the hold's decisions came to; None when it held no records, or what became of one is not known."""
    found = tx.fetch_one(_Outcomes, _OUTCOMES, {"id": hold_id})
    if found is None or not found.changes or found.approved + found.rejected < found.changes:
        return None
    return DecidedInAll(found.approved, found.rejected)


@dataclass(frozen=True)
class _Page:
    """The changes of a page, with the hold's groups and where the pages beside it start."""

    changes: Sequence[KeptChange]
    shown: int
    groups: Sequence[ChangeGroup]
    order: Order
    previous: str | None
    next: str | None
    gone: Sequence[KeptChange]


def _waiting(  # noqa: PLR0913  # the hold as read so far, what is asked of it, and the caller's right
    tx: Transaction, base: HoldReview, hold: Listed, facts: _Facts, asked: Asked, *, may_see: bool
) -> HoldReview:
    """The page of a hold that still waits."""
    held_whole = hold.delivery_id if hold.kind == "delivery" else None
    totals = totals_of(tx, hold.id, held_whole)
    grouped_by = group_field(tx, hold.route_id)
    if asked.by == "field" and grouped_by is None:
        asked = Asked()
    review = review_of(tx, hold.route_id)
    if totals.changes <= MOST_READ:
        page = _of_read(all_of(tx, hold.id, held_whole), asked, grouped_by, review, may_see=may_see)
    else:
        page = _of_big(tx, hold.id, held_whole, asked, totals)
    following = following_of(tx, hold)
    judged = None if hold.delivery_id is None else verdicts.kept_verdict(tx, hold.delivery_id)
    looked_at = [*page.changes, *page.gone]
    seen_changes = [hidden(each, following.by_key[each.key]) for each in looked_at]
    if may_see and facts.partition_id is not None:
        sources = sources_of(tx, SliceOf(hold.dataset_id, facts.partition_id), page.changes)
        sources += [Missing.NOT_THERE] * len(page.gone)  # named at the top, their fields are not shown there
        seen_changes = [
            seen(each, source, review, following.by_key[each.key])
            for each, source in zip(looked_at, sources, strict=True)
        ]
    return replace(
        base,
        totals=totals,
        asked=asked,
        grouped_by=grouped_by,
        groups=tuple(page.groups[:MOST_GROUPS]),
        more_groups=max(0, len(page.groups) - MOST_GROUPS),
        order=page.order,
        changes=tuple(seen_changes[: len(page.changes)]),
        shown=page.shown,
        previous=page.previous,
        next=page.next,
        whole_why=None if judged is None or held_whole is None else judged.verdict.why,
        mass_delete=None if judged is None else judged.verdict.mass_delete,
        may_delete_unseen=held_whole is not None and deciding.may_delete_unseen(tx, held_whole),
        gone=tuple(seen_changes[len(page.changes) :]),
        behind=following.count,
        sees_values=may_see,
        unkept=unkept_of(tx, hold.id, held_whole),
    )


def _of_read(kept: list[Kept], asked: Asked, grouped_by: str | None, review: Review | None, *, may_see: bool) -> _Page:
    """A page of a hold read whole: narrowed to the group asked for, the biggest change first for one who may see values."""
    field_name = grouped_by if asked.by == "field" else None
    groups = [] if asked.by == "record" else grouped(kept, field_name, may_see=may_see)
    is_narrowed = asked.only is not None and asked.by != "record"
    found = [each for _, each in (of_group(kept, field_name, asked.only or "") if is_narrowed else kept)]
    if may_see:
        found = sorted(found, key=lambda each: -biggest_move(each, review))
    size = hold_changes.HOLD_PAGE
    start = _index(asked.start, len(found))
    return _Page(
        found[start : start + size],
        len(found),
        groups,
        "biggest first" if may_see else "as kept",
        str(max(0, start - size)) if start else None,
        str(start + size) if start + size < len(found) else None,
        [each for _, each in kept if each.op == "delete"][:SAMPLE],
    )


def _index(text: str, count: int) -> int:
    """Where a page of a hold read whole starts; 0 for a text that says nowhere in it."""
    is_in_it = text.isascii() and text.isdigit() and len(text) <= len(str(MOST_READ)) and int(text) < count
    return int(text) if is_in_it else 0


def _of_big(tx: Transaction, hold_id: UUID, held_whole: UUID | None, asked: Asked, totals: Totals) -> _Page:
    """A page of a hold too big to read whole: as it is kept, with its groups by reason counted when it is of records."""
    page = kept_page(tx, hold_id, held_whole, place_of(asked.start))
    groups = counted_by_reason(tx, hold_id) if asked.by == "reason" and held_whole is None else []
    first = "" if asked.start else None
    gone = [each for each in page.changes if each.op == "delete"][:SAMPLE]
    return _Page(page.changes, totals.changes, groups, "too many", first, page.next, gone)
