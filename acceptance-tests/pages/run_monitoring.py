"""The run-monitoring scenarios' pages: the overview's numbers, the runs, a run, a task and a run's
log, as a signed-in user sees them in the browser; and the engine's work behind them.

The runs, tasks, attempts, records and log lines a scenario needs are made by
support/engine_work.py on the run's database, through the product's own engine and its own
`PackageLog` (so a secret in a log line is masked the real way). Before a scenario's first work,
the default tenant's runs, tasks, attempts, log lines and workers are removed, so the overview's
numbers are exactly what the scenario made. Every route, selector and text the steps rely on
lives here; the steps only ask questions.
"""

import json
import re
import shutil
import subprocess
import tempfile
import time
from urllib.parse import urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from support import stack, world
from support.presses import press_twice

ENGINE_WORK = stack.ACCEPTANCE / "support" / "engine_work.py"

OVERVIEW_PATH = "/"
RUNS_PATH = "/runs"
OTHER_TENANT = "other-org"

# The overview's numbers and lists.
TILE_VALUE = "li.tile[data-tile=%s] .tile-value"
FAILED_RUNS, WORKERS, WAITING = "failed-runs", "workers", "waiting"
FAILED_LATELY_LINKS = "ul.failed-lately li a"
WAITING_WORK = "Waiting work"
WAITING_KINDS = {"plan": "Plan tasks", "read": "Read tasks", "seal": "Seal tasks", "deliver": "Deliver tasks"}

# The runs.
RUN_LINKS = "#runs table tbody tr td:first-child a"
OLDER_RUNS = "a[rel=next]"
FLOW_FILTER, STATE_FILTER, SHOW = "#flow-filter", "#state-filter", "Show"

# A run.
STATE_BADGE = ".run-state .badge"
GROUP = "#run-tasks section.task-group:has(h2:text-is('%s'))"
ONE_LINE = "p.one-line"
PLANNED_AT_FIRST_TRY = "Planned the run at its first try"
TASK_ROWS = "table tbody tr"
TASK_COLUMNS = ("task", "state", "tries", "records", "error")
# A task waiting for a budget (call-budgets, design decision 8): "waiting for budget shop-api until <time>", the
# time as the pages show times ("2026-12-22 00:00:00 UTC"), its date and seconds optional here.
WAITING_FOR_BUDGET = re.compile(
    r"waiting for budget (?P<budget>\S+) until (?:\d{4}-\d{2}-\d{2} )?(?P<clock>\d{2}:\d{2})(?::\d{2})?(?: UTC)?"
)

# A task.
ATTEMPT_ROWS = "#task-attempts table tbody tr"
ATTEMPT_COLUMNS = ("try", "started", "took", "outcome", "error")
KEYS = "ul.keys li code"
MORE_KEYS = "More keys"
MORE_LINES = "More lines"
VALUE_OF = "value of "  # the start of every stored record's other field (engine_work.py `records`)
MASK = "****"  # fcon_sdk.boundary.secrets.MASK

# A log, on a task's page or a run's.
LOG_LINES = "ol.log li.log-line"
LOG_MESSAGE = ".log-message"
LOG_TASK = "a.log-task"
PROBLEMS_ONLY = "Warnings and errors only"

# Reload and its busy state (static/fcon.js).
RELOAD = "form.reload button"
RELOAD_TEXT = "Reload"
BUSY_TEXT = "Loading…"
SCRIPT = "**/static/fcon.js"  # the page's one script, which holds back a second press


def run_path(run_id):
    return "%s/%s" % (RUNS_PATH, run_id)


def task_path(run_id, task_id):
    return "%s/tasks/%s" % (run_path(run_id), task_id)


def log_path(run_id):
    return "%s/log" % run_path(run_id)


def _words(text):
    return " ".join(text.split())


class RunMonitoring:
    def __init__(self, world_, user_commands):
        self.world = world_
        self.user_commands = user_commands
        self.cleaned = False
        self.runs = {}  # name the scenario gives a run -> its id
        self.tasks = {}  # (run name, kind) -> task id
        self.order = []  # run ids in the order made: newest last
        self.requests = []
        self.busy = None
        self.answered = None
        self.opened_in = None

    # -- the engine's work -----------------------------------------------------------------

    def _work(self, what, asked):
        """support/engine_work.py on the run's database: what it answered."""
        if not self.cleaned:
            self.cleaned = True
            self._work("clean-engine", {})
        asked = {"database_url": self.world.product_database_url(), **asked}
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "python", str(ENGINE_WORK), what]
        done = subprocess.run(  # noqa: S603 - our own uv, our own script
            command, cwd=tempfile.gettempdir(), env=stack.fcon_environment({"PYTHONIOENCODING": "utf-8"}),
            input=json.dumps(asked), capture_output=True, text=True, encoding="utf-8",
            timeout=stack.COMMAND_TIMEOUT_S,
        )  # fmt: skip
        if done.returncode != 0:
            raise AssertionError("engine_work.py %s failed:\n%s%s" % (what, done.stdout, done.stderr))
        return json.loads(done.stdout)

    def run_of(self, flow, state, started_minutes_ago=1, ended_minutes_ago=None, name=None):
        """A run of the flow in that state, started and ended that many minutes ago: its id."""
        asked = {"flow": flow, "state": state, "started_minutes_ago": started_minutes_ago}
        if ended_minutes_ago is not None:
            asked["ended_minutes_ago"] = ended_minutes_ago
        run_id = self._work("flow-run", asked)["run_id"]
        self.runs[name or "%s %s %d" % (flow, state, len(self.order))] = run_id
        self.order.append(run_id)
        return run_id

    def task_of(self, run_id, kind, attempts, route=None):
        """A task of the run, its attempts played as engine_work.py `task` takes them: its id."""
        asked = {"run_id": run_id, "kind": kind, "attempts": attempts}
        if route is not None:
            asked["route"] = route
        task_id = self._work("task", asked)["task_id"]
        self.tasks[(run_id, kind)] = task_id
        return task_id

    def play(self, task_id, kind, attempts):
        """The task's attempts played, as `task_of` plays them."""
        self._work("attempts", {"task_id": task_id, "kind": kind, "attempts": attempts})

    def records_of(self, task_id, keys):
        """The read's records, one per key, stored as the read wrote them."""
        self._work("records", {"task_id": task_id, "dataset": "orders-read", "keys": keys})

    def live_worker(self):
        self._work("live-worker", {})

    def worker_running_hosts(self, isolation):
        """A live worker running its package hosts as `isolation` says (host-isolation): its id."""
        return self._work("live-worker", {"isolation": isolation})["worker_id"]

    def stop_worker(self, worker_id):
        """The worker marked stopped, so no later page counts it."""
        self._work("stopped-worker", {"worker_id": worker_id})

    def waiting_reads(self, flow, count):
        self._work("waiting-reads", {"flow": flow, "count": count})

    def other_tenant_run(self, flow):
        """A run of the flow in a tenant of its own: its id."""
        return self._work("other-tenant-run", {"tenant": OTHER_TENANT, "flow": flow, "state": "succeeded"})["run_id"]

    def change_state(self, run_id, state):
        self._work("run-state", {"run_id": run_id, "state": state})

    # -- the browser ------------------------------------------------------------------------

    @property
    def page(self) -> Page:
        if world.THE_USER not in self.world.pages:
            return self.world.signed_in(world.THE_USER, *self.user_commands.administrator())
        return self.world.signed_in(world.THE_USER)

    def where(self):
        return "%s (title %r)" % (self.page.url, self.page.title())

    def _path(self):
        return urlparse(self.page.url).path

    def _open(self, path):
        response = self.page.goto(path)
        if response is None or response.status != 200:
            raise AssertionError("%s answered %s" % (path, response.status if response else "nothing"))

    def _follow(self, locator, what):
        if locator.count() != 1:
            raise AssertionError("%d links %s (expected 1) at %s" % (locator.count(), what, self.where()))
        with self.page.expect_navigation():
            locator.click()

    def signed_in_address_of_run(self, run_id):
        """The address of the run, for the user's browser, signed in first."""
        _ = self.page
        return run_path(run_id)

    # The overview.

    def open_overview(self):
        self._open(OVERVIEW_PATH)

    def tile(self, name):
        """The value the overview's tile shows."""
        return _words(self.page.locator(TILE_VALUE % name).inner_text())

    def waiting_by_kind(self):
        """The waiting work table: {kind: count} for the four kinds of task."""
        table = self.page.get_by_role("region", name=WAITING_WORK)
        counts = {}
        for kind, text in WAITING_KINDS.items():
            row = table.get_by_role("row").filter(has=self.page.get_by_role("rowheader", name=text, exact=True))
            counts[kind] = int(row.get_by_role("cell").inner_text())
        return counts

    def open_failed_lately(self, run_id):
        """Follows the overview's link to that run among the runs that failed lately."""
        links = self.page.locator(FAILED_LATELY_LINKS).and_(self.page.locator("[href='%s']" % run_path(run_id)))
        self._follow(links, "to run %s among the runs that failed lately" % run_id)

    # The runs.

    def open_runs(self):
        self._open(RUNS_PATH)

    def listed_runs(self):
        """The ids of the runs the page lists, top to bottom."""
        return [href.rsplit("/", 1)[-1] for href in
                self.page.locator(RUN_LINKS).evaluate_all("links => links.map(a => a.getAttribute('href'))")]  # fmt: skip

    def go_to_older_runs(self):
        self._follow(self.page.locator(OLDER_RUNS), "to older runs")

    def has_older_runs(self):
        return self.page.locator(OLDER_RUNS).count() > 0

    def narrow(self, flow, state):
        self.page.locator(FLOW_FILTER).select_option(flow)
        self.page.locator(STATE_FILTER).select_option(state)
        with self.page.expect_navigation():
            self.page.get_by_role("button", name=SHOW, exact=True).click()

    # A run.

    def open_run(self, run_id):
        self._open(run_path(run_id))
        self.opened_in = run_id

    def at_run(self, run_id):
        """(yes?, why): the page is that run's."""
        return self._path() == run_path(run_id), "at %s, not the run %s" % (self.where(), run_id)

    def run_state(self):
        return _words(self.page.locator(STATE_BADGE).inner_text())

    def _group(self, kind):
        return self.page.locator(GROUP % kind.capitalize())

    def one_lines(self, kind):
        """The texts of the group's one-line tasks."""
        return [_words(text) for text in self._group(kind).locator(ONE_LINE).all_inner_texts()]

    def planned_in_one_line(self):
        """(yes?, why): the plan shows as the one line saying it planned the run, with no row."""
        lines, rows = self.one_lines("plan"), self.task_rows("plan")
        return lines == [PLANNED_AT_FIRST_TRY] and not rows, "the plan shows %r and rows %r" % (lines, rows)

    def task_rows(self, kind):
        """The group's task rows, each {column: text}."""
        rows = []
        for row in self._group(kind).locator(TASK_ROWS).all():
            cells = [_words(text) for text in row.locator("td").all_inner_texts()]
            rows.append(dict(zip(TASK_COLUMNS, cells, strict=True)))
        return rows

    def budget_waits(self, kind):
        """What the group's tasks waiting for a budget say: (budget, "HH:MM" of the time it waits until) of each."""
        text = _words(self._group(kind).inner_text())
        return [(found["budget"], found["clock"]) for found in WAITING_FOR_BUDGET.finditer(text)]

    def reload(self):
        with self.page.expect_navigation():
            self.page.locator(RELOAD).click()

    # A task.

    def open_task(self, run_id, task_id):
        self._open(task_path(run_id, task_id))

    def attempts(self):
        """The task's attempts, each {column: text}."""
        return [dict(zip(ATTEMPT_COLUMNS, [_words(text) for text in row.locator("td").all_inner_texts()], strict=True))
                for row in self.page.locator(ATTEMPT_ROWS).all()]  # fmt: skip

    def keys(self):
        return [_words(text) for text in self.page.locator(KEYS).all_inner_texts()]

    def go_to_more_keys(self):
        self._follow(self.page.get_by_role("link", name=MORE_KEYS, exact=True), "named %r" % MORE_KEYS)

    def shows_values(self):
        """(yes?, why): the page shows a stored record's value."""
        text = self.page.locator("body").inner_text()
        return VALUE_OF in text, "the page shows %r" % [line for line in text.splitlines() if VALUE_OF in line]

    def body_text(self):
        return _words(self.page.locator("body").inner_text())

    def masked_in(self, text):
        """Whether the text shows a secret as masked."""
        return MASK in text

    # A log.

    def open_log(self, run_id):
        """Opens the run's whole log: how long the page took to load, in seconds."""
        page = self.page  # signed in before the clock starts
        started = time.monotonic()
        self._open(log_path(run_id))
        page.wait_for_load_state()
        return time.monotonic() - started

    def log_messages(self):
        return [_words(text) for text in self.page.locator("%s %s" % (LOG_LINES, LOG_MESSAGE)).all_inner_texts()]

    def log_tasks(self):
        """Each line's task: (link text, the task id its link leads to)."""
        links = self.page.locator("%s %s" % (LOG_LINES, LOG_TASK))
        return [(_words(link.inner_text()), (link.get_attribute("href") or "").rsplit("/", 1)[-1]) for link in links.all()]

    def has_more_lines(self):
        return self.page.get_by_role("link", name=MORE_LINES, exact=True).count() > 0

    def go_to_more_lines(self):
        self._follow(self.page.get_by_role("link", name=MORE_LINES, exact=True), "named %r" % MORE_LINES)

    def narrow_to_problems(self):
        self._follow(self.page.get_by_role("link", name=PROBLEMS_ONLY, exact=True), "named %r" % PROBLEMS_ONLY)

    # Reload, pressed twice.

    def double_click_reload(self):
        """Opens the page afresh and double-clicks Reload as soon as it shows, with the page's script held
        back and the server's answer slowed by a second: records the requests for the page's address,
        the button's state as the first press left it, and the button once the answer came.

        Pressing as soon as the button shows is the hard case: a press that lands before the page's
        script has run is not held back by it. The script is held until the button has had half a
        second to show; a page that shows no button without its script is pressed once it has run.

        A page's state can't be read while its navigation is pending, so a listener the page runs after
        the product's own (on the window, which a submit reaches after the document) writes the button's
        state to the tab's session storage, which the answered page still has.
        """
        address, path = self.page.url, self._path()
        held = []
        self.page.route(SCRIPT, lambda route: held.append(route))
        self.page.goto(address, wait_until="commit")
        self.requests = []
        self.page.on("request", lambda request: self.requests.append(request.url)
                     if urlparse(request.url).path == path else None)  # fmt: skip

        def at_page(url):
            return urlparse(url).path == path

        def slowly(route):
            time.sleep(1)  # the answer comes late: a second press has had its chance to send
            route.continue_()

        self.page.evaluate(
            "selector => window.addEventListener('submit', () => { const b = document.querySelector(selector);"
            " sessionStorage.setItem('fcon-busy', JSON.stringify([b.textContent.trim(),"
            " b.getAttribute('aria-disabled')])); })", RELOAD)  # fmt: skip
        self.page.route(at_page, slowly)
        with self.page.expect_response(lambda response: at_page(response.url)):  # a press's answer
            try:
                self._press_twice(timeout=500)
            except PlaywrightTimeoutError:  # no button before the script: let it run, then press
                self._let_through(held)
                self._press_twice()
            self.page.unroute(SCRIPT)  # the answered page loads its script at once
            self._let_through(held)
        self.page.wait_for_load_state()
        self.page.unroute(at_page)
        recorded = self.page.evaluate("() => sessionStorage.getItem('fcon-busy')")
        self.busy = tuple(json.loads(recorded)) if recorded else (None, None)
        self.answered = _words(self.page.locator(RELOAD).inner_text())

    def _press_twice(self, timeout=None):
        """Presses Reload twice, as a hurried person does (support/presses.py)."""
        press_twice(self.page, self.page.locator(RELOAD), timeout=timeout)

    @staticmethod
    def _let_through(held):
        """Sends on the requests held back so far; one the page no longer wants is dropped."""
        while held:
            try:
                held.pop().continue_()
            except PlaywrightError:  # the page that asked for it has gone
                pass

    def busy_problems(self):
        """Why the button did not show it was busy before the answer, then come back after it."""
        problems = []
        if self.busy != (BUSY_TEXT, "true"):
            problems.append("before the answer the button read %r with aria-disabled %r" % self.busy)
        if self.answered != RELOAD_TEXT:
            problems.append("after the answer the button read %r" % self.answered)
        return problems
