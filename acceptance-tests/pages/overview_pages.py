"""The pages under the dashboard's Overview, as a viewer or an operator sees them in the browser: the flow
picture, the record counts, readiness, the budgets, and the search in every page's header.

The dashboard is the scenario's own product (pages/connection_pages.py, `Dashboard`), started on the scenario's
database, the one its orders were read and delivered on (pages/delivery_project.py).

What the pages hold (openspec/changes/dashboard-pages, design decisions 1, 6 and 9):

- /flow-picture: a drawing (`.picture svg`) with a box per system, dataset, flow and route. A box is a link
  (`a`), or a group (`g`) for someone who may not open its page, whose `title` is "<name>: <note>"; a route's
  note is whether it is on and its open work, "on, 1 set aside". Each step is a `path.line`.
- /record-counts: the period (`?period=today`, `24h`, or `day` with `&day=YYYY-MM-DD`), and the tables
  "By flow", "Received, by dataset" and "Sent on, by route". The period counted is said over them.
- /readiness: a table "Periods": Flow, Period starts, State and Waiting for (each dataset by its full name).
- /budgets: a table "Budgets": Budget, Used now ("100 of 100 today") and Tasks waiting.
- /search: the header's form, a field `q`; the tables "Records with exactly this key", whose records lead to
  their history, and "Names that hold these words".

Every route, caption, column and text the steps rely on lives here; the steps only ask questions.
"""

import re
from urllib.parse import parse_qs, quote, urlparse

from pages.connection_pages import DashboardScreen

PICTURE_PATH, COUNTS_PATH = "/flow-picture", "/record-counts"
READINESS_PATH, BUDGETS_PATH, SEARCH_PATH = "/readiness", "/budgets", "/search"
ROUTE_PATH, RECORD_PATH = "/routes/%s", "/data/%s/record"

BOX = ".picture svg :is(a, g):has(> title)"
SET_ASIDE = "%d set aside"

RECEIVED_CAPTION, SENT_CAPTION = "Received, by dataset", "Sent on, by route"
RECEIVED_COLUMNS = {"dataset": "Dataset", "new": "New", "changed": "Changed", "deleted": "Deleted",
                    "unchanged": "Unchanged"}  # fmt: skip
SENT_COLUMNS = {"route": "Route", "applied": "Applied", "refused": "Refused", "set aside": "Still set aside"}
SPAN = "#counted-span"
A_DAYS_SPAN = "%s 00:00:00 UTC to %s 00:00:00 UTC"

PERIODS_CAPTION = "Periods"
PERIOD_COLUMNS = {"flow": "Flow", "starts": "Period starts", "state": "State", "waiting for": "Waiting for"}
STARTS_AT = "%s 00:00:00 UTC"
WAITING = "waiting"

BUDGETS_CAPTION = "Budgets"
BUDGET_COLUMNS = {"budget": "Budget", "used": "Used now", "waiting": "Tasks waiting"}
USED_TODAY = "%d of %d today"

SEARCH_FORM = "header form[action='/search']"
RECORDS_CAPTION, NAMES_CAPTION = "Records with exactly this key", "Names that hold these words"
NAME_COLUMNS = {"name": "Name", "kind": "What it is"}
ROUTE = "route"
KEY_FIELD = "key"


def _words(text):
    return " ".join(text.split())


class FlowPicturePage(DashboardScreen):
    """/flow-picture: how the data goes, drawn."""

    def open(self):
        self._open(PICTURE_PATH)

    def _box(self, name):
        """The box of exactly this name, as a locator."""
        title = self.page.locator("title").filter(has_text=re.compile(r"^%s: " % re.escape(name)))
        return self.page.locator(BOX).filter(has=title)

    def goes_through_problem(self, *names):
        """Why the picture does not draw a box for each name, each to the right of the one before and led to by a
        line, if it does not."""
        ends = [each.split()[-2:] for each in self._lines()]
        left_edge = -1.0
        for name in names:
            box = self._box(name)
            if box.count() != 1:
                return "%d boxes named %r at %s" % (box.count(), name, self.where())
            rect = box.locator("rect")
            x, y, height = (float(rect.get_attribute(each)) for each in ("x", "y", "height"))
            if x <= left_edge:
                return "%r is not drawn after the one before it, at %s" % (name, self.where())
            if left_edge >= 0 and ["%d" % x, "%d" % (y + height / 2)] not in ends:
                return "no line leads to %r at %s: %r" % (name, self.where(), ends)
            left_edge = x
        return None

    def _lines(self):
        """The path of each line drawn; its last two numbers are where it ends."""
        return [each.get_attribute("d") for each in self.page.locator(".picture path.line").all()]

    def set_aside_problem(self, route, count):
        """Why the route's box does not say so many records are set aside."""
        note = self._box(route).locator("title").text_content() or ""
        said = SET_ASIDE % count
        return None if said in note.split(": ", 1)[-1].split(", ") else "the route's box says %r, not %r" % (note, said)

    def route_opens_problem(self, route):
        """Why the route's box is not a link to its page. Following it is the Routes pages' scenarios'."""
        box = self._box(route)
        href = box.get_attribute("href") if box.count() == 1 else None
        expected = ROUTE_PATH % quote(route)
        return None if href == expected else "the box of %r leads to %r, not %r" % (route, href, expected)


class RecordCountsPage(DashboardScreen):
    """/record-counts: the records received and sent on in a period."""

    def open_today(self):
        self._open(COUNTS_PATH)

    def open_day(self, day):
        """The counts of a day, chosen on the page's form."""
        self._open(COUNTS_PATH)
        form = self.page.locator("form.filter")
        form.get_by_label("Period").select_option(label="the day")
        form.get_by_label("Day").fill(day.isoformat())
        self._follow(form.get_by_role("button", name="Show", exact=True), "buttons 'Show'")

    def open_same_address(self):
        """The page's address, opened anew."""
        address = self.page.url
        self.page.goto("about:blank")
        self._open(address)

    def shows_day_problem(self, day, next_day):
        """Why the page does not show the counts of that day."""
        expected = A_DAYS_SPAN % (day.isoformat(), next_day.isoformat())
        said = _words(self.page.locator(SPAN).inner_text())
        return None if said.startswith(expected) else "the page counts %r, not %r, at %s" % (
            said, expected, self.where())  # fmt: skip

    def received_problem(self, dataset, **expected):
        """Why the dataset's row does not hold those numbers."""
        return self._numbers_problem(RECEIVED_CAPTION, RECEIVED_COLUMNS, "dataset", dataset, expected)

    def sent_problem(self, route, applied, refused, set_aside):
        """Why the route's row does not hold those numbers."""
        expected = {"applied": applied, "refused": refused, "set aside": set_aside}
        return self._numbers_problem(SENT_CAPTION, SENT_COLUMNS, "route", route, expected)

    def _numbers_problem(self, caption, columns, first, name, expected):
        rows = self._rows(caption, columns) or []
        row = next((each for each in rows if each[first] == name), None)
        if row is None:
            return "no row %r in the table %r at %s: %r" % (name, caption, self.where(), rows)
        shown = {key: row[key] for key in expected}
        wanted = {key: str(count) for key, count in expected.items()}
        return None if shown == wanted else "%r counts %r, not %r, at %s" % (name, shown, wanted, self.where())


class ReadinessPage(DashboardScreen):
    """/readiness: the periods each flow waits for, and why."""

    def open(self):
        self._open(READINESS_PATH)

    def waits_problem(self, flow, day, dataset):
        """Why the page does not show the day of the flow waiting for just that dataset."""
        rows = self._rows(PERIODS_CAPTION, PERIOD_COLUMNS) or []
        expected = {"flow": flow, "starts": STARTS_AT % day.isoformat(), "state": WAITING, "waiting for": dataset}
        return None if expected in rows else "expected the period %r among %r at %s" % (expected, rows, self.where())


class BudgetsPage(DashboardScreen):
    """/budgets: each budget's limits and use, and the work waiting for it."""

    def open(self):
        self._open(BUDGETS_PATH)

    def used_problem(self, budget, used, calls, waiting):
        """Why the page does not show so many of the budget's calls a day used, and so many tasks waiting for it."""
        rows = self._rows(BUDGETS_CAPTION, BUDGET_COLUMNS) or []
        expected = {"budget": budget, "used": USED_TODAY % (used, calls), "waiting": str(waiting)}
        return None if expected in rows else "expected the budget %r among %r at %s" % (expected, rows, self.where())


class SearchPage(DashboardScreen):
    """The search: the header's form, on whichever page the user is, and what it finds at /search."""

    def search(self, words):
        """Types the words in the header's search field and presses Enter, as a person does.

        A person just signed in has no page open yet: they search from the overview, where signing in leads.
        """
        if self.page.url == "about:blank":
            self._open("/")
        field = self.page.locator(SEARCH_FORM).get_by_role("searchbox")
        if field.count() != 1:
            raise AssertionError("%d search fields in the header at %s" % (field.count(), self.where()))
        field.fill(words)
        with self.page.expect_navigation() as navigation:
            field.press("Enter")
        self._answered(navigation.value)

    def finds_record_problem(self, dataset, key):
        """Why the search does not find that record alone, with a link to its history."""
        found = self._table(RECORDS_CAPTION).locator("tbody tr")
        link = found.get_by_role("link", name=key, exact=True)
        if found.count() != 1 or link.count() != 1:
            return "%d records found, %d of them %s, at %s" % (found.count(), link.count(), key, self.where())
        leads_to = urlparse(link.get_attribute("href") or "")
        expected = (RECORD_PATH % quote(dataset), {KEY_FIELD: [key]})
        if (leads_to.path, parse_qs(leads_to.query)) != expected:
            return "%s leads to %r, not its history %r" % (key, leads_to.geturl(), expected)
        return None

    def finds_no_route_problem(self):
        """Why the search, which must have been answered, shows a route."""
        if urlparse(self.page.url).path != SEARCH_PATH or self.response.status != 200:
            return "not at the search's answer: %s" % self.where()
        found = [each for each in self._rows(NAMES_CAPTION, NAME_COLUMNS) or [] if each["kind"] == ROUTE]
        return "the search found the routes %r at %s" % (found, self.where()) if found else None
