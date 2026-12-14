"""The dashboard's Connections pages, as an operator or a viewer sees them in the browser: the list
at /connections and a connection's page at /connections/<name>, with its forms to edit and clear a
setting and to set or replace a secret.

The dashboard is the scenario's own product: `fcon server` started on the scenario's database,
the one the package "shop-flows" is recorded on and `fcon connections` runs on
(pages/connection_commands.py), so the page and the command read the same values. Its people are
added with `fcon users add` and come already signed in (support/auth.py).

What the pages hold (openspec/changes/connection-pages, design decisions 1 to 4):

- The sidebar's item "Connections" leads to the list. A viewer who opens it is answered 403.
- The list is a table captioned "Connections", one row per connection; its columns are
  Connection (a link to the connection's page), Used by, Settings ("1 of 2 set"), Secrets
  ("0 of 1 set") and Last test ("No test yet", "OK <when>", "Failed <when>: <reason>").
- A connection's page has a table captioned "Settings": Setting (the code's name, such as
  `base_address`), Value (the value in force, as text), Source, and a last column of actions. The
  Source reads `code`, `operator: <who>, <when>` or `not set`; <when> is the shell's
  `YYYY-MM-DD HH:MM:SS UTC`. The actions are a link "Edit" (to `?edit=<setting>`), which opens in
  that last column a form with the fields labelled "Value" and "Reason", a button "Save" and a
  link "Cancel"; and, only while the source is the operator, a form of its own with a field
  "Reason" and a button "Clear". The Value column keeps showing the value in force meanwhile.
- A table captioned "Secrets": Secret, State ("Set" or "Not set"), Changed ("<who>, <when>",
  empty when never set), and a link "Set" or "Replace" (to `?secret=<name>`) that opens a form with
  a password field "New value", a field "Reason" and a button "Save".
- Each form posts the row version it read, in a hidden field `version`. A change that works is
  answered with a redirect back to the connection's page; a refusal with the page itself, status
  400 (409 when someone else changed the value since it was read), the refusal's text in an
  element with role="alert". The field "Reason" is not marked `required`: the server says why.

Every route, caption, label, column and text the steps rely on lives here; the steps only ask
questions.
"""

import re
import time
from datetime import UTC, datetime
from urllib.parse import quote, urlparse

from playwright.sync_api import Page

from pages import connection_project as cp
from pages.user_commands import SAMPLE_PASSWORD
from support import world
from support.presses import press_twice

LIST_PATH = "/connections"
REFUSED_STATUS = 403
REFUSED_STATUSES = {"refused": 400, "changed since read": 409}

# The list.
LIST_CAPTION = "Connections"
LIST_COLUMNS = {"connection": "Connection", "used by": "Used by", "settings": "Settings", "secrets": "Secrets",
                "last test": "Last test"}  # fmt: skip
COUNT = "%d of %d set"
NO_TEST_YET = "No test yet"

# A connection's page.
SETTINGS_CAPTION = "Settings"
SETTING_COLUMNS = {"setting": "Setting", "value": "Value", "source": "Source"}
SECRETS_CAPTION = "Secrets"
SECRET_COLUMNS = {"secret": "Secret", "state": "State", "changed": "Changed"}
EDIT = "Edit"
SET_OR_REPLACE = re.compile(r"^(Set|Replace)\b")
VALUE_FIELD = "Value"
NEW_VALUE_FIELD = "New value"
REASON_FIELD = "Reason"
SAVE = "Save"
CLEAR = "Clear"
FROM_THE_CODE = "code"
WHEN = r"(?P<at>\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?) UTC"
OPERATOR_SOURCE = re.compile(r"^operator: (?P<who>\S+), %s$" % WHEN)
SECRET_CHANGED = re.compile(r"^(?P<who>\S+), %s$" % WHEN)

# What a refusal says, lower case, by what it refuses (as the command's error line names it).
NEEDS_A_REASON = ("reason",)
CHANGED_SINCE_READ = ("someone else", "since it was read")

# The people of the dashboard, by who the words name: (user name, role).
VIEWER = ("vera", "viewer")
OPERATOR = ("olive", "operator")
FIRST_OPERATOR, SECOND_OPERATOR = "first operator", "second operator"
OPERATORS = {FIRST_OPERATOR: ("olive", "operator"), SECOND_OPERATOR: ("omar", "operator")}

# A slow server: how late its answer to a form comes.
SLOW_ANSWER_S = 1.0
# The value a double-clicked edit saves, when the words name none.
DOUBLE_CLICKED_ADDRESS = "https://erp-test.example.test/api"


def connection_path(name):
    return "%s/%s" % (LIST_PATH, quote(name))


def _words(text):
    return " ".join(text.split())


def _time(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S" if text.count(":") == 2 else "%Y-%m-%d %H:%M").replace(tzinfo=UTC)


def _now():
    return datetime.now(UTC)


class Dashboard:
    """The scenario's own dashboard, and its people signed in to it."""

    def __init__(self, world_, user_commands):
        self.world = world_
        self.users = user_commands

    def _started(self):
        """The dashboard on the scenario's database, started once."""
        if self.world.scenario_server is None:
            self.world.start_own_product()

    def sign_in(self, who, person):
        """`who`'s browser, signed in as `person` (user name, role): added now with a password of their own."""
        self._started()
        name, role = person
        self.users.add_with_own_password(name, role, SAMPLE_PASSWORD)
        self.world.signed_in(who, name, SAMPLE_PASSWORD, fresh=True)

    def sign_in_viewer(self):
        self.sign_in(world.THE_USER, VIEWER)

    def sign_in_operator(self):
        self.sign_in(world.THE_USER, OPERATOR)

    def sign_in_two_operators(self):
        for who, person in OPERATORS.items():
            self.sign_in(who, person)


class _Screen:
    """What the two pages share: whose browser they drive, what each answer was and held."""

    def __init__(self, world_):
        self.world = world_
        self.who = world.THE_USER
        self.response = None
        self.sources = []  # (address, HTML) of every page the scenario was answered

    @property
    def page(self) -> Page:
        if self.who not in self.world.pages:
            raise AssertionError("%s is not signed in to the dashboard" % self.who)
        return self.world.pages[self.who]

    def where(self):
        status = self.response.status if self.response is not None else "nothing"
        return "%s (answered %s, title %r)" % (self.page.url, status, self.page.title())

    def _answered(self, response):
        self.response = response
        if response is not None:
            self.sources.append((response.url, response.text()))

    def _go(self, path):
        self._answered(self.page.goto(path))

    def _follow(self, locator, what):
        """Presses a link or a button that leads to a new page, and keeps the page it led to."""
        if locator.count() != 1:
            raise AssertionError("%d %s (expected 1) at %s" % (locator.count(), what, self.where()))
        with self.page.expect_navigation() as navigation:
            locator.click()
        self._answered(navigation.value)

    def _table(self, caption):
        return self.page.get_by_role("table", name=caption, exact=True)

    def _rows(self, caption, columns):
        """The table's rows, each {column key: text}, by its column headings; None when there is no such table."""
        table = self._table(caption)
        if table.count() != 1:
            return None
        headings = [_words(text) for text in table.get_by_role("columnheader").all_inner_texts()]
        missing = [heading for heading in columns.values() if heading not in headings]
        if missing:
            raise AssertionError("the table %r has no column %r at %s" % (caption, missing, self.where()))
        rows = []
        for row in table.locator("tbody tr").all():
            cells = [_words(text) for text in row.locator("th, td").all_inner_texts()]
            rows.append({key: cells[headings.index(heading)] if headings.index(heading) < len(cells) else ""
                         for key, heading in columns.items()})  # fmt: skip
        return rows

    def _row(self, caption, name):
        """The row of the table whose first cell is exactly `name`, as a locator."""
        first_cell = self.page.locator("th:first-child, td:first-child").filter(
            has_text=re.compile(r"^\s*%s\s*$" % re.escape(name)))  # fmt: skip
        return self._table(caption).locator("tbody tr").filter(has=first_cell)

    def alert(self):
        """The text of the page's alerts, or None when it shows none."""
        alerts = self.page.get_by_role("alert")
        return _words(" ".join(alerts.all_inner_texts())) if alerts.count() else None

    def _refused_saying(self, status, words):
        """Why the last answer is not a refusal with that status whose alert names every one of `words`."""
        said = (self.alert() or "").lower()
        if self.response is None or self.response.status != status or not all(word in said for word in words):
            return "expected status %d and an alert naming %r; the alert reads %r at %s" % (
                status, words, self.alert(), self.where())  # fmt: skip
        return None


class ConnectionsListPage(_Screen):
    """/connections: every connection the recorded code names."""

    def open(self):
        self._go(LIST_PATH)

    def refused_problem(self):
        """Why the list was not refused: a 403, with no connection listed."""
        if self.response is None or self.response.status != REFUSED_STATUS:
            return "expected status %d at %s" % (REFUSED_STATUS, self.where())
        if self._table(LIST_CAPTION).count() or cp.CONNECTION in self.page.locator("body").inner_text():
            return "the refused page shows the connections at %s" % self.where()
        return None

    def lists_problem(self, name, used_by, settings, secrets):
        """Why the list does not show the connection used by that entry, with those counts and no test yet."""
        rows = self._rows(LIST_CAPTION, LIST_COLUMNS)
        if rows is None:
            return "no table %r at %s" % (LIST_CAPTION, self.where())
        found = next((row for row in rows if row["connection"] == name), None)
        if found is None:
            return "%s is not listed: %r at %s" % (name, rows, self.where())
        expected = {"connection": name, "used by": used_by, "settings": COUNT % settings, "secrets": COUNT % secrets,
                    "last test": NO_TEST_YET}  # fmt: skip
        if found != expected:
            return "expected the row %r, got %r at %s" % (expected, found, self.where())
        link = self._row(LIST_CAPTION, name).get_by_role("link", name=name, exact=True)
        if link.count() != 1 or urlparse(link.get_attribute("href") or "").path != connection_path(name):
            return "the row of %s has no link to %s at %s" % (name, connection_path(name), self.where())
        return None


class ConnectionPage(_Screen):
    """/connections/<name>: each value in force and its source, and the forms that change them."""

    def __init__(self, world_):
        super().__init__(world_)
        self.began = _now()  # no change the scenario makes is older
        self.posts = []  # the addresses of the forms the server received, in order
        self.slow = False

    def open(self, name):
        self._go(connection_path(name))
        if self.response is None or self.response.status != 200:
            raise AssertionError("the page of the connection %s did not open: %s" % (name, self.where()))

    def as_person(self, who):
        """From now on the page is `who`'s: the first or the second operator."""
        self.who = who

    # -- changing values -----------------------------------------------------------

    def _setting_row(self, setting):
        return self._row(SETTINGS_CAPTION, cp.SETTING_FIELDS[setting])

    def _edit_form(self, setting):
        return self._setting_row(setting).locator("form").filter(has=self.page.get_by_label(VALUE_FIELD, exact=True))

    def start_edit(self, name, setting):
        """Opens the connection's page and its Edit of the setting: the form reads the version in force."""
        self.open(name)
        self._follow(self._setting_row(setting).get_by_role("link", name=EDIT), "Edit links of the %s" % setting)

    def _fill_edit(self, setting, value, reason):
        form = self._edit_form(setting)
        if form.count() != 1:
            raise AssertionError("%d edit forms of the %s (expected 1) at %s" % (form.count(), setting, self.where()))
        form.get_by_label(VALUE_FIELD, exact=True).fill(value)
        form.get_by_label(REASON_FIELD, exact=True).fill(reason or "")
        return form.get_by_role("button", name=SAVE, exact=True)

    def save_edit(self, setting, value, reason):
        """Fills the open Edit of the setting and presses Save; an empty or None reason gives none."""
        self._follow(self._fill_edit(setting, value, reason), "Save buttons of the %s" % setting)

    def edit(self, name, setting, value, reason):
        """The operator's Edit of the setting on the connection's page, saved."""
        self.start_edit(name, setting)
        self.save_edit(setting, value, reason)

    def clear(self, name, setting, reason):
        """The operator's Clear of the setting on the connection's page, with the reason."""
        self.open(name)
        form = self._setting_row(setting).locator("form").filter(
            has=self.page.get_by_role("button", name=CLEAR, exact=True))  # fmt: skip
        if form.count() != 1:
            raise AssertionError("%d Clear forms of the %s (expected 1) at %s" % (form.count(), setting, self.where()))
        form.get_by_label(REASON_FIELD, exact=True).fill(reason)
        self._follow(form.get_by_role("button", name=CLEAR, exact=True), "Clear buttons of the %s" % setting)

    def set_secret(self, name, secret, value, reason):
        """The operator's Set (or Replace) of the secret on the connection's page, saved."""
        self.open(name)
        row = self._row(SECRETS_CAPTION, secret)
        self._follow(row.get_by_role("link", name=SET_OR_REPLACE), "Set or Replace links of %s" % secret)
        form = self._row(SECRETS_CAPTION, secret).locator("form").filter(
            has=self.page.get_by_label(NEW_VALUE_FIELD, exact=True))  # fmt: skip
        if form.count() != 1:
            raise AssertionError("%d forms for the secret %s (expected 1) at %s" % (form.count(), secret, self.where()))
        form.get_by_label(NEW_VALUE_FIELD, exact=True).fill(value)
        form.get_by_label(REASON_FIELD, exact=True).fill(reason)
        self._follow(form.get_by_role("button", name=SAVE, exact=True), "Save buttons of %s" % secret)

    # -- a slow server and a double click ------------------------------------------------

    def server_slow(self):
        """From now on the server's answer to every form of the Connections pages comes SLOW_ANSWER_S late."""
        self.slow = True

        def at_connections(url):
            return urlparse(url).path.startswith(LIST_PATH + "/")

        def slowly(route):
            if route.request.method == "POST":
                time.sleep(SLOW_ANSWER_S)  # a second press has had its chance to send
            route.continue_()

        self.page.route(at_connections, slowly)

    def double_click_save(self, name, setting, reason):
        """Opens the Edit of the setting, fills it, and presses Save twice: records the forms the server
        received, and keeps the page that answered."""
        if not self.slow:
            raise AssertionError("the scenario did not slow the server: a double click would prove nothing")
        self.start_edit(name, setting)
        save = self._fill_edit(setting, DOUBLE_CLICKED_ADDRESS, reason)
        action = urlparse(self._edit_form(setting).evaluate("form => form.action")).path
        self.posts = []
        self.page.on("request", lambda request: self.posts.append(request.url)
                     if request.method == "POST" and urlparse(request.url).path == action else None)  # fmt: skip
        with self.page.expect_response(lambda response: urlparse(response.url).path == action) as answer:
            press_twice(self.page, save)
        self.page.wait_for_load_state()
        self.response = answer.value

    def changes_received(self):
        return len(self.posts)

    # -- what the page shows ----------------------------------------------------------

    def _setting_shown(self, setting):
        rows = self._rows(SETTINGS_CAPTION, SETTING_COLUMNS)
        if rows is None:
            return None, "no table %r at %s" % (SETTINGS_CAPTION, self.where())
        field = cp.SETTING_FIELDS[setting]
        found = next((row for row in rows if row["setting"] == field), None)
        return found, "the settings shown: %r at %s" % (rows, self.where())

    def shows_from_problem(self, setting, value, source):
        """Why the page does not show the setting's value with that source (such as "code")."""
        row, shown = self._setting_shown(setting)
        if row is None or (row["value"], row["source"]) != (value, source):
            return "expected the %s %r from %r; %s" % (setting, value, source, shown)
        return None

    def _when_problem(self, at, shown):
        """Why a time the page shows is not between the scenario's start and now."""
        moment = _time(at)
        if not self.began.replace(second=0, microsecond=0) <= moment <= _now():
            return "the change is shown at %s, not between %s and now; %s" % (at, self.began, shown)
        return None

    def shows_operator_problem(self, setting, value):
        """Why the page does not show the setting's value from the operator, with who changed it and when."""
        row, shown = self._setting_shown(setting)
        if row is None or row["value"] != value:
            return "expected the %s %r; %s" % (setting, value, shown)
        found = OPERATOR_SOURCE.match(row["source"])
        if found is None:
            return "expected a source naming the operator and the time; %s" % shown
        return self._when_problem(found["at"], shown)

    def _secret_shown(self, secret):
        rows = self._rows(SECRETS_CAPTION, SECRET_COLUMNS)
        if rows is None:
            return None, "no table %r at %s" % (SECRETS_CAPTION, self.where())
        return next((row for row in rows if row["secret"] == secret), None), "the secrets shown: %r at %s" % (
            rows, self.where())  # fmt: skip

    def shows_secret_problem(self, secret, state):
        """Why the page does not show the secret as `state` ("Set" or "Not set")."""
        row, shown = self._secret_shown(secret)
        if row is None or row["state"] != state:
            return "expected the secret %s %r; %s" % (secret, state, shown)
        return None

    def shows_secret_changed_problem(self, secret, state):
        """Why the page does not show the secret as `state`, with who changed it and when."""
        problem = self.shows_secret_problem(secret, state)
        if problem is not None:
            return problem
        row, shown = self._secret_shown(secret)
        found = SECRET_CHANGED.match(row["changed"])
        if found is None:
            return "expected who changed the secret %s and when; %s" % (secret, shown)
        return self._when_problem(found["at"], shown)

    def refused_for_no_reason(self):
        return self._refused_saying(REFUSED_STATUSES["refused"], NEEDS_A_REASON)

    def refused_as_changed_since_read(self, setting):
        return self._refused_saying(REFUSED_STATUSES["changed since read"],
                                    (*CHANGED_SINCE_READ, cp.SETTING_FIELDS[setting]))  # fmt: skip


def sources_holding(value, *screens):
    """The address of every page the screens were answered whose source holds `value`."""
    return ["the page source of %s" % address for screen in screens for address, html in screen.sources if value in html]
