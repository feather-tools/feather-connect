"""The dashboard's Sync by ID pages (issue #208, openspec/changes/sync-by-id), as an operator sees them in
the browser: the form at /data/<dataset>/sync with the syncs made below it, and a sync's answers at
/data/<dataset>/syncs/<id>.

The dashboard is the scenario's own server, the one the scenario's engine runs
(pages/scenario_engine.py), so the page and the worker read the same orders.

What the pages hold (the #208 contract, mockups option B):

- The form: a box "Record ids", a box "Force push", a group "Routes to force push to" of one box per
  route (its value the route's name, every one ticked), a field "Reason" and a button "Sync". It posts to
  its own address with a hidden `request`, the sync's id, made when the page is drawn; a sync is answered
  303 to its answers page, and the same `request` sent again goes to the same page. A refusal is the form
  again, 400, with an alert.
- Below the form, a table captioned "Recent syncs": Asked (a link to the answers), By, Ids, Force push,
  Answers ("1 changed").
- The answers page: a table captioned "Answers": Id, Answer, Sent to ("<route>: <how>" joined by "; ").
  While an id waits the page refreshes itself; the steps read it again each second.

Every path, label, caption, column and text the steps rely on lives here; the steps only ask questions.
"""

import time
from urllib.parse import quote, urljoin, urlparse

from playwright.sync_api import Error as PlaywrightError

from pages.connection_pages import OPERATOR, DashboardScreen
from pages.record_sync import local_route

SYNC_PATH = "/data/%s/sync"
ANSWERS_PATH = "/data/%s/syncs/"
IDS_FIELD = "Record ids"
FORCE = "Force push"
ROUTES_GROUP = "Routes to force push to"
REASON_FIELD = "Reason"
SYNC = "Sync"
REFUSED_STATUS = 400
SENT_ON = 303

# What a refusal's alert names (lower case: the alert is read in lower case).
AT_MOST_100 = ("at most 100 ids", "split the list")
NEEDS_A_REASON = ("a force push needs a reason",)

RECENT_CAPTION = "Recent syncs"
RECENT_COLUMNS = {"asked": "Asked", "by": "By", "ids": "Ids", "answers": "Answers"}
ANSWERS_CAPTION = "Answers"
ANSWER_COLUMNS = {"id": "Id", "answer": "Answer", "sent to": "Sent to"}

# An answer's text, as the cell starts (a changed or deleted record adds " in version N").
CHANGED = "Changed and sent"
NO_CHANGE = "No change"
SENT_AGAIN = "No change, sent again"
DELETED = "Not found: it was here before, so it's now deleted"
NOT_FOUND = "Not found"
WAITING_AFTER_FAILURE = "Waiting: the source failed, tried again at"
# How a route was sent the record, in the cell "Sent to".
SENT, PAUSED, HELD = "sent", "waits, paused until", "waits for approval"
ROUTES_APART, ROUTE_AND_HOW = "; ", ": "
ONE_CHANGED = "1 changed"

ANSWERED_WITHIN_S = 60  # a seal, then a worker's delivery
POLL_S = 1.0


def sync_path(dataset):
    return SYNC_PATH % quote(dataset)


def _sent_to(text):
    """The cell "Sent to" as {route: how}: 'warehouse: sent; crm: sent'."""
    pairs = [part.split(ROUTE_AND_HOW, 1) for part in text.split(ROUTES_APART) if part.strip()]
    return {local_route(pair[0].strip()): pair[1].strip() if len(pair) > 1 else "" for pair in pairs}


class SyncPage(DashboardScreen):
    """A dataset's Sync by ID form, its recent syncs and a sync's answers, in the operator's browser."""

    def __init__(self, world_, dashboard):
        super().__init__(world_)
        self.dashboard = dashboard
        self.answers_url = None  # the answers page the last sync led to
        self.second_answer = None  # (status, where it led) of the same form sent again

    def _signed_in(self):
        if self.who not in self.world.pages:
            self.dashboard.sign_in_operator()

    @staticmethod
    def user_name():
        """The name the operator signed in with, as the pages show who asked."""
        return OPERATOR[0]

    # -- the form ---------------------------------------------------------------------------------

    def open(self, dataset):
        self._signed_in()
        self._open(sync_path(dataset))

    def _button(self):
        return self.page.get_by_role("main").get_by_role("button", name=SYNC, exact=True)

    def _fill(self, dataset, ids, force=False, routes=None, reason=None):
        """The form opened and filled: the ids one per line, the force push and its routes and reason as given."""
        self.open(dataset)
        self.page.get_by_label(IDS_FIELD, exact=True).fill("\n".join(str(each) for each in ids))
        if force:
            self.page.get_by_label(FORCE, exact=True).check()
        if routes is not None:
            for box in self.page.get_by_role("group", name=ROUTES_GROUP).get_by_role("checkbox").all():
                box.set_checked(local_route(box.get_attribute("value") or "") in routes)
        if reason is not None:
            self.page.get_by_label(REASON_FIELD, exact=True).fill(reason)

    def _press_sync(self, dataset):
        self._follow(self._button(), "buttons %r" % SYNC)
        if urlparse(self.page.url).path.startswith(ANSWERS_PATH % quote(dataset)):
            self.answers_url = self.page.url

    def sync(self, dataset, ids, force=False, routes=None, reason=None):
        """The ids synced on the dataset's page; a force push to `routes` (local names) with `reason`, when asked."""
        self._fill(dataset, ids, force, routes, reason)
        self._press_sync(dataset)

    def sync_sent_twice(self, dataset, order_id):
        """The order synced, then the same form sent again as a reload of the page would."""
        self._fill(dataset, [order_id])
        form = self._button().locator("xpath=ancestor::form")
        fields = dict(form.evaluate("form => Array.from(new FormData(form).entries())"))
        action = urljoin(self.page.url, form.evaluate("form => form.getAttribute('action') || ''"))
        self._press_sync(dataset)
        again = self.page.request.post(action, form=fields, max_redirects=0)
        self.second_answer = (again.status, urljoin(action, again.headers.get("location", "")))

    def sent_again_problem(self):
        """Why the form sent again was not led to the first sync's answers, if it was not."""
        status, led_to = self.second_answer
        if status == SENT_ON and self.answers_url and urlparse(led_to).path == urlparse(self.answers_url).path:
            return None
        return "the form sent again was answered %d, leading to %s, not to %s" % (status, led_to, self.answers_url)

    def refused_problem(self, words):
        return self._refused_saying(REFUSED_STATUS, words)

    def refused_at_most_100_problem(self):
        return self.refused_problem(AT_MOST_100)

    def refused_needs_a_reason_problem(self):
        return self.refused_problem(NEEDS_A_REASON)

    # -- the answers ----------------------------------------------------------------------------

    def _answer_row(self, order_id):
        """The order's row of the answers, or None; also None when the page refreshed itself while it was read."""
        try:
            rows = self._rows(ANSWERS_CAPTION, ANSWER_COLUMNS) or []
        except PlaywrightError:
            return None
        return next((row for row in rows if row["id"] == str(order_id)), None)

    def _fresh_answer_row(self, order_id):
        """The answers page read again, and the order's row of it; None when its own refresh got in the way."""
        try:
            self._go(self.answers_url)
        except PlaywrightError:
            return None
        return self._answer_row(order_id)

    def _answered_problem(self, order_id, accepts, what):
        """Why the answers page does not come to show the order's row as `accepts(answer, sent_to)` wants, if not."""
        if self.answers_url is None:
            return "the sync led to no answers page: %s" % self.where()
        deadline = time.monotonic() + ANSWERED_WITHIN_S
        while True:
            row = self._fresh_answer_row(order_id)
            if row is not None and accepts(row["answer"], _sent_to(row["sent to"])):
                return None
            if time.monotonic() > deadline:
                return "order %s is not answered %s within %d s: %r at %s" % (
                    order_id, what, ANSWERED_WITHIN_S, row, self.where())  # fmt: skip
            time.sleep(POLL_S)

    def changed_problem(self, order_id, routes):
        """Answered changed and sent, sent to every one of `routes`."""
        return self._answered_problem(
            order_id, lambda answer, sent: answer.startswith(CHANGED) and all(sent.get(r) == SENT for r in routes),
            "changed and sent to %s" % ", ".join(routes))  # fmt: skip

    def changed_but_paused_problem(self, order_id, sent_to, paused):
        """Answered changed and sent, sent to `sent_to` and waiting on the paused route `paused`."""
        return self._answered_problem(
            order_id,
            lambda answer, sent: answer.startswith(CHANGED) and sent.get(sent_to) == SENT
            and sent.get(paused, "").startswith(PAUSED),
            "changed and sent to %s, waiting on the paused %s" % (sent_to, paused))  # fmt: skip

    def no_change_problem(self, order_id):
        return self._answered_problem(order_id, lambda answer, sent: answer == NO_CHANGE and not sent, "no change")

    def sent_again_to_problem(self, order_id, route):
        """Answered no change, sent again to `route` only."""
        return self._answered_problem(
            order_id, lambda answer, sent: answer == SENT_AGAIN and sent == {route: SENT},
            "no change, sent again to %s" % route)  # fmt: skip

    def waits_for_approval_problem(self, order_id, route):
        """Answered no change, sent again, and waiting for approval on `route`."""
        return self._answered_problem(
            order_id, lambda answer, sent: answer == SENT_AGAIN and sent.get(route) == HELD,
            "no change, waiting for approval on %s" % route)  # fmt: skip

    def deleted_problem(self, order_id):
        return self._answered_problem(order_id, lambda answer, sent: answer.startswith(DELETED), "deleted")

    def not_found_problem(self, order_id):
        return self._answered_problem(order_id, lambda answer, sent: answer == NOT_FOUND and not sent, "not found")

    def waiting_after_failure_problem(self, order_id):
        return self._answered_problem(
            order_id, lambda answer, sent: answer.startswith(WAITING_AFTER_FAILURE), "waiting, the source failed")

    # -- the syncs made -------------------------------------------------------------------------

    def open_syncs(self, dataset):
        """The dataset's Sync by ID page, whose table lists the syncs made."""
        self.open(dataset)

    def _listed(self, order_id):
        rows = self._rows(RECENT_CAPTION, RECENT_COLUMNS) or []
        return [row for row in rows if row["ids"] == str(order_id)]

    def listed_problem(self, order_id):
        """Why the syncs made do not list one sync of the order, by the operator, with one changed, if they do not."""
        rows = self._listed(order_id)
        if len(rows) == 1 and rows[0]["by"] == self.user_name() and ONE_CHANGED in rows[0]["answers"]:
            return None
        return "expected one sync of %s by %s with %r in %r: %r at %s" % (
            order_id, self.user_name(), ONE_CHANGED, RECENT_CAPTION, rows, self.where())  # fmt: skip

    def open_listed(self, order_id):
        """The answers of the sync of the order, from its row's link."""
        row = self._table(RECENT_CAPTION).locator("tbody tr").filter(has_text=str(order_id))
        self._follow(row.get_by_role("link"), "links to the sync of %s" % order_id)
        self.answers_url = self.page.url
