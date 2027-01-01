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

What the page adds for a test (openspec/changes/run-actions, design decisions 3 and 4):

- A form with a button "Test connection". Pressing it queues a test request and is answered with
  a redirect back to the connection's page, which shows "Testing…" in place of the button and
  refreshes itself (`<meta http-equiv="refresh" content="2">`) until the test is done.
- An element of class `last-test` reads "Last test: No test yet", "Last test: OK <when>" or
  "Last test: Failed <when>: <reason>", <when> as above.
- With no live worker hosting a package version that uses the connection, the press is answered
  409, the alert saying "no running worker hosts a package that uses <connection>"; nothing is
  queued. A request is a row of `fcon.connection_test_request`, by its `connection`.

What the page adds for a connection whose package signs in with OAuth2 (openspec/changes/oauth2-tokens,
the UI checklist in #88): one Sign-in line per side, an element of class `sign-in` whose
`data-side` is the side, reading "signed in until <when>", "sign-in failed at <when>: <reason>"
(the reason in the hub's words), "paused until <when>: <why>" or "not signed in yet". `fcon connections
show` prints the same words (pages/connection_commands.py), which shares them from here.

What the page adds for a write side that signs in with the read side's client unless it has its own
(openspec/changes/write-side-read-client, the UI checklist in #218): the setting `write.client_id` the
operator has not set shows the read side's value, its Source "read side"; the secret
`write.client-secret` the operator has not set shows the badge "Set", a detail (an element of class
`detail`) "the read side's" and a link "Set its own", or, when the read side's secret was saved for other
addresses, the badge "Not set" and the detail "the read side's is for other addresses". The write side's
own secret, while set, has in its row a form of its own with a field "Reason" and a button "Clear", as a
setting's Clear. The write side's Sign-in line ends ", same client as the read side" while both sides
sign in with one client id.

Every route, caption, label, column and text the steps rely on lives here; the steps only ask
questions.
"""

import re
from datetime import UTC, datetime
from urllib.parse import quote, urljoin, urlparse

import psycopg
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, expect

from pages import connection_project as cp
from pages.catalog_commands import PROTECTED_ON, PROTECTED_SETTING
from pages.server_commands import APPROVER_FLAG
from pages.user_commands import SAMPLE_PASSWORD
from support import world
from support.presses import answer_forms_slowly, press_twice

LIST_PATH = "/connections"
REFUSED_STATUS = 403
REFUSED_STATUSES = {"refused": 400, "changed since read": 409}
NOT_ALLOWED = "Not allowed"  # the heading of the page a role that may not is answered, for a page or a form
FORM_TOKEN_FIELD = "csrf_token"  # every form's token (fcon_server.gate)
OVERVIEW_PATH = "/"  # a page anyone signed in may open, whose sign-out form holds the token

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

# A connection's test.
TEST = "Test connection"
TESTING = "Testing…"
LAST_TEST = ".last-test"
LAST_TEST_SHOWN = re.compile(r"(?P<outcome>OK|Failed) %s(?:: (?P<reason>.+))?" % WHEN)
TEST_ENDS_WITHIN_S = 90  # the worker's next claim, its host's start and the test
TEST_REQUESTS = "fcon.connection_test_request"
NO_WORKER_HOSTS = "no running worker hosts a package that uses"
NO_WORKER_STATUS = 409
SIGN_IN_LINE = ".sign-in[data-side='%s']"  # one side's Sign-in line
SIGNED_IN_UNTIL = re.compile(r"signed in until %s" % WHEN)
SIGN_IN_FAILED_AT = re.compile(r"sign-in failed at %s: (?P<reason>.+)$" % WHEN)
PAUSED_UNTIL = "paused until"
NOT_SIGNED_IN_YET = "not signed in yet"
SAME_CLIENT = ", same client as the read side"  # how a write side's Sign-in line ends when it uses the read side's client
READ_SIDE_SOURCE = "read side"  # a write side's setting the operator has not set, taken from the read side
SECRET_BADGE, SECRET_DETAIL = ".badge", ".detail"  # a secret's state and the note beside it
SECRET_SET, SECRET_NOT_SET = "Set", "Not set"
READ_SIDES_SECRET = "the read side's"
READ_SIDES_SECRET_ELSEWHERE = "the read side's is for other addresses"
SET_ITS_OWN = "Set its own"

# What a refusal says, lower case, by what it refuses (as the command's error line names it).
NEEDS_A_REASON = ("reason",)
CHANGED_SINCE_READ = ("someone else", "since it was read")
ADDRESSES_CHANGED = ("addresses", "changed by someone else", "check the addresses", "enter the secret again")

# The people of the dashboard, by who the words name: (user name, role).
VIEWER = ("vera", "viewer")
OPERATOR = ("olive", "operator")
FIRST_OPERATOR, SECOND_OPERATOR = "first operator", "second operator"
OPERATORS = {FIRST_OPERATOR: ("olive", "operator"), SECOND_OPERATOR: ("omar", "operator")}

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

    def start(self):
        """The dashboard on the scenario's database, started once."""
        if self.world.scenario_server is None:
            self.world.start_own_product()

    def run_as_protected(self):
        """The dashboard, when it starts, runs as a protected environment: every change needs a reason."""
        if self.world.scenario_server is not None:
            raise AssertionError("the dashboard has started already: a protected environment is named before it")
        self.world.name_in_settings(PROTECTED_SETTING, PROTECTED_ON)

    def sign_in(self, who, person, extra=()):
        """`who`'s browser, signed in as `person` (user name, role): added now, with a password of their own and the
        flags of `fcon users add` in `extra`."""
        self.start()
        name, role = person
        self.users.add_with_own_password(name, role, SAMPLE_PASSWORD, extra)
        self.world.signed_in(who, name, SAMPLE_PASSWORD, fresh=True)

    def sign_in_viewer(self):
        self.sign_in(world.THE_USER, VIEWER)

    def sign_in_operator(self):
        self.sign_in(world.THE_USER, OPERATOR)

    def sign_in_approver(self):
        """An operator given the right to decide holds."""
        self.sign_in(world.THE_USER, OPERATOR, extra=(APPROVER_FLAG,))

    def sign_in_another_operator(self):
        """A second operator, in a browser of their own beside the user's (SECOND_OPERATOR)."""
        self.sign_in(SECOND_OPERATOR, OPERATORS[SECOND_OPERATOR])

    def sign_in_two_operators(self):
        for who, person in OPERATORS.items():
            self.sign_in(who, person)


class DashboardScreen:
    """What the dashboard's pages share: whose browser they drive, what each answer was and held."""

    def __init__(self, world_):
        self.world = world_
        self.who = world.THE_USER
        self.began = _now()  # no change the scenario makes is older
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

    def as_person(self, who):
        """From now on the page is `who`'s: the user's, the first or the second operator's."""
        self.who = who

    def _go(self, path):
        self._answered(self.page.goto(path))

    def _open(self, path):
        """Opens the page at `path`, which must be there."""
        self._go(path)
        if self.response is None or self.response.status != 200:
            raise AssertionError("%s did not open: %s" % (path, self.where()))

    def _follow(self, locator, what):
        """Presses a link or a button that leads to a new page, and keeps the page it led to."""
        if locator.count() != 1:
            raise AssertionError("%d %s (expected 1) at %s" % (locator.count(), what, self.where()))
        with self.page.expect_navigation() as navigation:
            locator.click()
        self._answered(navigation.value)

    def _press_twice(self, button, what):
        """Presses the button of a form twice, a tenth of a second apart (support/presses.py), and keeps the
        answer to its form."""
        if button.count() != 1:
            raise AssertionError("%d %s (expected 1) at %s" % (button.count(), what, self.where()))
        action = urlparse(button.evaluate("button => button.form.action")).path
        # The form's answer comes before the page it leads to: wait for the browser's navigation to that page to
        # load too, else a slow machine reads the old page, or the new one before its body is in.
        with self.page.expect_navigation(), self.page.expect_response(
            lambda response: urlparse(response.url).path == action
        ) as answer:
            press_twice(self.page, button)
        self.response = answer.value

    def _post_by_hand(self, path, fields, has_file=False):
        """Posts a form's `fields` to `path` as the browser would, with the session's form token but no button
        (as a form that sends a file, the token its first field, when `has_file`): why it was not refused as not
        allowed to this role, if it was not."""
        self._open(OVERVIEW_PATH)
        token = self.page.locator("input[name=%s]" % FORM_TOKEN_FIELD).first.get_attribute("value")
        form = {FORM_TOKEN_FIELD: token or "", **fields}
        sent = {"multipart": form} if has_file else {"form": form}
        answer = self.page.request.post(urljoin(self.page.url, path), max_redirects=0, **sent)
        # An expired form is a 403 too: the page's words tell a role's refusal from it.
        if answer.status == REFUSED_STATUS and NOT_ALLOWED in answer.text():
            return None
        return "a form posted to %s was answered %d, not %d saying %r" % (
            path, answer.status, REFUSED_STATUS, NOT_ALLOWED)  # fmt: skip

    def _page_refused_problem(self, caption, name):
        """Why the page was not refused: a 403, with no table `caption` and nothing naming `name`."""
        if self.response is None or self.response.status != REFUSED_STATUS:
            return "expected status %d at %s" % (REFUSED_STATUS, self.where())
        if self._table(caption).count() or name in self.page.locator("body").inner_text():
            return "the refused page shows %r or %r at %s" % (caption, name, self.where())
        return None

    def _when_problem(self, at, shown):
        """Why a time the page shows is not between the scenario's start and now."""
        moment = _time(at)
        if not self.began.replace(second=0, microsecond=0) <= moment <= _now():
            return "the change is shown at %s, not between %s and now; %s" % (at, self.began, shown)
        return None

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


class ConnectionsListPage(DashboardScreen):
    """/connections: every connection the recorded code names."""

    def open(self):
        self._go(LIST_PATH)

    def refused_problem(self):
        """Why the list was not refused: a 403, with no connection listed."""
        return self._page_refused_problem(LIST_CAPTION, cp.CONNECTION)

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


class ConnectionPage(DashboardScreen):
    """/connections/<name>: each value in force and its source, and the forms that change them."""

    def __init__(self, world_):
        super().__init__(world_)
        self.posts = []  # the addresses of the forms the server received, in order
        self.slow = False
        self.pressed_at = None  # when Test connection was pressed

    def open(self, name):
        self._go(connection_path(name))
        if self.response is None or self.response.status != 200:
            raise AssertionError("the page of the connection %s did not open: %s" % (name, self.where()))

    # -- changing values -----------------------------------------------------------

    def _setting_row(self, setting):
        return self._row(SETTINGS_CAPTION, cp.SETTING_FIELDS[setting])

    def _clear_in(self, row, what, reason):
        """Fills the Reason of the row's Clear form and presses Clear: keeps the page it led to."""
        form = row.locator("form").filter(has=self.page.get_by_role("button", name=CLEAR, exact=True))
        if form.count() != 1:
            raise AssertionError("%d Clear forms of %s (expected 1) at %s" % (form.count(), what, self.where()))
        form.get_by_label(REASON_FIELD, exact=True).fill(reason)
        self._follow(form.get_by_role("button", name=CLEAR, exact=True), "Clear buttons of %s" % what)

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
        self._clear_in(self._setting_row(setting), "the %s" % setting, reason)

    def clear_field(self, name, field, reason):
        """The operator's Clear of a setting named as the page names it (`write.client_id`), with the reason."""
        self.open(name)
        self._clear_in(self._row(SETTINGS_CAPTION, field), field, reason)

    def clear_secret(self, name, secret, reason):
        """The operator's Clear of the secret (`write.client-secret`) on the connection's page, with the reason."""
        self.open(name)
        self._clear_in(self._row(SECRETS_CAPTION, secret), "the secret %s" % secret, reason)

    def start_set_secret(self, name, secret):
        """Opens the connection's page and the secret's Set (or Replace): the form reads what is in force."""
        self.open(name)
        row = self._row(SECRETS_CAPTION, secret)
        self._follow(row.get_by_role("link", name=SET_OR_REPLACE), "Set or Replace links of %s" % secret)

    def save_secret(self, secret, value, reason):
        """Fills the secret's open form and presses Save."""
        form = self._row(SECRETS_CAPTION, secret).locator("form").filter(
            has=self.page.get_by_label(NEW_VALUE_FIELD, exact=True))  # fmt: skip
        if form.count() != 1:
            raise AssertionError("%d forms for the secret %s (expected 1) at %s" % (form.count(), secret, self.where()))
        form.get_by_label(NEW_VALUE_FIELD, exact=True).fill(value)
        form.get_by_label(REASON_FIELD, exact=True).fill(reason)
        self._follow(form.get_by_role("button", name=SAVE, exact=True), "Save buttons of %s" % secret)

    def set_secret(self, name, secret, value, reason):
        """The operator's Set (or Replace) of the secret on the connection's page, saved."""
        self.start_set_secret(name, secret)
        self.save_secret(secret, value, reason)

    # -- a slow server and a double click ------------------------------------------------

    def server_slow(self):
        """From now on the server's answer to every form of the Connections pages comes late (support/presses.py)."""
        self.slow = True

        def at_connections(url):
            return urlparse(url).path.startswith(LIST_PATH + "/")

        answer_forms_slowly(self.page, at_connections)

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

    # -- testing the connection ----------------------------------------------------------

    def _test_button(self):
        return self.page.locator("form").get_by_role("button", name=TEST, exact=True)

    def press_test(self, name):
        """Opens the connection's page and presses Test connection: keeps the page that answered."""
        self.open(name)
        self.pressed_at = _now()
        self._follow(self._test_button(), "%r buttons" % TEST)

    def double_click_test(self, name):
        """Opens the connection's page and presses Test connection twice: records the forms the server received."""
        if not self.slow:
            raise AssertionError("the scenario did not slow the server: a double click would prove nothing")
        self.open(name)
        button = self._test_button()
        if button.count() != 1:
            raise AssertionError("%d %r buttons (expected 1) at %s" % (button.count(), TEST, self.where()))
        in_form = self.page.get_by_role("button", name=TEST, exact=True)  # relative to each form
        action = urlparse(self.page.locator("form").filter(has=in_form).evaluate("form => form.action")).path
        self.posts = []
        self.page.on("request", lambda request: self.posts.append(request.url)
                     if request.method == "POST" and urlparse(request.url).path == action else None)  # fmt: skip
        self.pressed_at = _now()
        with self.page.expect_response(lambda response: urlparse(response.url).path == action) as answer:
            press_twice(self.page, button)
        self.page.wait_for_load_state()
        self.response = answer.value

    def shows_testing_problem(self):
        """Why the page that answered the press does not show the test as under way, if it does not."""
        if self.response is None or self.response.status != 200 or TESTING not in self.page.locator("body").inner_text():
            return "expected the connection's page showing %r at %s" % (TESTING, self.where())
        return None

    def _last_test_when_done(self):
        """The last test's text once the page, refreshing itself, shows an outcome; None if it never does."""
        shown = self.page.locator(LAST_TEST)
        try:
            # The browser reads the pattern as JavaScript, which has no Python named group (?P<name>...): plain groups.
            in_browser = re.compile(re.sub(r"\(\?P<\w+>", "(", LAST_TEST_SHOWN.pattern))
            expect(shown).to_contain_text(in_browser, timeout=TEST_ENDS_WITHIN_S * 1000)
            return _words(shown.inner_text())
        except (AssertionError, PlaywrightError):
            return None

    def last_test_problem(self, failed_saying=None):
        """Why the page does not come to show the last test as OK (or failed, saying that), since the press."""
        text = self._last_test_when_done()
        found = LAST_TEST_SHOWN.search(text or "")
        if found is None:
            shown = self.page.locator(LAST_TEST)
            now = _words(shown.first.inner_text()) if shown.count() else None
            return "after %d s the page shows no outcome of a test: %r at %s" % (TEST_ENDS_WITHIN_S, now, self.where())
        expected = "Failed" if failed_saying else "OK"
        if found["outcome"] != expected or (failed_saying and failed_saying not in (found["reason"] or "")):
            return "expected the last test %s%s, got %r at %s" % (
                expected, ", saying %r" % failed_saying if failed_saying else "", text, self.where())  # fmt: skip
        moment = _time(found["at"])
        if not self.pressed_at.replace(second=0, microsecond=0) <= moment <= _now():
            return "the last test is shown at %s, not since the press at %s" % (found["at"], self.pressed_at)
        return None

    def no_worker_problem(self, name):
        """Why the press was not refused as having no live worker hosting a package that uses the connection."""
        return self._refused_saying(NO_WORKER_STATUS, (NO_WORKER_HOSTS, name))

    def tests_queued(self, name):
        """How many test requests of the connection the scenario's database holds, in any state."""
        query = "SELECT count(*) FROM %s WHERE connection = %%(name)s" % TEST_REQUESTS
        try:
            with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
                return connection.execute(query, {"name": name}).fetchone()[0]
        except psycopg.errors.UndefinedTable as missing:
            raise AssertionError("the database has no table %s: %s" % (TEST_REQUESTS, missing)) from None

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

    def shows_operator_problem(self, setting, value):
        """Why the page does not show the setting's value from the operator, with who changed it and when."""
        row, shown = self._setting_shown(setting)
        if row is None or row["value"] != value:
            return "expected the %s %r; %s" % (setting, value, shown)
        found = OPERATOR_SOURCE.match(row["source"])
        if found is None:
            return "expected a source naming the operator and the time; %s" % shown
        return self._when_problem(found["at"], shown)

    def shows_field_problem(self, field, value):
        """Why the page does not show that value of a setting named as the page names it (`read.token_url`)."""
        rows = self._rows(SETTINGS_CAPTION, SETTING_COLUMNS) or []
        if not any((row["setting"], row["value"]) == (field, value) for row in rows):
            return "expected %s %r; the settings shown: %r at %s" % (field, value, rows, self.where())
        return None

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

    # -- the Sign-in line of a side that signs in with OAuth2 -----------------------------------

    def sign_in_line(self, side):
        """The text of the side's Sign-in line, or None when the page shows none or more than one."""
        line = self.page.locator(SIGN_IN_LINE % side)
        return _words(line.inner_text()) if line.count() == 1 else None

    def signed_in_until_problem(self, side, clock_time):
        """Why the side's Sign-in line does not say it is signed in until `clock_time` ("11:40"), if it does not."""
        line = self.sign_in_line(side)
        found = SIGNED_IN_UNTIL.search(line or "")
        if found is None or found["at"][11:16] != clock_time:
            return "expected the %s side signed in until %s; its Sign-in line reads %r at %s" % (
                side, clock_time, line, self.where())  # fmt: skip
        return None

    def sign_in_failed_problem(self, side, clock_time, reason):
        """Why the side's Sign-in line does not say its sign-in failed at `clock_time`, for `reason`, if it does not."""
        line = self.sign_in_line(side)
        # one client on both sides adds SAME_CLIENT after the reason, which this step does not ask about
        found = SIGN_IN_FAILED_AT.search((line or "").removesuffix(SAME_CLIENT))
        if found is None or found["at"][11:16] != clock_time or found["reason"] != reason:
            return "expected the %s side's sign-in failed at %s, %r; its Sign-in line reads %r at %s" % (
                side, clock_time, reason, line, self.where())  # fmt: skip
        return None

    def signed_in_same_client_problem(self, side):
        """Why the side's Sign-in line does not say it is signed in with the same client as the read side, if not."""
        line = self.sign_in_line(side)
        if SIGNED_IN_UNTIL.search(line or "") is None or not (line or "").endswith(SAME_CLIENT):
            return "expected the %s side signed in until a time%s; its Sign-in line reads %r at %s" % (
                side, SAME_CLIENT, line, self.where())  # fmt: skip
        return None

    # -- a write side's values taken from the read side -------------------------------------------------

    def shows_from_read_side_problem(self, field, value):
        """Why the page does not show the setting (`write.client_id`) with that value, from the read side, if not."""
        rows = self._rows(SETTINGS_CAPTION, SETTING_COLUMNS)
        found = next((row for row in rows or [] if row["setting"] == field), None)
        if found is None or (found["value"], found["source"]) != (value, READ_SIDE_SOURCE):
            return "expected the %s %r from the %s; the settings shown: %r at %s" % (
                field, value, READ_SIDE_SOURCE, rows, self.where())  # fmt: skip
        return None

    def shows_secret_of_read_side_problem(self, secret):
        """Why the page does not show the secret (`write.client-secret`) as set, being the read side's, with a link to
        set its own, if it does not."""
        row = self._row(SECRETS_CAPTION, secret)
        if row.count() != 1:
            return "%d rows of the secret %s (expected 1) at %s" % (row.count(), secret, self.where())
        badge, detail = row.locator(SECRET_BADGE), row.locator(SECRET_DETAIL)
        shown = (_words(badge.first.inner_text()) if badge.count() else None,
                 _words(detail.first.inner_text()) if detail.count() else None)  # fmt: skip
        links = row.get_by_role("link", name=SET_ITS_OWN, exact=True).count()
        if shown != (SECRET_SET, READ_SIDES_SECRET) or links != 1:
            return "expected the secret %s %r, %r, with a link %r; it shows %r and %d such links at %s" % (
                secret, SECRET_SET, READ_SIDES_SECRET, SET_ITS_OWN, shown, links, self.where())  # fmt: skip
        return None

    def refused_for_no_reason(self):
        return self._refused_saying(REFUSED_STATUSES["refused"], NEEDS_A_REASON)

    def refused_as_changed_since_read(self, setting):
        return self._refused_saying(REFUSED_STATUSES["changed since read"],
                                    (*CHANGED_SINCE_READ, cp.SETTING_FIELDS[setting]))  # fmt: skip

    def refused_as_addresses_changed(self, side):
        """Why the last save was not refused as the side's addresses having changed since its form was opened."""
        return self._refused_saying(REFUSED_STATUSES["changed since read"],
                                    ("%s side" % side, *ADDRESSES_CHANGED))  # fmt: skip


def sources_holding(value, *screens):
    """The address of every page the screens were answered whose source holds `value`."""
    return ["the page source of %s" % address for screen in screens for address, html in screen.sources if value in html]
