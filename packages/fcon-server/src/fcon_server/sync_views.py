"""What the Sync by ID pages print: a dataset's sync form with its recent syncs, and a sync's answers (issue 208).

Each view function takes what `fcon_server.syncing` reads and gives a frozen dataclass of texts,
addresses and boxes, so the templates only print (dashboard-pages). The form keeps what was typed
when a sync is refused, its own sync id included, so sending it again still makes one sync
(sync-by-id, design decision 5).
"""

from dataclasses import dataclass, replace
from uuid import UUID

from fcon_server.data_views import (
    SYNC_TAB,
    LinkedFact,
    dataset_crumbs,
    dataset_facts,
    dataset_tabs,
    record_address,
    sync_answers_path,
    sync_path,
)
from fcon_server.run_views import DATA_PATH, Fact, Link, Shell, Who, shell, when
from fcon_server.syncing import MOST_IDS
from fcon_server.syncing.answers import AnswerKind, IdAnswer, RecentSync, RouteAnswer, SyncAnswers
from fcon_server.syncing.form import RouteToPush, SyncForm

IDS_HINT = f"At most {MOST_IDS}, one per line or separated by spaces or commas."
REASON_HINT = "Needed for a force push. It is kept in the audit log."
REFRESH_S = 2  # how often the answers page refreshes itself while an id waits
IDS_LISTED = 3  # how many of a sync's ids "Recent syncs" names

# How "Recent syncs" counts each answer: "1 changed, 2 no change".
_COUNTED: dict[AnswerKind, str] = {
    "changed": "changed",
    "unchanged": "no change",
    "deleted": "deleted",
    "not_found": "not found",
    "waiting": "waiting",
    "set_aside": "set aside",
}
# How the cell "Sent to" says how far a route got, a paused one adding until when.
_HOW = {
    "sent": "sent",
    "left_out": "not sent: the route holds it newer, or sent nothing of it",
    "waiting": "waiting",
    "paused": "waits, paused",
    "held": "waits for approval",
    "failed": "failed",
}
DELETED = "Not found: it was here before, so it's now deleted"


@dataclass(frozen=True)
class Typed:
    """What the form holds: its sync id, the ids, whether to force push, the routes ticked (None: all) and the reason."""

    request: UUID
    ids: str = ""
    force: bool = False
    routes: tuple[str, ...] | None = None
    reason: str = ""


@dataclass(frozen=True)
class RouteBox:
    """A route's box in "Routes to force push to": its name as sent, its label, and whether it is ticked."""

    value: str
    label: str
    is_ticked: bool


@dataclass(frozen=True)
class RecentSyncLine:
    """A sync in "Recent syncs": when it was asked (to its answers), by whom, its ids, its force push and answers."""

    asked: Link
    by: str
    ids: str
    force: str
    answers: str


@dataclass(frozen=True)
class SyncFormView:
    """A dataset's Sync by ID page: its facts, the form as typed, a refusal's text if any, and the recent syncs."""

    shell: Shell
    facts: tuple[LinkedFact, ...]
    action: str
    typed: Typed
    routes: tuple[RouteBox, ...]
    alert: str | None
    recent: tuple[RecentSyncLine, ...] = ()
    ids_hint: str = IDS_HINT
    reason_hint: str = REASON_HINT


def _box(route: RouteToPush, ticked: tuple[str, ...] | None) -> RouteBox:
    """The route's box, ticked when every route is or it was ticked; a paused route says until when."""
    label = route.name if route.paused_until is None else f"{route.name} paused until {when(route.paused_until)}"
    return RouteBox(route.name, label, ticked is None or route.name in ticked)


def sync_form_view(
    who: Who, form: SyncForm, typed: Typed, alert: str | None = None, recent: tuple[RecentSyncLine, ...] = ()
) -> SyncFormView:
    """The Sync by ID page of the dataset for `who`, the form holding `typed`, with a refusal's text if any.

    `recent` are the dataset's latest syncs, which `fcon_server.syncing.answers` reads.
    """
    name = form.dataset.name
    path = sync_path(name)
    return SyncFormView(
        shell=shell(
            who,
            current=DATA_PATH,
            heading=name,
            path=path,
            crumbs=dataset_crumbs(name, Link(SYNC_TAB, path)),
            tabs=dataset_tabs(name, may_sync=True),
        ),
        facts=dataset_facts(who, form.dataset),
        action=path,
        typed=typed,
        routes=tuple(_box(each, typed.routes) for each in form.routes),
        alert=alert,
        recent=recent,
    )


def _ids(ids: tuple[str, ...]) -> str:
    """The sync's first ids, and how many more: `1001, 1002, 1003 and 2 more`."""
    named = ", ".join(ids[:IDS_LISTED])
    return named if len(ids) <= IDS_LISTED else f"{named} and {len(ids) - IDS_LISTED} more"


def recent_sync_line(name: str, sync: RecentSync) -> RecentSyncLine:
    """The line of "Recent syncs" for a sync of the dataset `name`: its time leads to its answers."""
    return RecentSyncLine(
        asked=Link(when(sync.asked_at), sync_answers_path(name, sync.id)),
        by=sync.asked_by,
        ids=_ids(sync.ids),
        force=f"yes: {', '.join(sync.routes)}" if sync.is_force else "no",
        answers=", ".join(f"{count} {_COUNTED[kind]}" for kind, count in sync.counts),
    )


@dataclass(frozen=True)
class AnswerRow:
    """An id's row of the answers: the id (to its record when the hub holds it), what it came to, and its routes."""

    id: Link
    answer: str
    sent_to: str


@dataclass(frozen=True)
class SyncAnswersView:
    """A sync's answers page: who asked and how, an answer per id, and how often it refreshes while an id waits."""

    shell: Shell
    facts: tuple[Fact, ...]
    rows: tuple[AnswerRow, ...]
    refresh: int | None


def _in_version(text: str, version: int | None) -> str:
    """The answer's text, naming the version that holds it when there is one."""
    return text if version is None else f"{text} in version {version}"


def _answer_text(answer: IdAnswer) -> str:
    """What the id came to, as the cell "Answer" says it."""
    match answer.answer:
        case "changed":
            return _in_version("Changed and sent", answer.version)
        case "unchanged":
            return "No change, sent again" if answer.is_forced else "No change"
        case "deleted":
            return _in_version(DELETED, answer.version)
        case "not_found":
            return "Not found"
        case "waiting":
            return f"Waiting: {answer.why}"
        case _:  # set aside, the last of the answers: a closed set, so no other case can fall through
            return f"Set aside: {answer.why}"


def _how(route: RouteAnswer) -> str:
    """How far the id got on the route: `sent`, or `waits, paused until <time>`."""
    if route.until is not None:
        return f"{_HOW[route.state]} until {when(route.until)}"
    return _HOW[route.state]


def _row(name: str, answer: IdAnswer) -> AnswerRow:
    """The id's row; its id leads to its record when the hub holds it, changed or not."""
    held = answer.answer in ("changed", "unchanged")
    return AnswerRow(
        id=Link(answer.id, record_address(name, answer.id) if held else ""),
        answer=_answer_text(answer),
        sent_to="; ".join(f"{route.route}: {_how(route)}" for route in answer.routes),
    )


def _listed(names: tuple[str, ...]) -> str:
    """Names as a sentence lists them: `crm`, `crm and warehouse`, `crm, shop and warehouse`."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _force(sync: SyncAnswers) -> str:
    """Whether the sync force pushed, and to which routes: `no`, or `yes, to crm and warehouse`."""
    if not sync.is_force:
        return "no"
    return f"yes, to {_listed(sync.routes)}" if sync.routes else "yes"


def _facts(sync: SyncAnswers) -> tuple[Fact, ...]:
    """Who asked, the force push and its routes, the reason when there is one, and how many ids are answered."""
    of = len(sync.answers)
    reason = (Fact("Reason", sync.reason),) if sync.reason else ()
    answered = Fact("Answered", f"{sync.answered} of {of} {'id' if of == 1 else 'ids'}")
    return (Fact("Asked by", sync.asked_by), Fact("Force push", _force(sync)), *reason, answered)


def sync_answers_view(who: Who, name: str, sync: SyncAnswers) -> SyncAnswersView:
    """The answers page of the sync of the dataset `name`, under the dataset's Sync by ID tab."""
    path = sync_answers_path(name, sync.id)
    heading = f"Sync of {when(sync.asked_at)}"
    page = shell(
        who,
        current=DATA_PATH,
        heading=heading,
        path=path,
        crumbs=dataset_crumbs(name, Link(SYNC_TAB, sync_path(name)), Link(heading, path)),
        tabs=dataset_tabs(name, may_sync=True),
    )
    tabs = tuple(replace(tab, is_current=tab.text == SYNC_TAB) for tab in page.tabs)
    return SyncAnswersView(
        shell=replace(page, tabs=tabs),
        facts=_facts(sync),
        rows=tuple(_row(name, each) for each in sync.answers),
        refresh=REFRESH_S if sync.is_waiting else None,
    )
