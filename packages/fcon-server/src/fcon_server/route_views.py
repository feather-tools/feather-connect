"""What the Routes pages print: the routes, and a route's deliveries, set-aside records and settings (dashboard-pages, #174).

Each view function takes what `fcon_server.delivery.browsing` read and gives a frozen dataclass of
texts, addresses and forms, so the templates only print. States are the commands' words. Every
form posts the row version its page read; a pause always ends (design decision 7). The settings of
a route's approval are shown here with their source and changed under What waits.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from typing import get_args
from urllib.parse import quote
from uuid import UUID

from fcon_sdk.core.gate_policy import GROUP, LIMITS, MODE, RULE
from fcon_server.catalog.known_settings import Kind, setting_named, settings_of
from fcon_server.connection_views import connection_path
from fcon_server.delivery.browsing import (
    DeliveriesPage,
    DeliveryRow,
    ErrorGroup,
    Narrowed,
    RoutesPage,
    SetAsideAtRead,
    SetAsidePage,
    SetAsideRow,
    ShownRoute,
)
from fcon_server.delivery.ledger import DeliveryState
from fcon_server.delivery.retrying import Retrying
from fcon_server.flow_views import SWITCH, TO_FIELD, flow_path
from fcon_server.run_views import (
    AFTER_FIELD,
    BEFORE_FIELD,
    DATA_PATH,
    DELIVERIES_PATH,
    HOLDS_PATH,
    ROUTES_PATH,
    STATE_FIELD,
    ActionForm,
    Choice,
    Fields,
    Link,
    Shell,
    Who,
    address,
    shell,
    when,
)
from fcon_server.setting_views import (
    Asked,
    SettingLine,
    SettingsPage,
    editable_line,
    saved_text,
    shown_line,
    source_text,
)

PAUSE = "paused-until"  # the setting a route's pause is
ERROR_FIELD, DONE_FIELD, RECORD_FIELD = "error", "done", "record"
ROUTE_FIELD = "route"  # the holds' list narrowed to a route
NEVER = "never"
DELIVERY_STATES: tuple[str, ...] = get_args(DeliveryState.__value__)
SET_ASIDE_STATES = ("open", "retrying", "resolved", "dismissed", "replaced")
RETRYING = "being sent again"
LENGTHS = {
    "1h": ("1 hour", timedelta(hours=1)),
    "4h": ("4 hours", timedelta(hours=4)),
    "1d": ("1 day", timedelta(days=1)),
    "7d": ("7 days", timedelta(days=7)),
}
SENT_AGAIN, DISMISSED = "sent-again", "dismissed"  # what was just done to a set-aside record
_DONE = {
    SENT_AGAIN: "Record {} is being sent again, in a delivery of its own.",
    DISMISSED: "Record {} is dismissed.",
}


def route_path(name: str) -> str:
    """A route's page, its deliveries."""
    return f"{ROUTES_PATH}/{quote(name, safe='')}"


def set_aside_path(name: str) -> str:
    """The page of a route's set-aside records."""
    return f"{route_path(name)}/set-aside"


def settings_path(name: str) -> str:
    """The page of a route's settings."""
    return f"{route_path(name)}/settings"


def setting_path(name: str, setting: str) -> str:
    """Where a setting's forms post."""
    return f"{settings_path(name)}/{quote(setting, safe='')}"


def what_waits_path(name: str) -> str:
    """The page of what of a route waits for approval."""
    return f"{route_path(name)}/what-waits"


def delivery_path(delivery_id: UUID) -> str:
    """A delivery's page."""
    return f"{DELIVERIES_PATH}/{delivery_id}"


def dataset_path(dataset: str) -> str:
    """A dataset's page."""
    return f"{DATA_PATH}/{quote(dataset, safe='')}"


def slice_link(dataset: str, partition_id: UUID, name: str) -> Link:
    """A slice of the dataset, with the page of its versions."""
    return Link(name, f"{dataset_path(dataset)}/slices/{partition_id}")


def state_words(state: str) -> str:
    """A state or a kind as the commands write it: `catch_up` as "catch up", a record `retrying` as being sent again."""
    return RETRYING if state == "retrying" else state.replace("_", " ")


def choices(all_of_them: str, options: Sequence[str], chosen: str | None) -> tuple[Choice, ...]:
    """The options of a filter's list, the first for no narrowing."""
    return (
        Choice("", all_of_them, chosen is None),
        *(Choice(each, state_words(each), each == chosen) for each in options),
    )


def is_of_approval(setting: str) -> bool:
    """Whether the setting is one of a route's approval, changed under What waits."""
    return setting in (MODE, GROUP, *LIMITS) or setting.startswith(RULE)


EDITABLE = frozenset(
    each.name for each in settings_of(Kind.ROUTE) if each.name != SWITCH and not is_of_approval(each.name)
)


# -- how a route stands ------------------------------------------------------------------------


@dataclass(frozen=True)
class Standing:
    """Whether a route is on, off or paused, and until when."""

    state: str
    until: str | None


def _standing(route: ShownRoute) -> Standing:
    """How the route stands now."""
    if not route.is_on:
        return Standing("off", None)
    if route.paused_until is not None:
        return Standing("paused", when(route.paused_until))
    return Standing("on", None)


def _destination(route: ShownRoute) -> Link | None:
    """The connection the route sends through, with its page; the connector's own name when it needs none, as the flow picture names it."""
    if route.destination is not None:
        return Link(route.destination, connection_path(route.destination))
    return Link(route.connector, "") if route.connector else None


# -- the routes --------------------------------------------------------------------------------


@dataclass(frozen=True)
class LastDeliveryShown:
    """A route's newest delivery: when it was made, its page, and its state."""

    made_at: str
    href: str
    state: str


@dataclass(frozen=True)
class RouteLine:
    """A route as the list shows it: how it stands, what is open on it, its last delivery."""

    name: str
    href: str
    dataset: Link
    destination: Link | None
    standing: Standing
    waiting: int
    failed: Link
    holds: Link
    set_aside: Link
    last: LastDeliveryShown | None


@dataclass(frozen=True)
class AtReadLine:
    """The records of a dataset set aside as they were read: where they are listed, no address when no route sends it, and how many."""

    dataset: Link
    says: str


@dataclass(frozen=True)
class RoutesView:
    """The Routes page: a page of routes by name, the links to the next page and back to the first, and what is set aside on no route."""

    shell: Shell
    lines: tuple[RouteLine, ...]
    next: Link | None
    first: Link | None
    at_read: tuple[AtReadLine, ...]
    empty: str
    never: str = NEVER


def _count(number: int, href: str) -> Link:
    """A number of open things, with the page that lists them; no address for none."""
    return Link(str(number), href if number else "")


def _route_line(who: Who, route: ShownRoute) -> RouteLine:
    """A route's row for `who`: the holds that wait lead to their list for one who may decide them."""
    name, last = route.entry.name, route.last
    return RouteLine(
        name=name,
        href=route_path(name),
        dataset=Link(route.dataset, dataset_path(route.dataset)),
        destination=_destination(route),
        standing=_standing(route),
        waiting=route.open.waiting,
        failed=_count(route.open.failed, address(route_path(name), ((STATE_FIELD, "failed"),))),
        holds=_count(route.open.holds, address(HOLDS_PATH, ((ROUTE_FIELD, name),)) if who.may_decide_holds else ""),
        set_aside=_count(route.open.set_aside, address(set_aside_path(name), ((STATE_FIELD, "open"),))),
        last=None if last is None else LastDeliveryShown(when(last.made_at), delivery_path(last.id), last.state),
    )


def _at_read_line(found: SetAsideAtRead) -> AtReadLine:
    """The line of a dataset's records set aside as they were read."""
    if found.route is None:
        return AtReadLine(Link(found.dataset, ""), f"{found.records:,}, which no route sends")
    where = address(set_aside_path(found.route), ((STATE_FIELD, "open"),))
    return AtReadLine(Link(found.dataset, where), f"{found.records:,}")


_NO_ROUTE = "No route yet. Routes appear here once a package that declares one is switched on."


def routes_view(who: Who, page: RoutesPage, after: str) -> RoutesView:
    """The Routes page for `who`, the page of the routes after the name `after` (empty for the first)."""
    return RoutesView(
        shell=shell(who, current=ROUTES_PATH, heading="Routes", path=ROUTES_PATH, fields=((AFTER_FIELD, after),)),
        lines=tuple(_route_line(who, each) for each in page.routes),
        next=None if page.after is None else Link("Next routes", address(ROUTES_PATH, ((AFTER_FIELD, page.after),))),
        first=Link("First routes", ROUTES_PATH) if after else None,
        at_read=tuple(_at_read_line(each) for each in page.set_aside_at_read),
        empty=f"No route comes after {after}." if after else _NO_ROUTE,
    )


# -- a route: its place, and its deliveries ----------------------------------------------------


def route_shell(who: Who, name: str, path: str, tab: str = "", fields: Fields = ()) -> Shell:
    """The shell of one of a route's pages, with its tabs; `tab` names the page in the breadcrumbs."""
    crumbs = [Link("Routes", ROUTES_PATH), Link(name, route_path(name))]
    if tab:
        crumbs.append(Link(tab, path))
    return shell(
        who,
        current=ROUTES_PATH,
        heading=name,
        path=path,
        crumbs=crumbs,
        fields=fields,
        tabs=(
            ("Deliveries", route_path(name)),
            ("Set aside", set_aside_path(name)),
            ("What waits", what_waits_path(name)),
            ("Settings", settings_path(name)),
        ),
    )


@dataclass(frozen=True)
class PauseForm:
    """The form that pauses a route: where it posts, the version read, and how long it may be."""

    action: str
    version: int
    lengths: tuple[Choice, ...]


@dataclass(frozen=True)
class ErrorLine:
    """The failed deliveries of one error, and those being tried again: the error, how many of each, the newest, the list of them."""

    message: str
    kind: str | None
    deliveries: int
    newest: str
    retrying: int
    show: Link


@dataclass(frozen=True)
class DeliveryLine:
    """A delivery as its route's list shows it; `detail` says why it failed, is held or was left."""

    made_at: str
    href: str
    slice: Link
    version: str
    kind: str
    state: str
    detail: str | None
    applied: int
    refused: int
    set_aside: int
    waiting: int
    tries: int


@dataclass(frozen=True)
class RouteDeliveries:
    """What a route's page read: a page of its deliveries as `narrowed`, its errors, and where the page starts."""

    page: DeliveriesPage
    errors: Sequence[ErrorGroup]
    narrowed: Narrowed
    before: str


@dataclass(frozen=True)
class RouteView:
    """A route's page: how it stands, its actions, its failures by error, and its deliveries."""

    shell: Shell
    standing: Standing
    set_by: str
    dataset: Link
    destination: Link | None
    flow: Link
    write_mode: str
    pause: PauseForm | None
    resume: ActionForm | None
    switch: ActionForm
    switch_note: str | None
    errors: tuple[ErrorLine, ...]
    states: tuple[Choice, ...]
    only_error: str | None
    deliveries: tuple[DeliveryLine, ...]
    older: Link | None
    newest: Link | None
    asks_reason: bool
    notice: str | None
    alert: str | None
    no_delivery: str


NO_ERROR_KEPT = "No error was kept."
TRIED_AGAIN = "retrying"  # the state a delivery being tried again is shown in; the ledger keeps it waiting or applying
RESTARTS = "Switched on, it starts again from the current state of every slice."


def _pause_form(route: ShownRoute, standing: Standing) -> PauseForm | None:
    """Pause, for a route that is on."""
    if standing.state != "on":
        return None
    lengths = tuple(Choice(key, text, key == "1h") for key, (text, _) in LENGTHS.items())
    return PauseForm(f"{route_path(route.entry.name)}/pause", route.setting(PAUSE).read_version, lengths)


def _resume_form(who: Who, route: ShownRoute, standing: Standing) -> ActionForm | None:
    """Resume, for a route that is paused."""
    if standing.state != "paused":
        return None
    return ActionForm(
        f"{route_path(route.entry.name)}/resume",
        "Resume",
        version=route.setting(PAUSE).read_version,
        asks_reason=who.protected,
        reason_id="resume-reason",
    )


def _switch_form(who: Who, route: ShownRoute) -> ActionForm:
    """Switch off for a route that is on, Switch on for one that is off."""
    return ActionForm(
        f"{route_path(route.entry.name)}/switch",
        "Switch off" if route.is_on else "Switch on",
        version=route.setting(SWITCH).read_version,
        fields=((TO_FIELD, "off" if route.is_on else "on"),),
        asks_reason=who.protected,
        is_quiet=route.is_on,
        reason_id="switch-reason",
    )


def _error_line(name: str, group: ErrorGroup) -> ErrorLine:
    """The failed deliveries of one error."""
    return ErrorLine(
        message=group.message or NO_ERROR_KEPT,
        kind=group.kind,
        deliveries=group.deliveries,
        newest=when(group.newest),
        retrying=group.retrying,
        show=Link("Show these", address(route_path(name), ((ERROR_FIELD, group.id),))),
    )


def _only_error(read: RouteDeliveries) -> str | None:
    """The error the list is narrowed to; None when it is not."""
    if read.narrowed.error is None:
        return None
    chosen = next((each for each in read.errors if each.id == read.narrowed.error), None)
    return "One error" if chosen is None else chosen.message or NO_ERROR_KEPT


def retrying_line(retrying: Retrying) -> str:
    """What a delivery being tried again says: the try it was, of how many, its last error, and its next try when known."""
    said = f"Retrying: try {retrying.tries} of {retrying.of}, last error: {retrying.error or NO_ERROR_KEPT.lower()}"
    return said if retrying.next_try_at is None else f"{said.rstrip('.')}, next try at {when(retrying.next_try_at)}"


def _why(row: DeliveryRow) -> str | None:
    """Why a delivery stands as it does: a failed one's last error, else its reason."""
    return (row.error if row.state == "failed" else row.reason) or row.reason


def _delivery_line(dataset: str, row: DeliveryRow) -> DeliveryLine:
    """A delivery's row."""
    counts = row.counts
    return DeliveryLine(
        made_at=when(row.made_at),
        href=delivery_path(row.id),
        slice=slice_link(dataset, row.partition_id, row.slice),
        version="" if row.version is None else str(row.version),
        kind=state_words(row.kind),
        state=TRIED_AGAIN if row.retrying else row.state,
        detail=retrying_line(row.retrying) if row.retrying else _why(row),
        applied=counts.applied + counts.already_current,
        refused=counts.refused,
        set_aside=counts.set_aside,
        waiting=counts.waiting_approval + counts.waiting_parent + counts.waiting_earlier,
        tries=row.tries,
    )


def _route_notice(name: str, standing: Standing, changed: str) -> str | None:
    """The line after an action: how the route stands now."""
    if changed not in (SWITCH, PAUSE):
        return None
    if standing.state == "paused":
        return f"{name} is paused until {standing.until}."
    return f"{name} is switched {standing.state}." if changed == SWITCH else f"{name} is not paused."


def route_view(who: Who, route: ShownRoute, read: RouteDeliveries, changed: str, alert: str | None) -> RouteView:
    """A route's page for `who`, with a notice after the setting `changed`, or a refusal's text."""
    name, standing, narrowed = route.entry.name, _standing(route), read.narrowed
    path = route_path(name)
    fields: Fields = ((STATE_FIELD, narrowed.state or ""), (ERROR_FIELD, narrowed.error or ""))
    older = read.page.older
    return RouteView(
        shell=route_shell(who, name, path, fields=(*fields, (BEFORE_FIELD, read.before))),
        standing=standing,
        set_by=source_text(route.setting(PAUSE if standing.state == "paused" else SWITCH)),
        dataset=Link(route.dataset, dataset_path(route.dataset)),
        destination=_destination(route),
        flow=Link(route.flow, flow_path(route.flow)),
        write_mode=route.write_mode,
        pause=_pause_form(route, standing),
        resume=_resume_form(who, route, standing),
        switch=_switch_form(who, route),
        switch_note=None if route.is_on else RESTARTS,
        errors=tuple(_error_line(name, each) for each in read.errors),
        states=choices("any state", DELIVERY_STATES, narrowed.state),
        only_error=_only_error(read),
        deliveries=tuple(_delivery_line(route.dataset, each) for each in read.page.deliveries),
        older=None if older is None else Link("Older", address(path, (*fields, (BEFORE_FIELD, older.text())))),
        newest=Link("Newest", address(path, fields)) if read.before else None,
        asks_reason=who.protected,
        notice=_route_notice(name, standing, changed),
        alert=alert,
        no_delivery="No delivery matches." if narrowed != Narrowed() else "No delivery yet.",
    )


# -- a route's set-aside records ---------------------------------------------------------------


@dataclass(frozen=True)
class SetAsideLine:
    """A record set aside: its key, slice, why, when, its state, and its forms while it is open."""

    key: str
    slice: Link | None
    kind: str
    why: str
    at: str
    state: str
    badge: str
    dismissed: str | None
    send_again: ActionForm | None
    dismiss: ActionForm | None


@dataclass(frozen=True)
class SetAsideView:
    """The page of a route's set-aside records, newest first."""

    shell: Shell
    states: tuple[Choice, ...]
    records: tuple[SetAsideLine, ...]
    older: Link | None
    newest: Link | None
    notice: str | None
    alert: str | None
    at_read: str = "It was set aside as it was read, so it can only be dismissed."
    empty: str = "No record set aside matches."


@dataclass(frozen=True)
class SetAsideAsked:
    """How the page of the set-aside records was asked for: the state, where it starts, and what was just done to which record."""

    state: str | None = None
    before: str = ""
    done: str = ""
    record: UUID | None = None

    @property
    def fields(self) -> Fields:
        """The narrowing and the place, as the page's address and its forms carry them."""
        return ((STATE_FIELD, self.state or ""), (BEFORE_FIELD, self.before))


def _set_aside_form(who: Who, name: str, row: SetAsideRow, fields: Fields, what: str) -> ActionForm:
    """Send again, or Dismiss, which always asks why; at the row version read, coming back to the same page."""
    is_dismiss = what == "dismiss"
    return ActionForm(
        f"{set_aside_path(name)}/{row.id}/{what}",
        "Dismiss" if is_dismiss else "Send again",
        version=row.row_version,
        about=row.key,
        fields=tuple(each for each in fields if each[1]),
        asks_reason=is_dismiss or who.protected,
        is_quiet=is_dismiss,
        reason_id=f"{what}-{row.id}",
    )


def _set_aside_line(who: Who, route: ShownRoute, row: SetAsideRow, fields: Fields) -> SetAsideLine:
    """A record's row: why it was set aside, and once dismissed, by whom and why."""
    is_open, is_dismissed, name = row.state == "open", row.state == "dismissed", route.entry.name
    placed = None
    if row.partition_id is not None and row.slice is not None:  # a record set aside as it was read may have neither
        placed = slice_link(route.dataset, row.partition_id, row.slice)
    return SetAsideLine(
        key=row.key,
        slice=placed,
        kind=state_words(row.reason_kind),
        why=row.first_reason or "" if is_dismissed else row.reason,
        at=when(row.set_aside_at),
        state=state_words(row.state),
        badge=row.state,
        dismissed=f"by {row.changed_by}: {row.reason}" if is_dismissed else None,
        send_again=_set_aside_form(who, name, row, fields, "send-again") if is_open and row.has_route else None,
        dismiss=_set_aside_form(who, name, row, fields, "dismiss") if is_open else None,
    )


@dataclass(frozen=True)
class RouteSetAside:
    """What the page read: a page of the records, and the key of the one just acted on, None for none."""

    page: SetAsidePage
    acted_on: str | None = None


def set_aside_view(
    who: Who, route: ShownRoute, read: RouteSetAside, asked: SetAsideAsked, alert: str | None
) -> SetAsideView:
    """The page of the route's set-aside records for `who`, as `asked`, with a refusal's text if any."""
    page = read.page
    path = set_aside_path(route.entry.name)
    older = None if page.older is None else replace(asked, before=page.older.text())
    return SetAsideView(
        shell=route_shell(who, route.entry.name, path, "Set aside", asked.fields),
        states=choices("any state", SET_ASIDE_STATES, asked.state),
        records=tuple(_set_aside_line(who, route, each, asked.fields) for each in page.records),
        older=None if older is None else Link("Older", address(path, older.fields)),
        newest=Link("Newest", address(path, replace(asked, before="").fields)) if asked.before else None,
        notice=None if read.acted_on is None or asked.done not in _DONE else _DONE[asked.done].format(read.acted_on),
        alert=alert,
    )


# -- a route's settings ------------------------------------------------------------------------


@dataclass(frozen=True)
class RouteSettingsView:
    """The page of a route's settings in force, their sources and the form of the one being changed."""

    shell: Shell
    settings: tuple[SettingLine, ...]
    asks_reason: bool
    notice: str | None
    alert: str | None
    elsewhere: str = "The route is switched on and off on its Deliveries tab, and what waits for approval is changed under What waits."


def _hint(setting: str) -> str:
    """What the setting's value is, for its field."""
    expected = setting_named(Kind.ROUTE, setting).type.expected
    return f"{expected[:1].upper()}{expected[1:]}."


def route_settings_view(who: Who, route: ShownRoute, asked: Asked, alert: str | None) -> RouteSettingsView:
    """The page of the route's settings for `who`, its form opened as `asked`, with a refusal's text if any."""
    name = route.entry.name
    path = settings_path(name)
    page = SettingsPage(path, partial(setting_path, name), _hint, asks_reason=who.protected)
    return RouteSettingsView(
        shell=route_shell(who, name, path, "Settings"),
        settings=tuple(
            editable_line(page, each, asked) if each.setting in EDITABLE else shown_line(each)
            for each in route.entry.settings
            if each.setting != SWITCH
        ),
        asks_reason=who.protected,
        notice=saved_text(asked.changed) if asked.changed in EDITABLE else None,
        alert=alert,
    )
