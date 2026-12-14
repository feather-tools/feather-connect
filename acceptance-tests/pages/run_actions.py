"""The run actions on the dashboard's run pages, as an operator or a viewer uses them in the browser:
Run now on the runs of one flow, Cancel run on a run's page, Retry on a failed task's page.

The dashboard is the scenario's own product (pages/connection_pages.py, `Dashboard`), on the
scenario's database, where pages/run_monitoring.py makes the runs and tasks a scenario needs. Its
people are added with `fcon users add` and come already signed in.

What the pages hold (openspec/changes/run-actions, design decision 2):

- `/runs?flow=<flow>`, the runs narrowed to one flow, has a form with a button "Run now", posting
  the flow in a field `flow`; a press that works is answered with a redirect to the new run's
  page. The runs table's columns include "Started by" (`hand` for a run by hand) and "State".
- A queued or running run's page has a form with a button "Cancel run", posting the run's row
  version in a hidden field `version` to `/runs/<run>/cancel`; a failed task's page that a retry
  can requeue has a form with a button "Retry" in the same way. In a protected environment each
  form has a field labelled "Reason"; elsewhere none. A press that works is answered with a
  redirect to the run's (or the task's) page, whose state badge then reads the new state.
- A refusal is answered with the page itself, its text in an element with role="alert": status
  400 (a reason needed: the text names "reason"), 409 (changed since it was read: "someone else"
  ... "since it was read"), 403 for a viewer, who sees none of the three buttons.
- Each run and task page's state is the badge `.run-state .badge` (pages/run_monitoring.py).

Every route, label, column and text the steps rely on lives here; the steps only ask questions.
"""

import re
from urllib.parse import quote, urljoin, urlparse

import psycopg

from pages import run_monitoring as rm
from pages.connection_pages import DashboardScreen
from support.presses import answer_forms_slowly, press_twice

RUN_NOW = "Run now"
CANCEL_RUN = "Cancel run"
RETRY = "Retry"
REASON_FIELD = "Reason"
VERSION_FIELD = "version"
FORM_TOKEN_FIELD = "csrf_token"  # every form's token (fcon_server.gate)
CANCEL_PATH = "%s/cancel"  # of a run's path
STARTED_BY_HAND = "hand"
RUNS_COLUMNS = {"flow": "Flow", "started by": "Started by", "state": "State"}
RUNS_TABLE = "#runs table"

STATUSES = {"refused": 400, "not allowed": 403, "changed since read": 409}
NEEDS_A_REASON = ("reason",)
CHANGED_SINCE_READ = ("someone else", "since it was read")

# What the audit log holds of a run started by hand: an insert of the run, by the person.
RUN_TABLE = "fcon.run"
INSERT = "insert"
_USER_ID = "SELECT id FROM fcon.user WHERE name = %(name)s"
_RUN_VERSION = "SELECT row_version FROM fcon.run WHERE id = %(id)s"


def runs_of_path(flow):
    return "%s?flow=%s" % (rm.RUNS_PATH, quote(flow))


def _words(text):
    return " ".join(text.split())


class RunActions(DashboardScreen):
    """Run now, Cancel run and Retry, pressed by the person whose browser it drives."""

    def __init__(self, world_, catalog, audit_log):
        super().__init__(world_)
        self.catalog = catalog
        self.audit_log = audit_log
        self.slow = False
        self.posts = []  # the addresses of the forms the server received, in order
        self.posted_status = None  # the status a form posted without a button was answered

    def as_person(self, who):
        """From now on the pages are `who`'s: the first or the second operator."""
        self.who = who

    # -- setup ------------------------------------------------------------------------

    def record_flow(self, flow):
        """As setup: the flow, named in full ("shop-flows.prices"), recorded in a package version of its own."""
        package, _ = flow.split(".", 1)
        declared = {"package": package, "version": "1.0", "flows": [{"name": flow}], "datasets": [], "routes": []}
        result = self.catalog.record(declared)
        if not result.ended_well():
            raise AssertionError("the flow %s was not recorded: %r" % (flow, result))

    def server_slow(self):
        """From now on the server's answer to every form of the run pages comes late (support/presses.py)."""
        self.slow = True

        def at_runs(url):
            return urlparse(url).path.startswith(rm.RUNS_PATH + "/")

        answer_forms_slowly(self.page, at_runs)

    def _select_one(self, query, params):
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            row = connection.execute(query, params).fetchone()
        if row is None:
            raise AssertionError("nothing found for %s %r" % (query, params))
        return row[0]

    # -- the pages ----------------------------------------------------------------------

    def _open(self, path):
        self._go(path)
        if self.response is None or self.response.status != 200:
            raise AssertionError("%s did not open: %s" % (path, self.where()))

    def open_runs_of(self, flow):
        self._open(runs_of_path(flow))

    def open_run(self, run_id):
        self._open(rm.run_path(run_id))

    def open_task(self, run_id, task_id):
        self._open(rm.task_path(run_id, task_id))

    def state(self):
        """The state the page's badge shows."""
        badge = self.page.locator(rm.STATE_BADGE)
        return _words(badge.inner_text()) if badge.count() == 1 else None

    def runs_listed(self, flow):
        """The runs of the flow the runs page lists, each {column key: text}."""
        self.open_runs_of(flow)
        table = self.page.locator(RUNS_TABLE)
        if table.count() != 1:
            return []
        headings = [_words(text) for text in table.get_by_role("columnheader").all_inner_texts()]
        missing = [heading for heading in RUNS_COLUMNS.values() if heading not in headings]
        if missing:
            raise AssertionError("the runs table has no column %r at %s" % (missing, self.where()))
        rows = []
        for row in table.locator("tbody tr").all():
            cells = [_words(text) for text in row.locator("td").all_inner_texts()]
            rows.append({key: cells[headings.index(heading)] for key, heading in RUNS_COLUMNS.items()})
        return rows

    # -- the buttons ----------------------------------------------------------------------

    def _button(self, name):
        return self.page.locator("form").get_by_role("button", name=name, exact=True)

    def _press(self, name, reason=None):
        """Presses the button `name` in its form, the reason given in the form's Reason field when there is one."""
        button = self._button(name)
        if button.count() != 1:
            raise AssertionError("%d %r buttons (expected 1) at %s" % (button.count(), name, self.where()))
        if reason is not None:
            form = self.page.locator("form").filter(has=self.page.get_by_role("button", name=name, exact=True))
            form.get_by_label(REASON_FIELD, exact=True).fill(reason)
        self._follow(button, "%r buttons" % name)

    def run_now(self, flow):
        """Opens the runs of the flow and presses Run now."""
        self.open_runs_of(flow)
        self._press(RUN_NOW)

    def double_click_run_now(self, flow):
        """Opens the runs of the flow and presses Run now twice: records the forms the server received."""
        if not self.slow:
            raise AssertionError("the scenario did not slow the server: a double click would prove nothing")
        self.open_runs_of(flow)
        button = self._button(RUN_NOW)
        if button.count() != 1:
            raise AssertionError("%d %r buttons (expected 1) at %s" % (button.count(), RUN_NOW, self.where()))
        in_form = self.page.get_by_role("button", name=RUN_NOW, exact=True)  # relative to each form
        action = urlparse(self.page.locator("form").filter(has=in_form).evaluate("form => form.action")).path
        self.posts = []
        self.page.on("request", lambda request: self.posts.append(request.url)
                     if request.method == "POST" and urlparse(request.url).path == action else None)  # fmt: skip
        with self.page.expect_response(lambda response: urlparse(response.url).path == action) as answer:
            press_twice(self.page, button)
        self.page.wait_for_load_state()
        self.response = answer.value

    def cancel(self, run_id, reason=None, reopen=True):
        """Presses Cancel run on the run's page (opened afresh unless `reopen` is false), with the reason if given."""
        if reopen:
            self.open_run(run_id)
        self._press(CANCEL_RUN, reason)

    def retry(self, run_id, task_id, reason=None, reopen=True):
        """Presses Retry on the task's page (opened afresh unless `reopen` is false), with the reason if given."""
        if reopen:
            self.open_task(run_id, task_id)
        self._press(RETRY, reason)

    def shows_no_button(self, name):
        """Why the open page, a run's or a task's, shows the button `name`, or is not such a page at all."""
        if self.state() is None:
            return "no run or task page is open: %s" % self.where()
        count = self._button(name).count()
        return "the page shows %d %r buttons at %s" % (count, name, self.where()) if count else None

    def cancel_by_hand(self, run_id):
        """Posts the run's cancel form as the browser would, without a button: the page's form token, the run's
        row version. Keeps the status it was answered."""
        token = self.page.locator("input[name=%s]" % FORM_TOKEN_FIELD).first.get_attribute("value")
        version = self._select_one(_RUN_VERSION, {"id": run_id})
        address = urljoin(self.page.url, CANCEL_PATH % rm.run_path(run_id))
        answer = self.page.request.post(address, form={FORM_TOKEN_FIELD: token or "", VERSION_FIELD: str(version)},
                                        max_redirects=0)  # fmt: skip
        self.posted_status = answer.status
        return answer.status

    # -- what the pages say ---------------------------------------------------------------

    def state_shown_problem(self, opener, state):
        """Why the page `opener` opens does not show that state."""
        opener()
        shown = self.state()
        return None if shown == state else "the page shows the state %r, not %r, at %s" % (shown, state, self.where())

    def refused_for_no_reason(self):
        return self._refused_saying(STATUSES["refused"], NEEDS_A_REASON)

    def refused_as_changed_since_read(self):
        return self._refused_saying(STATUSES["changed since read"], CHANGED_SINCE_READ)

    def not_allowed_problem(self, status):
        return None if status == STATUSES["not allowed"] else "expected status %d, got %s" % (
            STATUSES["not allowed"], status)  # fmt: skip

    def at_new_run_problem(self, flow):
        """Why the page that answered Run now is not a run's page."""
        path = urlparse(self.page.url).path
        if not re.fullmatch(r"%s/[0-9a-f-]{36}" % re.escape(rm.RUNS_PATH), path) or self.state() is None:
            return "after Run now of %s, expected a run's page, got %s" % (flow, self.where())
        return None

    def audit_run_started_problem(self, user_name):
        """Why the audit log holds no run added by that person."""
        actor = "user:%s" % self._select_one(_USER_ID, {"name": user_name})
        records = self.audit_log.records()
        found = [r for r in records if r.get("table_name") == RUN_TABLE and r.get("action") == INSERT
                 and r.get("created_by") == actor]  # fmt: skip
        return None if found else "no run added by %s (%s); %s" % (user_name, actor, self.audit_log._show(records))
