"""What the dashboard's run pages print: the shell around every page, and each page's view (basic-dashboard).

The overview, the runs, a run, a task and a run's log. Each view function takes what
`fcon_server.dashboard` read and gives a frozen dataclass of texts and addresses, so the
templates only print. Times are shown in UTC, to the second; durations in hours, minutes and
seconds. The run actions (run-actions, design decision 2) are forms a view holds only where
their thing is, for a role that may use them: Run now on the runs of one flow, Cancel run on a
queued or running run's page (not a day's run), Retry on a failed task a retry can requeue;
each with a Reason field in a protected environment.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import UUID

from fcon_server.dashboard.logs import LogLineRow, LogPage, RunLog
from fcon_server.dashboard.overview import Overview
from fcon_server.dashboard.runs import STATES, RunDetail, RunRow, RunsFilter, RunsPage, TaskRow
from fcon_server.dashboard.tasks import KeysPage, TaskDetail
from fcon_server.users.rights import RIGHTS, Action, Role

PRODUCT = "Feather Connect"
OVERVIEW_PATH = "/"
RUNS_PATH = "/runs"
CONNECTIONS_PATH = "/connections"
CONNECTORS_PATH = "/connectors"
PACKAGES_PATH = "/packages"
FLOWS_PATH = "/flows"
WORKERS_PATH = "/workers"
ROUTES_PATH = "/routes"
DELIVERIES_PATH = "/deliveries"
DATA_PATH = "/data"
HOLDS_PATH = "/holds"
USERS_PATH = "/users"
TOKENS_PATH = "/tokens"
AUDIT_PATH = "/audit"
REGISTRY_PATH = "/registry"
PICTURE_PATH = "/flow-picture"
COUNTS_PATH = "/record-counts"
READINESS_PATH = "/readiness"
BUDGETS_PATH = "/budgets"
SEARCH_PATH = "/search"  # the box in every page's header
# The sidebar's items, in order, each with its group, its address, the action its page needs, and,
# for an item not built yet, when it is expected in place of an address. An item shows only to a
# person who may do its action, as the server's own check decides (menu-by-role, design decision 1).
# The groups come in the order of their first item. Connectors goes with Connections, though its
# page also answers a viewer: a viewer's menu is Monitor only (#114, checklist point 1).
MENU = (
    ("Monitor", "Overview", OVERVIEW_PATH, Action.SEE_OVERVIEW, ""),
    ("Monitor", "Runs", RUNS_PATH, Action.SEE_RUNS, ""),
    ("Monitor", "Data", DATA_PATH, Action.SEE_STORED_DATA, ""),
    ("Monitor", "Workers", WORKERS_PATH, Action.SEE_RUNS, ""),
    ("Approvals", "Holds", HOLDS_PATH, Action.DECIDE_HOLDS, ""),
    ("Configure", "Flows", FLOWS_PATH, Action.SEE_FLOWS, ""),
    ("Configure", "Routes", ROUTES_PATH, Action.SEE_DELIVERIES, ""),
    ("Configure", "Packages", PACKAGES_PATH, Action.SEE_PACKAGE_VERSIONS, ""),
    ("Configure", "Connections", CONNECTIONS_PATH, Action.SEE_CONNECTIONS, ""),
    ("Configure", "Connectors", CONNECTORS_PATH, Action.SEE_CONNECTIONS, ""),
    ("Administration", "Users", USERS_PATH, Action.MANAGE_USERS, ""),
    ("Administration", "API tokens", TOKENS_PATH, Action.MANAGE_TOKENS, ""),
    ("Administration", "Audit log", AUDIT_PATH, Action.SEE_AUDIT_LOG, ""),
    ("Administration", "Registry", REGISTRY_PATH, Action.MANAGE_REGISTRY, ""),
)
# The pages shown as tabs over each of them (dashboard-pages): those under Overview, and the Administration group's.
OVERVIEW_TABS = (
    ("Overview", OVERVIEW_PATH),
    ("Flow picture", PICTURE_PATH),
    ("Record counts", COUNTS_PATH),
    ("Readiness", READINESS_PATH),
    ("Budgets", BUDGETS_PATH),
)
ADMINISTRATION_TABS = (
    ("Users", USERS_PATH),
    ("API tokens", TOKENS_PATH),
    ("Audit log", AUDIT_PATH),
    ("Registry", REGISTRY_PATH),
)
STYLESHEET_PATH = "/static/fcon.css"
SIGN_OUT_PATH = "/sign-out"
WHO_SEPARATOR = " · "
NOTHING_YET = "Nothing to watch yet. Flows appear here once they exist."
KIND_NAMES = {"plan": "Plan", "read": "Read", "seal": "Seal", "deliver": "Deliver"}
STARTED_BY = {
    "schedule": "the schedule",
    "hand": "hand",
    "readiness": "data ready",
    "backfill": "a backfill",
    "day": "the day's run",
}
# Query fields of the pages: the runs' filter and paging, a task's keys and log, the log's narrowing.
FLOW_FIELD, STATE_FIELD, BEFORE_FIELD = "flow", "state", "before"
KEYS_FIELD, AFTER_FIELD, PROBLEMS_FIELD = "keys", "after", "problems"
RUN_NOW_PATH = f"{RUNS_PATH}/run-now"  # where Run now posts

type Fields = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Link:
    """A link: its text and its address."""

    text: str
    href: str


@dataclass(frozen=True)
class MenuItem:
    """An item of the sidebar or of a page's tabs, its address, and whether it is the page shown; for one not built yet, when it is expected."""

    text: str
    href: str
    is_current: bool
    planned: str = ""


@dataclass(frozen=True)
class MenuGroup:
    """A heading of the sidebar and the items under it that the person may use."""

    heading: str
    items: tuple[MenuItem, ...]


@dataclass(frozen=True)
class Shell:
    """What every dashboard page shows around its content (design decision 4, the scope cut of 14-Dec-2026).

    The header (product, environment, who is signed in, Sign out), the sidebar's groups, the
    breadcrumbs, the heading, and Reload: a `GET` form to the page's own address, its query
    kept as hidden fields. `warning` is a line above the heading, for an operator or above while
    a live worker runs its package hosts unisolated (host-isolation, decision 8). `tabs` are the pages
    beside this one; the header's search box leads to `search_path`.
    """

    title: str
    heading: str
    environment: str
    who: str
    groups: tuple[MenuGroup, ...]
    crumbs: tuple[Link, ...]
    reload_path: str
    reload_fields: Fields
    product: str = PRODUCT
    stylesheet: str = STYLESHEET_PATH
    sign_out_path: str = SIGN_OUT_PATH
    warning: str | None = None
    tabs: tuple[MenuItem, ...] = ()
    search_path: str = SEARCH_PATH


@dataclass(frozen=True)
class Who:
    """Who is signed in, and the environment's name, as the header shows them; whether every change needs a reason.

    `unisolated`: whether a live worker runs its package hosts unisolated, told only to an operator or above.
    `may_decide_holds` and `may_see_personal_data` are the person's grants besides their role.
    """

    environment: str
    name: str
    role: str
    protected: bool = False
    unisolated: bool = False
    may_decide_holds: bool = False
    may_see_personal_data: bool = False

    def may(self, action: Action) -> bool:
        """Whether the signed-in role may do `action`, so its page shows the form; deciding holds also needs the grant."""
        if action is Action.DECIDE_HOLDS and not self.may_decide_holds:
            return False
        return Role(self.role).rank >= RIGHTS[action].rank

    def text(self) -> str:
        """The header's "who": the name and the role."""
        return f"{self.name}{WHO_SEPARATOR}{self.role}"


UNISOLATED_WARNING = "Package code is not isolated: it can read the worker's database password."


def page_title(name: str) -> str:
    """The browser's title for the page called `name`, followed by the product's name."""
    return f"{name} – {PRODUCT}"


def shell(  # noqa: PLR0913  # the page's place: who, where in the menu, its heading, crumbs and own address
    who: Who,
    *,
    current: str,
    heading: str,
    path: str,
    crumbs: Sequence[Link] = (),
    fields: Fields = (),
    tabs: Sequence[tuple[str, str]] = (),
) -> Shell:
    """The shell of a page at `path` (with `fields` as its query), under the menu item whose address is `current`.

    `tabs` are the pages beside it, by text and address; the one at `path` is marked.
    """
    shown = [
        (group, MenuItem(text, href, href == current, planned))
        for group, text, href, action, planned in MENU
        if who.may(action)
    ]
    headings = dict.fromkeys(group for group, _ in shown)  # each group once, in the order of its first item
    return Shell(
        title=page_title(heading),
        heading=heading,
        environment=who.environment,
        who=who.text(),
        groups=tuple(MenuGroup(name, tuple(item for group, item in shown if group == name)) for name in headings),
        crumbs=tuple(crumbs),
        reload_path=path,
        reload_fields=fields,
        warning=UNISOLATED_WARNING if who.unisolated else None,
        tabs=tuple(MenuItem(text, href, href == path) for text, href in tabs),
    )


def when(moment: datetime) -> str:
    """A time as the pages show it: in UTC, to the second, as `2026-12-14 09:00:12 UTC`."""
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def sentence(text: str) -> str:
    """`text` as a sentence: a capital letter, unless it opens with a name such as `shop-flows.orders`, and one full stop."""
    opens_with_a_name = any(mark in text.split(" ", 1)[0] for mark in ".-/")
    return (text if opens_with_a_name else f"{text[:1].upper()}{text[1:]}").rstrip(".") + "."


def lasted(span: timedelta) -> str:
    """A duration as the pages show it: `1 h 2 min`, `2 min 5 s` or `45 s`."""
    seconds = max(0, int(span.total_seconds()))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {seconds} s"
    return f"{seconds} s"


def address(path: str, fields: Fields) -> str:
    """`path` with `fields` as its query, leaving out empty ones."""
    kept = [(name, value) for name, value in fields if value]
    return f"{path}?{urlencode(kept)}" if kept else path


def run_path(run_id: UUID) -> str:
    """A run's page."""
    return f"{RUNS_PATH}/{run_id}"


def task_path(run_id: UUID, task_id: UUID) -> str:
    """A task's page."""
    return f"{run_path(run_id)}/tasks/{task_id}"


def cancel_path(run_id: UUID) -> str:
    """Where a run's Cancel run posts."""
    return f"{run_path(run_id)}/cancel"


def retry_path(run_id: UUID, task_id: UUID) -> str:
    """Where a task's Retry posts."""
    return f"{task_path(run_id, task_id)}/retry"


@dataclass(frozen=True)
class ActionForm:
    """An action's form: where it posts, its button, the version or flow it names, and whether it asks a reason.

    `about` is the thing acted on, said after the button's words to a screen reader when a page
    has the same button for several; `fields` are more hidden fields; `is_quiet` a button that is
    not the page's main one. `reason_id` tells the Reason fields of a page's forms apart.
    """

    action: str
    button: str
    version: int | None = None
    flow: str | None = None
    asks_reason: bool = False
    about: str | None = None
    fields: Fields = ()
    is_quiet: bool = False
    reason_id: str = "action-reason"


def log_path(run_id: UUID) -> str:
    """A run's whole log."""
    return f"{run_path(run_id)}/log"


def task_name(kind: str, partition: str | None, route: str | None) -> str:
    """What a task is called: its kind, and the route it delivers to or the slice it works on."""
    if route is not None:
        return f"Deliver to {route}" + (f", {partition}" if partition else "")
    name = KIND_NAMES.get(kind, kind)
    return f"{name} {partition}" if partition else name


# -- the overview ---------------------------------------------------------------


@dataclass(frozen=True)
class Tile:
    """One of the overview's numbers: what it counts, its value, and its name for tests and styles."""

    name: str
    value: str
    label: str


@dataclass(frozen=True)
class FailedLine:
    """A run that failed lately, as the overview lists it."""

    flow: str
    failed_at: str
    href: str


@dataclass(frozen=True)
class WaitingLine:
    """A line of the waiting work: what waits, and how many."""

    what: str
    count: int


@dataclass(frozen=True)
class LookLine:
    """A line of what needs a look: what, with the page to look on for who may open it, and how many."""

    what: Link
    count: int


@dataclass(frozen=True)
class OverviewView:
    """The overview: its numbers, today's records, what needs a look, the runs that failed lately, the waiting work."""

    shell: Shell
    tiles: tuple[Tile, ...]
    failed: tuple[FailedLine, ...]
    waiting: tuple[WaitingLine, ...]
    nothing_yet: str | None
    records: tuple[Tile, ...]
    look: tuple[LookLine, ...]


def overview_view(who: Who, overview: Overview, records: tuple[Tile, ...], look: tuple[LookLine, ...]) -> OverviewView:
    """The overview for `who`, with today's records and what needs a look; it says nothing is there yet while no worker, run or waiting work is."""
    tiles = (
        Tile("failed-runs", str(overview.failed_runs), "runs failed in the last 24 hours"),
        Tile("workers", f"{overview.workers_alive} of {overview.workers_all}", "workers alive"),
        Tile("waiting", str(overview.waiting_total), "tasks waiting"),
    )
    waiting = [WaitingLine(f"{KIND_NAMES[kind]} tasks", count) for kind, count in overview.waiting.items()]
    waiting.append(WaitingLine("Whole deliveries on hold", overview.on_hold))
    empty = not (overview.workers_all or overview.waiting_total or overview.failed_runs or overview.on_hold)
    return OverviewView(
        shell=shell(who, current=OVERVIEW_PATH, heading="Overview", path=OVERVIEW_PATH, tabs=OVERVIEW_TABS),
        tiles=tiles,
        failed=tuple(FailedLine(run.flow, when(run.failed_at), run_path(run.id)) for run in overview.failed_lately),
        waiting=tuple(waiting),
        nothing_yet=NOTHING_YET if empty else None,
        records=records,
        look=look,
    )


# -- the runs ---------------------------------------------------------------------


@dataclass(frozen=True)
class RunLine:
    """A run as a table row shows it."""

    flow: str
    href: str
    started_at: str
    started_by: str
    state: str
    took: str
    tasks_done: int
    tasks_failed: int


@dataclass(frozen=True)
class Choice:
    """An option of a filter's list, and whether it is the one chosen."""

    value: str
    text: str
    is_chosen: bool


@dataclass(frozen=True)
class RunsView:
    """The runs: the filter, a page of runs, and the links to older runs and back to the newest."""

    shell: Shell
    flows: tuple[Choice, ...]
    states: tuple[Choice, ...]
    runs: tuple[RunLine, ...]
    older: Link | None
    newest: Link | None
    run_now: ActionForm | None = None
    alert: str | None = None
    empty: str = "No run matches."


def run_line(run: RunRow, now: datetime) -> RunLine:
    """A run's row."""
    return RunLine(
        flow=run.flow,
        href=run_path(run.id),
        started_at=when(run.started_at),
        started_by=STARTED_BY.get(run.started_by, run.started_by),
        state=run.state,
        took=lasted(run.took(now)) if run.has_ended else f"{lasted(run.took(now))} so far",
        tasks_done=run.tasks_done,
        tasks_failed=run.tasks_failed,
    )


def runs_view(  # noqa: PLR0913  # who, the page read, when, how it was asked for, and a refusal
    who: Who,
    page: RunsPage,
    now: datetime,
    *,
    flows: Sequence[str],
    narrowed: RunsFilter,
    before: str,
    alert: str | None = None,
) -> RunsView:
    """The runs page for `who`, narrowed as asked, at the page that started `before` (empty for the newest).

    Narrowed to one flow, it has Run now for a role that may start runs; `alert` is a refused action's text.
    """
    filter_fields: Fields = ((FLOW_FIELD, narrowed.flow or ""), (STATE_FIELD, narrowed.state or ""))
    older = (
        None
        if page.older is None
        else Link("Older runs", address(RUNS_PATH, (*filter_fields, (BEFORE_FIELD, page.older.text()))))
    )
    any_flow = Choice("", "Any flow", narrowed.flow is None)
    any_state = Choice("", "Any state", narrowed.state is None)
    return RunsView(
        shell=shell(
            who, current=RUNS_PATH, heading="Runs", path=RUNS_PATH, fields=(*filter_fields, (BEFORE_FIELD, before))
        ),
        flows=(any_flow, *(Choice(name, name, name == narrowed.flow) for name in flows)),
        states=(any_state, *(Choice(state, state, state == narrowed.state) for state in STATES)),
        runs=tuple(run_line(run, now) for run in page.runs),
        older=older,
        newest=Link("Newest runs", address(RUNS_PATH, filter_fields)) if before else None,
        run_now=ActionForm(RUN_NOW_PATH, "Run now", flow=narrowed.flow, asks_reason=who.protected)
        if narrowed.flow is not None and who.may(Action.RUN_FLOWS)
        else None,
        alert=alert,
    )


# -- a run --------------------------------------------------------------------------


@dataclass(frozen=True)
class TaskLine:
    """A task as its run's page shows it; `one_line` is the text of a plan done at its first try, `waiting` what it waits for."""

    name: str
    href: str
    state: str
    tries: int
    records: str
    error: str
    one_line: str | None
    waiting: str | None = None


@dataclass(frozen=True)
class GroupView:
    """A run's tasks of one kind."""

    kind: str
    heading: str
    tasks: tuple[TaskLine, ...]


@dataclass(frozen=True)
class Fact:
    """A fact of a header: its name and its value."""

    name: str
    value: str


@dataclass(frozen=True)
class RunView:
    """A run: its facts, its state, the link to its whole log, and its tasks grouped by kind."""

    shell: Shell
    state: str
    facts: tuple[Fact, ...]
    log: Link
    groups: tuple[GroupView, ...]
    cancel: ActionForm | None = None
    alert: str | None = None
    empty: str = "This run has no task yet."


def _run_crumbs(run: RunRow) -> tuple[Link, ...]:
    """The breadcrumbs to a run: the runs, then the run."""
    return (Link("Runs", RUNS_PATH), Link(f"{run.flow} {when(run.started_at)}", run_path(run.id)))


def run_facts(run: RunRow, now: datetime) -> tuple[Fact, ...]:
    """What a run's header says besides its state."""
    return (
        Fact("Started", when(run.started_at)),
        Fact("Started by", STARTED_BY.get(run.started_by, run.started_by)),
        Fact("Took" if run.has_ended else "Running for", lasted(run.took(now))),
        Fact("Code version", run.code_version or "–"),
    )


def waiting_for(task: TaskRow) -> str | None:
    """What a waiting task waits for, when it is a budget: "waiting for budget shop-api until 2026-12-21 14:05:00 UTC"."""
    if task.state != "waiting" or task.waits_for_budget is None or task.not_before is None:
        return None
    return f"waiting for budget {task.waits_for_budget} until {when(task.not_before)}"


def task_line(task: TaskRow, run_id: UUID) -> TaskLine:
    """A task's row on its run's page."""
    return TaskLine(
        name=task_name(task.kind, task.partition, task.route),
        href=task_path(run_id, task.id),
        state=task.state,
        tries=task.tries,
        records="–" if task.records is None else str(task.records),
        error=task.error or "",
        one_line="Planned the run at its first try" if task.is_one_line else None,
        waiting=waiting_for(task),
    )


def _cancel_form(who: Who, run: RunRow) -> ActionForm | None:
    """Cancel run, for a queued or running run other than a day's, when `who` may cancel runs."""
    if run.state not in ("queued", "running") or run.started_by == "day" or not who.may(Action.RUN_FLOWS):
        return None
    return ActionForm(cancel_path(run.id), "Cancel run", version=run.row_version, asks_reason=who.protected)


def run_view(who: Who, detail: RunDetail, now: datetime, alert: str | None = None) -> RunView:
    """A run's page for `who`, with a refused action's text if any."""
    run = detail.run
    groups = tuple(
        GroupView(group.kind, KIND_NAMES[group.kind], tuple(task_line(task, run.id) for task in group.tasks))
        for group in detail.groups
    )
    return RunView(
        shell=shell(
            who,
            current=RUNS_PATH,
            heading=f"{run.flow}, run of {when(run.started_at)}",
            path=run_path(run.id),
            crumbs=_run_crumbs(run),
        ),
        state=run.state,
        facts=run_facts(run, now),
        log=Link("Whole log", log_path(run.id)),
        groups=groups,
        cancel=_cancel_form(who, run),
        alert=alert,
    )


# -- a task and the logs ---------------------------------------------------------------


@dataclass(frozen=True)
class AttemptLine:
    """An attempt of a task, as its page shows it."""

    number: int
    started_at: str
    took: str
    outcome: str
    error: str


@dataclass(frozen=True)
class LineView:
    """A log line as a page shows it: when, its level, the task that logged it and where, and its text."""

    logged_at: str
    level: str
    is_problem: bool
    task: Link
    attempt: int
    message: str


@dataclass(frozen=True)
class TaskView:
    """A task: its facts, its attempts, a page of its record keys and a page of its own log."""

    shell: Shell
    state: str
    facts: tuple[Fact, ...]
    attempts: tuple[AttemptLine, ...]
    keys: tuple[str, ...]
    more_keys: Link | None
    lines: tuple[LineView, ...]
    more_lines: Link | None
    retry: ActionForm | None = None
    alert: str | None = None
    keys_note: str = "Record keys only; the records' values are not shown."
    no_keys: str = "This task read or sent no record."
    no_lines: str = "This task's code logged nothing."


def line_view(line: LogLineRow, run_id: UUID) -> LineView:
    """A log line, leading to the task that logged it."""
    return LineView(
        logged_at=when(line.logged_at),
        level=line.level,
        is_problem=line.is_problem,
        task=Link(task_name(line.task_kind, line.partition, line.route), task_path(run_id, line.task_id)),
        attempt=line.attempt,
        message=line.message,
    )


@dataclass(frozen=True)
class TaskPages:
    """What a task's page was asked for: where its keys and its log start, as given in the address."""

    keys: str = ""
    after: str = ""


def is_retried_by_hand(run: RunRow, task: TaskRow) -> bool:
    """Whether a retry can requeue the task: a failed deliver task, or a failed seal task of a day's run still open."""
    if task.state != "failed":
        return False
    return task.kind == "deliver" or (task.kind == "seal" and run.started_by == "day" and run.state == "running")


def _retry_form(who: Who, run: RunRow, task: TaskRow) -> ActionForm | None:
    """Retry, for a task a retry can requeue, when `who` may retry tasks."""
    if not is_retried_by_hand(run, task) or not who.may(Action.RETRY_TASKS):
        return None
    return ActionForm(retry_path(run.id, task.id), "Retry", version=task.row_version, asks_reason=who.protected)


def task_view(  # noqa: PLR0913  # who, the four things read, and a refusal
    who: Who, detail: TaskDetail, keys: KeysPage, log: LogPage, asked: TaskPages, alert: str | None = None
) -> TaskView:
    """A task's page for `who`, with a refused action's text if any."""
    run, task = detail.run, detail.task
    path = task_path(run.id, task.id)
    more_keys = (
        None
        if keys.next is None
        else Link("More keys", address(path, ((KEYS_FIELD, keys.next.text()), (AFTER_FIELD, asked.after))))
    )
    more_lines = (
        None
        if log.following is None
        else Link("More lines", address(path, ((KEYS_FIELD, asked.keys), (AFTER_FIELD, log.following.text()))))
    )
    name = task_name(task.kind, task.partition, task.route)
    return TaskView(
        shell=shell(
            who,
            current=RUNS_PATH,
            heading=name,
            path=path,
            crumbs=(*_run_crumbs(run), Link(name, path)),
            fields=((KEYS_FIELD, asked.keys), (AFTER_FIELD, asked.after)),
        ),
        state=task.state,
        facts=(Fact("Tries", str(task.tries)), Fact("Records", "–" if task.records is None else str(task.records))),
        attempts=tuple(
            AttemptLine(
                each.attempt,
                when(each.started_at),
                lasted(each.took),
                each.outcome,
                ": ".join(part for part in (each.error_class, each.error_message) if part),
            )
            for each in detail.attempts
        ),
        keys=keys.keys,
        more_keys=more_keys,
        lines=tuple(line_view(line, run.id) for line in log.lines),
        more_lines=more_lines,
        retry=_retry_form(who, run, task),
        alert=alert,
    )


@dataclass(frozen=True)
class LogView:
    """A run's whole log: the narrowing links, a page of lines and the link to the next."""

    shell: Shell
    narrowing: tuple[MenuItem, ...]
    lines: tuple[LineView, ...]
    more_lines: Link | None
    empty: str = "No line to show."


def log_view(who: Who, log: RunLog, *, problems_only: bool, after: str) -> LogView:
    """A run's whole log for `who`, narrowed to warnings and errors when asked."""
    run = log.run
    path = log_path(run.id)
    narrowed: Fields = ((PROBLEMS_FIELD, "1" if problems_only else ""),)
    following = log.page.following
    return LogView(
        shell=shell(
            who,
            current=RUNS_PATH,
            heading=f"Log of {run.flow}, run of {when(run.started_at)}",
            path=path,
            crumbs=(*_run_crumbs(run), Link("Whole log", path)),
            fields=(*narrowed, (AFTER_FIELD, after)),
        ),
        narrowing=(
            MenuItem("All lines", path, not problems_only),
            MenuItem("Warnings and errors only", address(path, ((PROBLEMS_FIELD, "1"),)), problems_only),
        ),
        lines=tuple(line_view(line, run.id) for line in log.page.lines),
        more_lines=None
        if following is None
        else Link("More lines", address(path, (*narrowed, (AFTER_FIELD, following.text())))),
    )
