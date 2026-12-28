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
    sync_answers_path,
    sync_path,
)
from fcon_server.run_views import DATA_PATH, Link, Shell, Who, shell, when
from fcon_server.syncing import MOST_IDS
from fcon_server.syncing.form import AskedSync, RouteToPush, SyncForm

IDS_HINT = f"At most {MOST_IDS}, one per line or separated by spaces or commas."
REASON_HINT = "Needed for a force push. It is kept in the audit log."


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


@dataclass(frozen=True)
class SyncAnswersView:
    """A sync's answers page: its heading names when it was asked; the answers come with `fcon_server.syncing.answers`."""

    shell: Shell


def sync_answers_view(who: Who, name: str, asked: AskedSync) -> SyncAnswersView:
    """The answers page of the sync `asked` of the dataset `name`, under the dataset's Sync by ID tab."""
    path = sync_answers_path(name, asked.id)
    heading = f"Sync of {when(asked.asked_at)}"
    page = shell(
        who,
        current=DATA_PATH,
        heading=heading,
        path=path,
        crumbs=dataset_crumbs(name, Link(SYNC_TAB, sync_path(name)), Link(heading, path)),
        tabs=dataset_tabs(name, may_sync=True),
    )
    tabs = tuple(replace(tab, is_current=tab.text == SYNC_TAB) for tab in page.tabs)
    return SyncAnswersView(shell=replace(page, tabs=tabs))
