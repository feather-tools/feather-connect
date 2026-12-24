"""What the Holds pages print: the list, a hold with its groups and changes, and the page that says what a decision will do.

Each function takes what the services gave and makes a frozen dataclass of texts and addresses, so the
templates only print. A hold's changes are named in a form by a rule, a group's place or their keys,
never by a value, so no address or form holds one (dashboard-pages, design decisions 11 and 12).
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import quote
from uuid import UUID

from fcon_sdk.core.gate_judging import EVERY_DELIVERY
from fcon_server.change_views import Badge, ChangeLine, change_line
from fcon_server.dashboard.hold_list import STATES, HoldLine, HoldsFilter, HoldsPage
from fcon_server.dashboard.hold_review import By, HoldReview
from fcon_server.delivery.deciding import Covered
from fcon_server.delivery.hold_changes import Totals
from fcon_server.delivery.hold_groups import MOST_READ, ChangeGroup
from fcon_server.delivery.holds import HoldShown
from fcon_server.delivery.parts import NO_RULE, Part
from fcon_server.run_views import (
    DELIVERIES_PATH,
    HOLDS_PATH,
    ROUTES_PATH,
    Choice,
    Fields,
    Link,
    MenuItem,
    Shell,
    Who,
    address,
    lasted,
    shell,
    when,
)
from fcon_server.users.rights import Action

ROUTE_FIELD, STATE_FIELD, AFTER_FIELD = "route", "state", "after"
BY_FIELD, ONLY_FIELD, FROM_FIELD = "by", "only", "from"
RULE_FIELD, GROUP_FIELD, KEY_FIELD, KINDS_FIELD = "rule", "group", "key", "kinds"
VERSION_FIELD, DECISION_FIELD, WHAT_FIELD = "version", "decision", "what"
APPROVE, REJECT = "approve", "reject"
SELECTED = "selected"
NAMES_SHOWN = 10
DONE_FIELD = "done"
_DONE = {APPROVE: "Approved", REJECT: "Rejected"}
NOT_KEPT = "{} would do was not kept when it was held, so it can't be shown here; it can still be decided."
EVERY_CHANGE = "Every change waits for a person"
WITH_THE_DELIVERY = "Waits with the rest of its delivery"
_STATES = {  # each state's name, and its badge's style
    "waiting": ("Waiting", "level-warning"),
    "approved": ("Approved", "state-succeeded"),
    "rejected": ("Rejected", "state-failed"),
    "withdrawn": ("Withdrawn", ""),
}
_IN_PARTS = ("Decided in parts", "")  # some of it approved, some rejected


def hold_path(hold_id: UUID) -> str:
    """A hold's page."""
    return f"{HOLDS_PATH}/{hold_id}"


def _count(number: int, one: str, many: str | None = None) -> str:
    """A number of things, as `1 change` or `2,000 changes`."""
    return f"{number:,} {one if number == 1 else many or f'{one}s'}"


def _of_slice(hold: HoldShown, unsplit: str = "The whole dataset") -> str:
    """The hold's slice, and its group where it is of one: two holds of one slice are told apart by it."""
    slice_ = hold.slice or unsplit
    return slice_ if hold.group is None else f"{slice_}, {hold.group}"


def _route_link(who: Who, route: str | None, *, is_in_code: bool) -> Link | None:
    """The route's page, for one who may see it; a route no longer in the code has none."""
    if route is None or not is_in_code or not who.may(Action.SEE_DELIVERIES):
        return None
    return Link(route, f"{ROUTES_PATH}/{quote(route, safe='')}")


# -- the list ----------------------------------------------------------------------


@dataclass(frozen=True)
class HoldRow:
    """A hold as a table row shows it."""

    href: str
    slice: str = field(repr=False)
    route: str
    route_href: str | None
    why: str
    changes: str
    since: str
    waited: str | None
    badges: tuple[Badge, ...]
    decided: str | None


@dataclass(frozen=True)
class HoldsView:
    """The holds: the filter, a page of them, and the links to the next page and back to the first."""

    shell: Shell
    summary: str
    routes: tuple[Choice, ...]
    states: tuple[Choice, ...]
    holds: tuple[HoldRow, ...]
    more: Link | None
    first: Link | None
    empty: str = "No hold matches."


def _why(line: HoldLine) -> str:
    """Why a hold waits, as one text."""
    return "; ".join(line.why)


def _decided(hold: HoldShown, decided_at: datetime | None) -> str | None:
    """Who decided the hold last and when; when alone for a withdrawn one, which nobody did; None while it waits."""
    if decided_at is None:
        return None
    if hold.state == "withdrawn":
        return when(decided_at)
    return f"by {hold.decided_by}, {when(decided_at)}"


def _in_parts(hold: HoldShown) -> str | None:
    """How much was approved and rejected of a hold that ended decided in parts; None for any other."""
    in_all = hold.decided
    if hold.state not in ("approved", "rejected") or in_all is None or not in_all.is_in_parts:
        return None
    return f"{_count(in_all.approved, 'change')} approved, {in_all.rejected:,} rejected"


def _hold_row(who: Who, line: HoldLine, now: datetime) -> HoldRow:
    """A hold's row."""
    hold = line.hold
    in_parts, decided = _in_parts(hold), _decided(hold, line.decided_at)
    badges = [Badge(*(_STATES[hold.state] if in_parts is None else _IN_PARTS))]
    if hold.waiting_too_long:
        badges.append(Badge("Waiting too long", "level-error"))
    route = _route_link(who, hold.route, is_in_code=line.is_route_in_code)
    return HoldRow(
        href=hold_path(hold.id),
        slice=_of_slice(hold),
        route=hold.route or "",
        route_href=None if route is None else route.href,
        why=_why(line),
        changes=f"{line.changes:,}",
        since=when(line.held_at),
        waited=lasted(now - line.held_at) if line.decided_at is None else None,
        badges=tuple(badges),
        decided=decided if in_parts is None else f"{in_parts}, the last {decided}",
    )


def holds_view(who: Who, page: HoldsPage, now: datetime, narrowed: HoldsFilter, after: str) -> HoldsView:
    """The Holds page, narrowed as asked, at the page after the key `after` (empty for the first)."""
    fields: Fields = ((ROUTE_FIELD, narrowed.route or ""), (STATE_FIELD, narrowed.state or ""))
    more = None if page.next is None else address(HOLDS_PATH, (*fields, (AFTER_FIELD, page.next.text)))
    return HoldsView(
        shell=shell(who, current=HOLDS_PATH, heading="Holds", path=HOLDS_PATH, fields=(*fields, (AFTER_FIELD, after))),
        summary="No hold waits." if not page.waiting else f"{_count(page.waiting, 'hold waits', 'holds wait')}.",
        routes=(
            Choice("", "Any route", narrowed.route is None),
            *(Choice(name, name, name == narrowed.route) for name in page.routes),
        ),
        states=(
            Choice("", "Any state", narrowed.state is None),
            *(Choice(state, _STATES[state][0], state == narrowed.state) for state in STATES),
        ),
        holds=tuple(_hold_row(who, line, now) for line in page.holds),
        more=None if more is None else Link("More holds", more),
        first=Link("First holds", address(HOLDS_PATH, fields)) if after else None,
    )


# -- a hold --------------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    """The two buttons that ask what deciding a part of the hold would do: where they post, and the part they name.

    `about` is the part, said after each button's word to a screen reader.
    """

    action: str
    version: int
    fields: Fields
    about: str
    approve: str = "Approve"
    reject: str = "Reject"


@dataclass(frozen=True)
class GroupLine:
    """A group of the hold's changes, how many it has, and its own Approve and Reject: None in a hold decided whole."""

    name: str = field(repr=False)
    says: str | None
    href: str
    changes: str
    deletes: str
    is_shown: bool
    decision: Decision | None


@dataclass(frozen=True)
class ChangeRow:
    """A change in the hold's list: its line, the key its tick box names, and whether it has buttons of its own."""

    line: ChangeLine
    select: str | None
    decides: bool


@dataclass(frozen=True)
class HoldView:
    """A hold: what would happen, its groups and a page of its changes, each with what may be decided of it.

    `selection` is the form around the changes, None for a hold decided whole or decided already.
    """

    shell: Shell
    opening: str
    went: str | None
    before: str | None
    route: Link | None
    facts: tuple[tuple[str, str], ...]
    delivery: Link | None
    badges: tuple[Badge, ...]
    notes: tuple[str, ...]
    mass_delete: str | None
    gone: tuple[str, ...]
    decided: str | None
    reason: str | None
    decision: Decision | None
    bys: tuple[MenuItem, ...]
    groups_caption: str
    groups: tuple[GroupLine, ...]
    more_groups: str | None
    narrowed: str | None
    everything: Link | None
    changes: tuple[ChangeRow, ...]
    changes_heading: str
    selection: Decision | None
    previous: Link | None
    next: Link | None
    notice: str | None
    alert: str | None


def _kinds(totals: Totals) -> str:
    """How many of the changes are new, updates and deletes."""
    each = [
        f"{totals.new:,} new" if totals.new else "",
        _count(totals.updates, "update") if totals.updates else "",
        _count(totals.deletes, "delete") if totals.deletes else "",
    ]
    return ", ".join(text for text in each if text)


def _opening(review: HoldReview) -> str:
    """How many changes wait, and where they go; or what was decided."""
    hold, totals = review.hold, review.totals
    if hold.state != "waiting":
        return f"{_was_decided(review)}."
    if not totals.changes and review.unkept != 0:
        waits = "The delivery waits" if review.unkept is None else _count(review.unkept, "change waits", "changes wait")
        return f"{waits} to go to {hold.route}."
    waits = _count(totals.changes, "change waits", "changes wait")
    whole = ", all together as one delivery" if hold.kind == "delivery" else ""
    return f"{waits} to go to {hold.route}{whole}."


def _was_decided(review: HoldReview) -> str:
    """How the hold ended: how much was approved and rejected in all where it is known, else by the last decision."""
    name, in_all, last = _STATES[review.hold.state][0], review.hold.decided, review.totals.changes
    if review.hold.state == "withdrawn":
        return f"{name}: nobody decided it"
    if in_all is None:
        in_parts = "" if review.hold.kind == "delivery" else " by its last decision"
        return f"{name}: {_count(last, 'change')}{in_parts}" if last else name
    if (in_parts := _in_parts(review.hold)) is not None:
        return f"{_IN_PARTS[0]}: {in_parts}"
    return f"{name}: {_count(in_all.approved + in_all.rejected, 'change')}"


def _went(review: HoldReview) -> str | None:
    """How many others of the delivery already went; None once the hold is decided."""
    if review.hold.state != "waiting":
        return None
    if not review.went:
        return "Nothing else of the delivery has gone."
    return f"{_count(review.went, 'other')} of the delivery already went."


def _before(review: HoldReview) -> str | None:
    """How much of a hold that still waits was approved and rejected already; None when nothing was."""
    in_all = review.hold.decided
    if review.hold.state != "waiting" or in_all is None or not in_all.approved + in_all.rejected:
        return None
    said = [_count(in_all.approved, "change was approved", "changes were approved")] if in_all.approved else []
    if in_all.rejected:
        said.append(f"{in_all.rejected:,} {'was' if in_all.rejected == 1 else 'were'} rejected")
    return f"Of this hold, {' and '.join(said)} before."


def _notice(review: HoldReview, done: str) -> str | None:
    """What the decision just made of a part of the hold did; None after any other."""
    if done not in _DONE or review.hold.state != "waiting" or review.last is None:
        return None
    waits = _count(review.totals.changes, "change still waits", "changes still wait")
    return f"{_DONE[done]} {_count(review.last.changes, 'change')} of the hold: {_kinds(review.last)}. {waits}."


def _notes(review: HoldReview) -> tuple[str, ...]:
    """What else an approver should know of the page before deciding."""
    notes: list[str] = []
    if review.whole_why is not None and review.whole_why != review.mass_delete:
        notes.append(f"The delivery waits as a whole: {review.whole_why}.")
    if review.unkept is None:
        notes.append(NOT_KEPT.format("What the delivery"))
    elif review.unkept:
        notes.append(NOT_KEPT.format(f"What {_count(review.unkept, 'change')}"))
    if review.behind:
        notes.append(f"{_count(review.behind, 'later change waits', 'later changes wait')} behind it.")
    if review.order == "too many":
        notes.append(
            f"More than {MOST_READ:,} changes wait, so they are shown in the order they are kept, not the biggest first."
        )
    if review.hold.state == "waiting" and not review.sees_values:
        notes.append("You may not see personal data, so no value is shown: an administrator gives that right.")
    return tuple(notes)


def _facts(review: HoldReview, now: datetime) -> tuple[tuple[str, str], ...]:
    """The hold's facts under its opening sentence."""
    hold = review.hold
    facts = [("Slice", hold.slice or "The whole dataset")]
    if hold.group is not None:
        facts.append(("Group", hold.group))
    facts.append(("Held at", when(review.held_at)))
    if review.decided_at is None:
        facts.append(("Waiting for", lasted(now - review.held_at)))
    if hold.version is not None:
        facts.append(("Version", str(hold.version)))
    in_all = hold.decided
    is_all_of_it = (
        hold.state == "waiting" or in_all is None or in_all.approved + in_all.rejected == review.totals.changes
    )
    if (kinds := _kinds(review.totals)) and is_all_of_it:
        facts.append(("Changes", kinds))
    return tuple(facts)


_BY_NAMES: dict[By, str] = {"reason": "By reason", "field": "By {}", "record": "By record"}


def _bys(review: HoldReview) -> tuple[MenuItem, ...]:
    """The links that group the changes otherwise; by a field only where the route has one."""
    path = hold_path(review.hold.id)
    return tuple(
        MenuItem(name.format(review.grouped_by), address(path, ((BY_FIELD, by),)), by == review.asked.by)
        for by, name in _BY_NAMES.items()
        if by != "field" or review.grouped_by is not None
    )


def _group_name(
    group: ChangeGroup, number: int, grouped_by: str | None, unruled: str = EVERY_CHANGE
) -> tuple[str, str | None]:
    """What a group is called, and its rule's text; a value nobody may see here is only numbered.

    `unruled` is why changes wait that no rule of their own holds.
    """
    if group.group is None:
        return (unruled, None) if group.rule in (None, NO_RULE) else (group.rule, group.says)
    return (group.says, None) if group.says is not None else (f"{grouped_by} {number}", None)


def _group_line(review: HoldReview, group: ChangeGroup, number: int) -> GroupLine:
    """A group's row."""
    waits_with_it = review.hold.kind == "delivery" and review.whole_why != EVERY_DELIVERY
    name, says = _group_name(group, number, review.grouped_by, WITH_THE_DELIVERY if waits_with_it else EVERY_CHANGE)
    if group.group is None:
        only = group.rule or NO_RULE
        part = ((RULE_FIELD, only),)
    else:
        only, part = group.group.rpartition("=")[2], ((GROUP_FIELD, group.group),)
    asked = ((BY_FIELD, review.asked.by), (ONLY_FIELD, only))
    return GroupLine(
        name=name,
        says=says,
        href=address(hold_path(review.hold.id), asked),
        changes=f"{group.changes:,}",
        deletes=f"{group.deletes:,}" if group.deletes else "",
        is_shown=review.asked.only == only,
        decision=None if review.hold.kind == "delivery" else _decision(review, part, name),
    )


def _decision(review: HoldReview, part: Fields, about: str) -> Decision:
    """The two buttons that decide the part."""
    fields = (*part, (BY_FIELD, review.asked.by))
    return Decision(f"{hold_path(review.hold.id)}/confirm", review.hold.row_version, fields, about)


def _name(line: ChangeLine) -> str:
    """A record as a list names it: by its title and key, or by its key."""
    return line.title if line.key is None else f"{line.title} ({line.key})"


def _pages(review: HoldReview) -> tuple[Link | None, Link | None]:
    """The links to the changes before and after those shown."""
    kept = ((BY_FIELD, review.asked.by), (ONLY_FIELD, review.asked.only or ""))
    path = hold_path(review.hold.id)
    before = None if review.previous is None else address(path, (*kept, (FROM_FIELD, review.previous)))
    after = None if review.next is None else address(path, (*kept, (FROM_FIELD, review.next)))
    first = "First changes" if review.order == "too many" else "Previous changes"
    return None if before is None else Link(first, before), None if after is None else Link("Next changes", after)


def _heading(review: HoldReview) -> str:
    """What the list of changes is called: how many are on the page, and in what order."""
    order = ", the biggest first" if review.order == "biggest first" else ""
    if len(review.changes) == review.shown:
        return f"{_count(review.shown, 'change')}{order if review.shown > 1 else ''}"
    return f"{len(review.changes):,} of {_count(review.shown, 'change')}{order}"


def hold_view(who: Who, review: HoldReview, now: datetime, alert: str | None = None, done: str = "") -> HoldView:
    """A hold's page, with a refused decision's text if any, or what was `done` to a part of it just before."""
    hold, asked = review.hold, review.asked
    is_in_parts = hold.state == "waiting" and hold.kind != "delivery"
    lines = [change_line(each) for each in review.changes]
    groups = tuple(_group_line(review, group, number) for number, group in enumerate(review.groups, 1))
    fields: Fields = ((BY_FIELD, asked.by), (ONLY_FIELD, asked.only or ""), (FROM_FIELD, asked.start))
    previous, following = _pages(review)
    is_narrowed = asked.only is not None and asked.by != "record" and review.order != "too many"
    shown = next((group.name for group in groups if group.is_shown), "a group with no change left")
    grouped = _BY_NAMES[asked.by].format(review.grouped_by)
    return HoldView(
        shell=shell(
            who,
            current=HOLDS_PATH,
            heading=f"Hold of {_of_slice(hold, 'the whole dataset')}",
            path=hold_path(hold.id),
            crumbs=(Link("Holds", HOLDS_PATH), Link(_of_slice(hold), hold_path(hold.id))),
            fields=fields,
        ),
        opening=_opening(review),
        went=_went(review),
        before=_before(review),
        route=_route_link(who, hold.route, is_in_code=review.is_route_in_code),
        facts=_facts(review, now),
        delivery=_delivery_link(who, review.delivery_id),
        badges=(Badge("Waiting too long", "level-error"),) if hold.waiting_too_long else (),
        notes=_notes(review),
        mass_delete=None if review.mass_delete is None else f"It {review.mass_delete}.",
        gone=tuple(_name(change_line(each)) for each in review.gone) if review.mass_delete is not None else (),
        decided=_decided(hold, review.decided_at),
        reason=hold.reason,
        decision=_whole(review) if hold.state == "waiting" else None,
        bys=_bys(review) if hold.state == "waiting" else (),
        groups_caption=grouped,
        groups=groups,
        more_groups=f"{_count(review.more_groups, 'more group')} not shown." if review.more_groups else None,
        narrowed=f"Only {shown}." if is_narrowed else None,
        everything=Link("Show all", address(hold_path(hold.id), ((BY_FIELD, asked.by),))) if is_narrowed else None,
        changes=tuple(
            ChangeRow(line, change.key if is_in_parts else None, is_in_parts and asked.by == "record")
            for line, change in zip(lines, review.changes, strict=True)
        ),
        changes_heading=_heading(review),
        selection=_selection(review) if is_in_parts and lines else None,
        previous=previous,
        next=following,
        notice=_notice(review, done),
        alert=alert,
    )


def _delivery_link(who: Who, delivery_id: UUID | None) -> Link | None:
    """The delivery the hold is of, for one who may see deliveries."""
    if delivery_id is None or not who.may(Action.SEE_DELIVERIES):
        return None
    return Link("The delivery", f"{DELIVERIES_PATH}/{delivery_id}")


def _whole(review: HoldReview) -> Decision:
    """The buttons that decide the whole hold."""
    decision = _decision(review, (), "the whole hold")
    if review.hold.kind == "delivery":
        return Decision(decision.action, decision.version, decision.fields, "", "Approve delivery", "Reject delivery")
    return Decision(decision.action, decision.version, decision.fields, "", "Approve all", "Reject all")


def _selection(review: HoldReview) -> Decision:
    """The form around the changes: it decides those ticked."""
    decision = _decision(review, ((WHAT_FIELD, SELECTED),), "")
    return Decision(decision.action, decision.version, decision.fields, "", "Approve ticked", "Reject ticked")


# -- what a decision will do ------------------------------------------------------------


@dataclass(frozen=True)
class Asking:
    """What an approver asks to decide: whether to approve, which part, and the hold as they read it."""

    approve: bool
    part: Part
    version: int
    by: str = "reason"


@dataclass(frozen=True)
class ConfirmForm:
    """One way to go on: what it does, its button, the hidden fields it posts, and what it asks for.

    `tick` is the text of a box that has to be ticked, for a whole delivery's deletes; `needs_reason`
    says a reason must be typed.
    """

    says: str
    button: str
    fields: Fields
    needs_reason: bool
    tick: str | None = None


@dataclass(frozen=True)
class ConfirmView:
    """The page between a button and its decision: what would happen, and the forms that do it."""

    shell: Shell
    opening: str
    facts: tuple[tuple[str, str], ...]
    names: str | None
    waits_on: str | None
    action: str
    forms: tuple[ConfirmForm, ...]
    cancel: Link
    alert: str | None


def part_fields(part: Part) -> Fields:
    """The part as a form names it."""
    rule = () if part.rule is None else ((RULE_FIELD, part.rule),)
    group = () if part.group is None else ((GROUP_FIELD, part.group.text),)
    return (*rule, *group, *((KEY_FIELD, key) for key in sorted(part.keys)))


def confirm_view(  # who, the hold, what is asked of it, what that covers, and a refusal
    who: Who, hold: HoldShown, asking: Asking, covered: Covered, alert: str | None = None
) -> ConfirmView:
    """What the decision will do, before it is made: how many changes of each kind go where, and how many wait on."""
    word = "Approve" if asking.approve else "Reject"
    back = address(hold_path(hold.id), ((BY_FIELD, asking.by),))
    left = covered.waiting - covered.changes - covered.deletes
    forms = _to_approve(who, hold, asking, covered) if asking.approve else (_to_reject(asking, covered),)
    return ConfirmView(
        shell=shell(
            who,
            current=HOLDS_PATH,
            heading=f"{word} {_what(covered)}",
            path=hold_path(hold.id),
            crumbs=(
                Link("Holds", HOLDS_PATH),
                Link(_of_slice(hold), back),
                Link(word, back),
            ),
        ),
        opening=f"{_of_slice(hold)}, to {hold.route}. This changes nothing yet.",
        facts=_confirm_facts(asking.part, covered),
        names=_names(asking.part.keys),
        waits_on=f"{_count(left, 'other change waits', 'other changes wait')} on." if left else None,
        action=f"{hold_path(hold.id)}/decide",
        forms=forms,
        cancel=Link("Back to the hold", back),
        alert=alert,
    )


def _confirm_facts(part: Part, covered: Covered) -> tuple[tuple[str, str], ...]:
    """The part by its name, how many of its changes are of each kind, and how much the whole hold is, page by page."""
    facts: list[tuple[str, str]] = []
    if part.group is not None:
        name = "one of its groups"
        if covered.group is not None:
            name, _ = _group_name(covered.group, covered.number or 0, part.group.field)
        facts.append((f"Group by {part.group.field}", name))
    if part.rule is not None:
        facts.append(("Held because", EVERY_CHANGE if part.rule == NO_RULE else part.rule))
    decided = Totals.of(covered.changes + covered.deletes, covered.new, covered.deletes)
    if kinds := _kinds(decided):
        facts.append(("To decide", kinds))
    whole = Totals.of(covered.waiting, 0, 0, paged=True)
    if whole.pages:
        facts.append(("The whole hold", f"{_count(whole.changes, 'change')} on {_count(whole.pages, 'page')}"))
    return tuple(facts)


def _what(covered: Covered) -> str:
    """What a decision covers, in words: `1 change and 40 deletes`."""
    each = [_count(covered.changes, "change")] if covered.changes else []
    each += [_count(covered.deletes, "delete")] if covered.deletes else []
    return " and ".join(each) or "the delivery"


def _names(keys: Sequence[str] | frozenset[str]) -> str | None:
    """The first few of the records named by their keys, and how many more; None when none is."""
    if not keys:
        return None
    named = sorted(keys)
    more = f" and {_count(len(named) - NAMES_SHOWN, 'other')}" if len(named) > NAMES_SHOWN else ""
    return f"Records {', '.join(named[:NAMES_SHOWN])}{more}."


def _form(  # noqa: PLR0913  # what a form says, its button, what it posts and what it asks for
    asking: Asking, says: str, button: str, kinds: Sequence[str], *, needs_reason: bool, tick: str | None = None
) -> ConfirmForm:
    """A form that decides the part, of these kinds."""
    fields = (
        (DECISION_FIELD, APPROVE if asking.approve else REJECT),
        (VERSION_FIELD, str(asking.version)),
        (BY_FIELD, asking.by),
        *part_fields(asking.part),
        *((KINDS_FIELD, kind) for kind in kinds),
    )
    return ConfirmForm(says, button, fields, needs_reason, tick)


def _to_reject(asking: Asking, covered: Covered) -> ConfirmForm:
    """The one form of a rejection, whatever its kinds."""
    if covered.is_whole:
        says = "Nothing of the delivery is sent: it is skipped, with your reason."
    else:
        says = "None of it is sent: each record is set aside as rejected, with your reason."
    return _form(asking, says, f"Reject {_what(covered)}", (), needs_reason=True)


def _to_approve(who: Who, hold: HoldShown, asking: Asking, covered: Covered) -> tuple[ConfirmForm, ...]:
    """The forms of an approval: one for a delivery held whole, else one for its changes and one for its deletes."""
    if covered.is_whole:
        return (_whole_form(who, hold, asking, covered),)
    forms: list[ConfirmForm] = []
    if covered.changes:
        says = f"{_count(covered.changes, 'change goes', 'changes go')} to {hold.route}, exactly as shown."
        button = f"Send {_count(covered.changes, 'change')}"
        forms.append(_form(asking, says, button, ("changes",), needs_reason=who.protected))
    if covered.deletes:
        says = f"{_count(covered.deletes, 'record is', 'records are')} deleted at {hold.route}."
        button = f"Delete {_count(covered.deletes, 'record')}"
        forms.append(_form(asking, says, button, ("deletes",), needs_reason=True))
    return tuple(forms)


def _whole_form(who: Who, hold: HoldShown, asking: Asking, covered: Covered) -> ConfirmForm:
    """The one form of a delivery held whole, with a box to tick when it deletes records, or may."""
    says = f"The whole delivery goes to {hold.route}, exactly as shown: {_what(covered)}."
    tick = None
    if covered.may_delete_unseen:
        tick = "Send it although how many records it would delete is not known"
    elif covered.deletes:
        tick = f"Delete {_count(covered.deletes, 'record')} too"
    needs_reason = who.protected or tick is not None
    return _form(asking, says, "Send the delivery", ("changes",), needs_reason=needs_reason, tick=tick)
