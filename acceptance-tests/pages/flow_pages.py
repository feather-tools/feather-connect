"""The dashboard's Flows pages, as an operator or a viewer sees them in the browser: the flows at /flows,
and a flow's page at /flows/<name>, where it is switched on or off and its schedule changed.

The dashboard is the scenario's own product (pages/connection_pages.py, `Dashboard`), started on the
scenario's database, the one the package "shop-flows" is recorded on and `fcon settings` runs on
(pages/catalog_commands.py), so the page and the command read the same values.

What the pages hold (openspec/changes/packages-flows-workers-pages, design decisions 1, 2 and 6):

- The sidebar's item "Flows" leads to the list, a table captioned "Flows": Flow (a link to its page),
  Package ("shop-flows 1.0"), On or off, Schedule (the one in force), From (`code`, `default` or
  `operator`), Last run ("never run", or when it started and its state), and a button "Switch on" or
  "Switch off", naming its flow to a screen reader. A viewer is answered 403, for a page or a form.
- A flow's page has the fact "Switch" (on or off) in a `dl.facts`, the same button, and a table captioned
  "Settings": Setting (`schedule`, `time-zone`, ...), Value in force (with the code's value under an
  operator's), Source (`code`, `default` or `operator: <who>, <when>`), and for the schedule and the time
  zone a link "Edit" (to `?edit=<setting>`), which opens in the last column a form with a field labelled
  "Schedule" or "Time zone" and a button "Save"; and, only while an operator's value is in force, a button
  "Use the code's value for schedule".
- Each form posts the version of the operator's value its page read. A change that works is answered with a
  redirect to the page it was made on; a refusal with that page, whose alert says why: 409 when someone
  else changed the setting since it was read, the value in force shown.

A switch is one record of the audit log per change of the setting `on` (pages/audit_log.py).

Every route, caption, label, column and text the steps rely on lives here; the steps only ask questions.
"""

import re
from urllib.parse import quote, urlparse

from playwright.sync_api import expect

from pages.connection_pages import (
    CHANGED_SINCE_READ,
    FROM_THE_CODE,
    OPERATOR,
    OPERATOR_SOURCE,
    OPERATORS,
    REFUSED_STATUSES,
    SAVE,
    WHEN,
    DashboardScreen,
)
from support.presses import answer_forms_slowly

LIST_PATH = "/flows"

# The list.
LIST_CAPTION = "Flows"
LIST_COLUMNS = {"flow": "Flow", "package": "Package", "switch": "On or off", "schedule": "Schedule", "from": "From",
                "last run": "Last run"}  # fmt: skip
SOURCES = {"the code": "code", "the operator": "operator"}  # who the words say a schedule is from -> the From column
NEVER_RUN = "never run"
LAST_RUN = r"^%s %%s$" % WHEN
SWITCH_BUTTON = "Switch %s %s"  # to on or off, and the flow
ON, OFF = "on", "off"

# A flow's page.
SWITCH_FACT = "dl.facts > div:has(dt:text-is('Switch')) dd"
SETTINGS_CAPTION = "Settings"
SETTING_COLUMNS = {"setting": "Setting", "value": "Value in force", "source": "Source"}
SETTINGS = {"schedule": "schedule", "time zone": "time-zone"}  # as the words name it -> as the page's row does
FIELDS = {"schedule": "Schedule", "time zone": "Time zone"}  # the field of the setting's open form
EDIT = "Edit %s"
USE_THE_CODES = "Use the code's value for %s"
VALUE_BELOW = r"^%s(?: (?:The code's own|The default): .+)?$"  # the value in force, and the one an operator's is over

ANSWERED_WITHIN_S = 15  # the page after a press


def flow_path(name):
    return "%s/%s" % (LIST_PATH, quote(name))


def _word(on):
    return ON if on else OFF


class FlowsScreen(DashboardScreen):
    """What the two pages share: the switch's button, there on both."""

    def _switch_button(self, flow, on):
        """The button that switches the flow on or off, as a locator."""
        return self.page.get_by_role("button", name=SWITCH_BUTTON % (_word(on), flow), exact=True)

    def _press_switch(self, flow, on):
        self._follow(self._switch_button(flow, on), "buttons %r" % (SWITCH_BUTTON % (_word(on), flow)))


class FlowsPage(FlowsScreen):
    """/flows: every flow of the code, its switch, its schedule in force and its last run."""

    def __init__(self, world_):
        super().__init__(world_)
        self.slow = False

    def open(self):
        self._go(LIST_PATH)

    def refused_problem(self):
        """Why the list was not refused: a 403, with no flow listed."""
        return self._page_refused_problem(LIST_CAPTION, "shop-flows")

    def lists_problem(self, flow, package_version, on, schedule, source, last_run=None):  # noqa: PLR0913 - a row's columns
        """Why the list does not show the flow so: of that package version, on or off, with that schedule from
        SOURCES' `source`, its last run in the state `last_run` (None: never run), if it does not."""
        rows = self._rows(LIST_CAPTION, LIST_COLUMNS)
        row = dict(next((row for row in rows or [] if row["flow"] == flow), {}))
        shown = "the flows listed: %r at %s" % (rows, self.where())
        ran = row.pop("last run", "")
        expected = {"flow": flow, "package": package_version, "switch": _word(on), "schedule": schedule,
                    "from": SOURCES[source]}  # fmt: skip
        if row != expected:
            return "expected the row %r; %s" % (expected, shown)
        if ran == NEVER_RUN if last_run is None else re.match(LAST_RUN % re.escape(last_run), ran):
            return None
        return "expected the last run %r; %s" % (last_run or NEVER_RUN, shown)

    def switch(self, flow, on):
        """Opens the list and presses the flow's Switch on or Switch off."""
        self.open()
        self._press_switch(flow, on)

    def server_slow(self):
        """From now on the server's answer to every form of the Flows pages comes late (support/presses.py)."""
        self.slow = True
        answer_forms_slowly(self.page, lambda url: urlparse(url).path.startswith(LIST_PATH + "/"))

    def double_click_switch(self, flow):
        """Opens the list and presses the Switch on of the flow, which is off, twice."""
        if not self.slow:
            raise AssertionError("the scenario did not slow the server: a double click would prove nothing")
        self.open()
        self._press_twice(self._switch_button(flow, on=True), "buttons %r" % (SWITCH_BUTTON % (ON, flow)))

    def shows_switch_problem(self, flow, on):
        """Why the page that answers the press does not show the flow on (or off), if it does not."""
        try:  # the button for the other way is there once the press is answered
            expect(self._switch_button(flow, not on)).to_be_visible(timeout=ANSWERED_WITHIN_S * 1000)
        except AssertionError:
            pass  # the row below says how the flow stands
        rows = self._rows(LIST_CAPTION, LIST_COLUMNS) or []
        if [row["switch"] for row in rows if row["flow"] == flow] == [_word(on)]:
            return None
        return "expected %s %s, the flows listed: %r at %s" % (flow, _word(on), rows, self.where())

    def change_refused_problem(self, flow):
        """Why switching the flow on, posted without the page's button, is not refused to this role, if it is not."""
        return self._post_by_hand("%s/switch" % flow_path(flow), {"version": "0", "to": ON, "seen_on": "list"})


class FlowPage(FlowsScreen):
    """/flows/<name>: a flow's switch, its settings in force and their sources, and the forms that change them."""

    def open(self, flow):
        self._open(flow_path(flow))

    def switch(self, flow, on):
        """Opens the flow's page and presses its Switch on or Switch off."""
        self.open(flow)
        self._press_switch(flow, on)

    def shows_switch_problem(self, on):
        """Why the page open does not show the flow on (or off), if it does not."""
        shown = [" ".join(text.split()) for text in self.page.locator(SWITCH_FACT).all_inner_texts()]
        return None if shown == [_word(on)] else "expected the flow %s, shown %r at %s" % (_word(on), shown, self.where())

    # -- the schedule and the time zone -----------------------------------------------------------

    def _setting_row(self, setting):
        return self._row(SETTINGS_CAPTION, SETTINGS[setting])

    def start_edit(self, flow, setting):
        """Opens the flow's page and its Edit of the setting: the form reads the version in force."""
        self.open(flow)
        link = self._setting_row(setting).get_by_role("link", name=EDIT % SETTINGS[setting], exact=True)
        self._follow(link, "links %r" % (EDIT % SETTINGS[setting]))

    def save(self, setting, value):
        """Fills the open Edit of the setting and presses Save."""
        row = self._setting_row(setting)
        field = row.get_by_label(FIELDS[setting], exact=True)
        if field.count() != 1:
            raise AssertionError("%d fields %r (expected 1) at %s" % (field.count(), FIELDS[setting], self.where()))
        field.fill(value)
        self._follow(row.get_by_role("button", name=SAVE, exact=True), "Save buttons of the %s" % setting)

    def change(self, flow, setting, value):
        """The operator's Edit of the setting on the flow's page, saved."""
        self.start_edit(flow, setting)
        self.save(setting, value)

    def use_the_codes(self, flow, setting):
        """Opens the flow's page and presses the setting's Use the code's value."""
        self.open(flow)
        name = USE_THE_CODES % SETTINGS[setting]
        self._follow(self._setting_row(setting).get_by_role("button", name=name, exact=True), "buttons %r" % name)

    def _setting_shown(self, setting, value):
        """The source the setting is shown with (None when it does not show that value), and what the page shows."""
        rows = self._rows(SETTINGS_CAPTION, SETTING_COLUMNS)
        shown = "the settings shown: %r at %s" % (rows, self.where())
        row = next((row for row in rows or [] if row["setting"] == SETTINGS[setting]), None)
        if row is None or not re.match(VALUE_BELOW % re.escape(value), row["value"]):
            return None, "expected the %s %r; %s" % (setting, value, shown)
        return row["source"], shown

    def shows_from_code_problem(self, setting, value):
        """Why the page open does not show the setting's value from the code, if it does not."""
        source, shown = self._setting_shown(setting, value)
        return None if source == FROM_THE_CODE else "expected the %s %r from the code; %s" % (setting, value, shown)

    def shows_from_operator_problem(self, setting, value):
        """Why the page open does not show the setting's value from one of the scenario's operators, with who and
        when, if it does not."""
        source, shown = self._setting_shown(setting, value)
        found = OPERATOR_SOURCE.match(source or "")
        if found is None or found["who"] not in {name for name, _role in (OPERATOR, *OPERATORS.values())}:
            return "expected the %s %r from an operator, by name, and when; %s" % (setting, value, shown)
        return self._when_problem(found["at"], shown)

    def refused_as_changed_since_read(self, setting):
        return self._refused_saying(REFUSED_STATUSES["changed since read"], (*CHANGED_SINCE_READ, setting))
