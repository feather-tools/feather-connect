"""The dashboard's Routes pages, as an operator or a viewer sees them in the browser: the routes at /routes,
a route's deliveries, set-aside records and settings under /routes/<name>, and a delivery at /deliveries/<id>.

The dashboard is the scenario's own product (pages/connection_pages.py, `Dashboard`), started on the
scenario's database, the one the project's orders are read into and delivered from
(pages/delivery_project.py, pages/delivery_commands.py), so the pages and the commands read the same ledger.

What the pages hold (openspec/changes/dashboard-pages, issue #174):

- The list is a table captioned "Routes": Route (a link to its page), Dataset, Destination, State (`on`,
  `off`, or `paused until <when>`), Waiting, Holds, Failed, Set aside, Last delivery (when it was made and
  its state). A viewer is answered 403, for a page or a form.
- A route's page has the fact "State", a form with a list labelled "Pause for" and a button "Pause", or a
  button "Resume" while it is paused, and "Switch off" or "Switch on"; a table captioned "Failed and
  retrying deliveries by error" (Error, Failed, Retrying, and a link "Show these"), there only when one
  failed or is being tried again; and a table captioned "Deliveries", newest first, whose "Made" leads to
  the delivery.
- Its page "Set aside" has a table captioned "Records set aside", each open record with the buttons "Send
  again <key>" and "Dismiss <key>", the second beside a field "Reason".
- Its page "Settings" has the table "Settings" of the flow's page (pages/flow_pages.py), with "Edit <setting>"
  and, over an operator's value, "Use the default for <setting>" or "Use the code's value for <setting>".
- A delivery's page has a fact for each count, a table captioned "Attempts" and one captioned "Answers":
  Record, Outcome, Destination's id, Reason. Its fact "State" is the state and why: a delivery being
  tried again reads "retrying Retrying: try <n> of <m>, last error: <error>…". A waiting, held or failed
  one has the button "Skip" beside a field "Reason"; a failed one "Supersede", with the list "By" of
  later deliveries ("version <n>, <state>") and a field "Reason"; once superseded, the fact
  "Superseded by" names the version (#209).

Every route, caption, label, column and text the steps rely on lives here; the steps only ask questions.
"""

import re
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlparse

from playwright.sync_api import expect

from pages.connection_pages import (
    CHANGED_SINCE_READ,
    NEEDS_A_REASON,
    OPERATOR,
    OPERATOR_SOURCE,
    OPERATORS,
    REASON_FIELD,
    REFUSED_STATUSES,
    SAVE,
    DashboardScreen,
)
from pages.delivery_project import ASKS_TO_TRY_AGAIN, COULD_NOT_BE_REACHED, PACKAGE
from support.presses import answer_forms_slowly

LIST_PATH = "/routes"

# The list.
LIST_CAPTION = "Routes"
LIST_COLUMNS = {"route": "Route", "state": "State", "set aside": "Set aside", "last delivery": "Last delivery"}

# A route's page.
STATE_FACT = "State"
FACT = "dl.facts > div:has(dt:text-is('%s')) dd"
ON, OFF = "on", "off"
PAUSED = re.compile(r"^paused until (?P<until>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC$")
PAUSE_FOR, ONE_HOUR, PAUSE, RESUME, SWITCH_OFF = "Pause for", "1 hour", "Pause", "Resume", "Switch off"
ERRORS_CAPTION = "Failed and retrying deliveries by error"
ERROR_COLUMNS = {"error": "Error", "deliveries": "Failed", "retrying": "Retrying"}
SHOW_THESE = re.compile(r"^Show these\b")
DELIVERIES_CAPTION = "Deliveries"
DELIVERY_COLUMNS = {"made": "Made", "version": "Version", "state": "State"}
FAILED = "failed"

# Its set-aside records.
SET_ASIDE_CAPTION = "Records set aside"
SET_ASIDE_COLUMNS = {"record": "Record", "state": "State"}
SEND_AGAIN, DISMISS = "Send again %s", "Dismiss %s"
BEING_SENT_AGAIN = "being sent again"
DISMISSED = r"^dismissed by \S+: %s$"

# Its settings.
SETTINGS_CAPTION = "Settings"
SETTING_COLUMNS = {"setting": "Setting", "value": "Value in force", "source": "Source"}
TRIES, TRIES_FIELD = "tries", "Tries"
EDIT, GIVE_BACK = "Edit %s", re.compile(r"^Use the (?:default|code's value) for tries$")
VALUE_BELOW = r"^%s(?: (?:The code's own|The default): .+)?$"  # the value in force, and the one an operator's is over
FROM_THE_DEFAULT = "default"

# A delivery's page.
ATTEMPTS_CAPTION = "Attempts"
ATTEMPT_COLUMNS = {"attempt": "Attempt", "state": "State"}
ANSWERS_CAPTION = "Answers"
ANSWER_COLUMNS = {"record": "Record", "outcome": "Outcome", "reason": "Reason"}
REFUSED = "refused"
SKIP, SUPERSEDE, BY = "Skip", "Supersede", "By"
UNDO_AGAIN, GIVE_UP_UNDO = "Try the undo again", "Give up the undo"
STUCK_UNDO = "reversing the reverse is stuck: %s"  # the fact "State" of an undo the destination refused for good
HALF_UNDONE = "the destination may be left half undone"
LATER = "version %d, "  # how the list "By" begins a later delivery of a version
RETRYING = "retrying Retrying: try %d of "
SUPERSEDED_BY = "Superseded by"

ANSWERED_WITHIN_S = 15  # the page after a press


def route_path(name):
    return "%s/%s" % (LIST_PATH, quote(name))


def _words(text):
    return " ".join(text.split())


class RoutesPage(DashboardScreen):
    """/routes: every route of the code, how it stands, what is open on it and its last delivery."""

    def open(self):
        self._go(LIST_PATH)

    def refused_problem(self):
        """Why the list was not refused: a 403, with no route listed."""
        return self._page_refused_problem(LIST_CAPTION, PACKAGE)

    def lists_problem(self, route, state, set_aside, last_state):
        """Why the list does not show the route so: its state, its records set aside, its last delivery's state."""
        rows = self._rows(LIST_CAPTION, LIST_COLUMNS)
        row = next((row for row in rows or [] if row["route"] == route), None)
        if (
            row is not None
            and (row["state"], row["set aside"]) == (state, str(set_aside))
            and row["last delivery"].endswith(" UTC %s" % last_state)
        ):
            return None
        return "expected %s %s, %d set aside, its last delivery %s; the routes listed: %r at %s" % (
            route, state, set_aside, last_state, rows, self.where())  # fmt: skip

    def pause_refused_problem(self, route):
        """Why pausing the route, posted without the page's button, is not refused to this role, if it is not."""
        return self._post_by_hand("%s/pause" % route_path(route), {"version": "0", "length": "1h"})


class RoutePage(DashboardScreen):
    """/routes/<name> and the pages beside it: a route's deliveries, set-aside records and settings."""

    def __init__(self, world_):
        super().__init__(world_)
        self.slow = False
        self.paused_at = None

    def open(self, route):
        self._open(route_path(route))

    def server_slow(self):
        """From now on the server's answer to every form of a route's pages comes late (support/presses.py)."""
        self.slow = True
        answer_forms_slowly(self.page, lambda url: urlparse(url).path.startswith(LIST_PATH + "/"))

    def _button(self, name):
        return self.page.get_by_role("button", name=name, exact=True)

    def _press(self, name):
        self._follow(self._button(name), "buttons %r" % name)

    def _double_click(self, name):
        if not self.slow:
            raise AssertionError("the scenario did not slow the server: a double click would prove nothing")
        self._press_twice(self._button(name), "buttons %r" % name)

    # -- how it stands ------------------------------------------------------------------------------

    def pause_for_an_hour(self, route):
        """Opens the route's page and pauses it for 1 hour."""
        self.open(route)
        self.page.get_by_label(PAUSE_FOR, exact=True).select_option(label=ONE_HOUR)
        self.paused_at = datetime.now(UTC)
        self._press(PAUSE)

    def resume(self, route):
        """Opens the route's page and presses Resume."""
        self.open(route)
        self._press(RESUME)

    def double_click_switch(self, route):
        """Opens the route's page and presses Switch off twice."""
        self.open(route)
        self._double_click(SWITCH_OFF)

    def _state(self):
        """The fact "State" of the page open."""
        return " ".join(_words(text) for text in self.page.locator(FACT % STATE_FACT).all_inner_texts())

    def shows_state_problem(self, state):
        """Why the page open does not show the route in the state, if it does not."""
        shown = self._state()
        return None if shown == state else "expected the route %s, shown %r at %s" % (state, shown, self.where())

    def shows_paused_for_an_hour_problem(self):
        """Why the page open does not show the route paused until an hour after the press, a minute or two more."""
        found = PAUSED.match(self._state())
        if found is None or self.paused_at is None:
            return "expected the route paused, shown %r at %s" % (self._state(), self.where())
        until = datetime.strptime(found["until"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        beyond = until - (self.paused_at + timedelta(hours=1))
        if timedelta(minutes=-1) <= beyond <= timedelta(minutes=2):
            return None
        return "expected a pause of an hour from %s, shown until %s at %s" % (self.paused_at, until, self.where())

    # -- its deliveries -----------------------------------------------------------------------------

    def groups_failed_problem(self, count):
        """Why the page does not group that many failed deliveries under the one error of a warehouse that is down."""
        rows = self._rows(ERRORS_CAPTION, ERROR_COLUMNS) or []
        if len(rows) == 1 and rows[0]["deliveries"] == str(count) and COULD_NOT_BE_REACHED in rows[0]["error"]:
            return None
        return "expected %d failed deliveries under one error naming %r; the errors: %r at %s" % (
            count, COULD_NOT_BE_REACHED, rows, self.where())  # fmt: skip

    def groups_retrying_problem(self, count):
        """Why the page does not count that many deliveries being tried again under the one error of a warehouse
        that asked to be tried again, none failed, if it does not."""
        rows = self._rows(ERRORS_CAPTION, ERROR_COLUMNS) or []
        if len(rows) == 1 and (rows[0]["deliveries"], rows[0]["retrying"]) == ("0", str(count)):
            if ASKS_TO_TRY_AGAIN in rows[0]["error"]:
                return None
        return "expected %d deliveries retrying under one error naming %r; the errors: %r at %s" % (
            count, ASKS_TO_TRY_AGAIN, rows, self.where())  # fmt: skip

    def choose_the_error(self):
        """Follows "Show these" of the only error."""
        self._follow(self._table(ERRORS_CAPTION).get_by_role("link", name=SHOW_THESE), "links Show these")

    def lists_failed_problem(self, count):
        """Why the deliveries listed are not that many, each failed, if they are not."""
        rows = self._rows(DELIVERIES_CAPTION, DELIVERY_COLUMNS) or []
        if len(rows) == count and all(row["state"].startswith(FAILED) for row in rows):
            return None
        return "expected %d failed deliveries, listed: %r at %s" % (count, rows, self.where())

    def open_delivery(self, route, version):
        """Opens the route's page and follows its delivery of that version."""
        self.open(route)
        rows = self._rows(DELIVERIES_CAPTION, DELIVERY_COLUMNS) or []
        found = [at for at, row in enumerate(rows) if row["version"] == str(version)]
        if len(found) != 1:
            raise AssertionError(
                "expected one delivery of version %d, listed: %r at %s" % (version, rows, self.where())
            )
        row = self._table(DELIVERIES_CAPTION).locator("tbody tr").nth(found[0])
        self._follow(row.locator("th a"), "links to the delivery of version %d" % version)

    # -- its set-aside records ------------------------------------------------------------------------

    def _open_set_aside(self, route):
        self._open("%s/set-aside" % route_path(route))

    def double_click_send_again(self, route, order_id):
        """Opens the route's set-aside records and presses the order's Send again twice."""
        self._open_set_aside(route)
        self._double_click(SEND_AGAIN % order_id)

    def dismiss(self, route, order_id, reason):
        """Opens the route's set-aside records and dismisses the order's; an empty reason gives none."""
        self._open_set_aside(route)
        button = self._button(DISMISS % order_id)
        form = self._row(SET_ASIDE_CAPTION, str(order_id)).locator("form").filter(has=button)
        form.get_by_label(REASON_FIELD, exact=True).fill(reason)
        self._follow(button, "buttons %r" % (DISMISS % order_id))

    def asks_for_a_reason_problem(self):
        return self._refused_saying(REFUSED_STATUSES["refused"], NEEDS_A_REASON)

    def _shows_record_problem(self, order_id, state):
        """Why the page does not show the order's record in a state that matches the pattern, if it does not."""
        rows = self._rows(SET_ASIDE_CAPTION, SET_ASIDE_COLUMNS) or []
        shown = [row["state"] for row in rows if row["record"] == str(order_id)]
        if len(shown) == 1 and re.match(state, shown[0]):
            return None
        return "expected order %d %r, the records shown: %r at %s" % (order_id, state, rows, self.where())

    def shows_being_sent_again_problem(self, order_id):
        """Why the page that answers the press does not show the order's record being sent again, if it does not."""
        try:  # the button is gone once the press is answered
            expect(self._button(SEND_AGAIN % order_id)).to_have_count(0, timeout=ANSWERED_WITHIN_S * 1000)
        except AssertionError:
            pass  # the row below says how the record stands
        return self._shows_record_problem(order_id, "^%s$" % BEING_SENT_AGAIN)

    def shows_dismissed_problem(self, order_id, reason):
        return self._shows_record_problem(order_id, DISMISSED % re.escape(reason))

    # -- its settings -----------------------------------------------------------------------------------

    def _tries_row(self):
        return self._row(SETTINGS_CAPTION, TRIES)

    def start_edit_of_tries(self, route):
        """Opens the route's settings and the Edit of its tries: the form reads the version in force."""
        self._open("%s/settings" % route_path(route))
        self._follow(self._tries_row().get_by_role("link", name=EDIT % TRIES, exact=True), "links to edit the tries")

    def save_tries(self, value):
        """Fills the open Edit of the tries and presses Save."""
        row = self._tries_row()
        row.get_by_label(TRIES_FIELD, exact=True).fill(value)
        self._follow(row.get_by_role("button", name=SAVE, exact=True), "Save buttons of the tries")

    def give_back_tries(self, route):
        """Opens the route's settings and presses the tries' "Use the default" or "Use the code's value"."""
        self._open("%s/settings" % route_path(route))
        self._follow(self._tries_row().get_by_role("button", name=GIVE_BACK), "buttons to give back the tries")

    def _tries_shown(self, value):
        """The source the tries are shown with (None when they do not show that value), and what the page shows."""
        rows = self._rows(SETTINGS_CAPTION, SETTING_COLUMNS) or []
        shown = "the settings shown: %r at %s" % (rows, self.where())
        row = next((row for row in rows if row["setting"] == TRIES), None)
        if row is None or not re.match(VALUE_BELOW % re.escape(value), row["value"]):
            return None, shown
        return row["source"], shown

    def shows_default_tries_problem(self, value):
        """Why the page open does not show the tries' value as the product's default, if it does not."""
        source, shown = self._tries_shown(value)
        return None if source == FROM_THE_DEFAULT else "expected the tries %r, the default; %s" % (value, shown)

    def shows_operators_tries_problem(self, value):
        """Why the page open does not show the tries' value from one of the scenario's operators, with who and when."""
        source, shown = self._tries_shown(value)
        found = OPERATOR_SOURCE.match(source or "")
        if found is None or found["who"] not in {name for name, _role in (OPERATOR, *OPERATORS.values())}:
            return "expected the tries %r from an operator, by name, and when; %s" % (value, shown)
        return self._when_problem(found["at"], shown)

    def refused_as_changed_since_read(self):
        return self._refused_saying(REFUSED_STATUSES["changed since read"], (*CHANGED_SINCE_READ, TRIES))


class DeliveryPage(DashboardScreen):
    """/deliveries/<id>, opened from its route's page: its counts, attempts and the destination's answers."""

    def _fact(self, name):
        return " ".join(_words(text) for text in self.page.locator(FACT % name).all_inner_texts())

    def shows_counts_problem(self, attempts, applied, refused):
        """Why the page does not show that many attempts, records applied and records refused, if it does not."""
        rows = self._rows(ATTEMPTS_CAPTION, ATTEMPT_COLUMNS) or []
        shown = (len(rows), self._fact("Applied"), self._fact("Refused"))
        if shown == (attempts, str(applied), str(refused)):
            return None
        return "expected %d attempt, %d applied, %d refused; shown %r at %s" % (
            attempts, applied, refused, shown, self.where())  # fmt: skip

    def shows_refused_problem(self, order_id, reason):
        """Why the page does not show the destination's refusal of the order, with its reason, if it does not."""
        rows = self._rows(ANSWERS_CAPTION, ANSWER_COLUMNS) or []
        if {"record": str(order_id), "outcome": REFUSED, "reason": reason} in rows:
            return None
        return "expected order %d refused, saying %r; the answers shown: %r at %s" % (
            order_id,
            reason,
            rows,
            self.where(),
        )

    def _form_of(self, button):
        """The form of the button, and the button."""
        pressed = self.page.get_by_role("button", name=button, exact=True)
        return self.page.locator("main form").filter(has=pressed), pressed

    def skip(self, reason):
        """Presses Skip, its field Reason holding `reason` (an empty one gives none)."""
        form, button = self._form_of(SKIP)
        form.get_by_label(REASON_FIELD, exact=True).fill(reason)
        self._follow(button, "buttons %r" % SKIP)

    def undo_again(self, reason):
        """Presses Try the undo again, its field Reason holding `reason`."""
        self._press_with_reason(UNDO_AGAIN, reason)

    def give_up_undo(self, reason):
        """Presses Give up the undo, its field Reason holding `reason` (an empty one gives none)."""
        self._press_with_reason(GIVE_UP_UNDO, reason)

    def _press_with_reason(self, name, reason):
        form, button = self._form_of(name)
        form.get_by_label(REASON_FIELD, exact=True).fill(reason)
        self._follow(button, "buttons %r" % name)

    def shows_undo_stuck_problem(self, saying):
        """Why the fact "State" does not show the undo stuck, the destination's words beginning `saying`, if it does not."""
        shown = self._fact(STATE_FACT)
        if shown.startswith(STUCK_UNDO % saying):
            return None
        return "expected the undo stuck, saying %r; shown %r at %s" % (saying, shown, self.where())

    def shows_given_up_problem(self, reason):
        """Why the delivery is not shown applied, its undo given up with `reason` and half undone, if it is not."""
        shown = self._fact(STATE_FACT)
        if shown.startswith("applied ") and HALF_UNDONE in shown and shown.endswith(reason):
            return None
        return "expected it applied, its undo given up saying %r; shown %r at %s" % (reason, shown, self.where())

    def supersede(self, version, reason):
        """Chooses the later delivery of that version in Supersede's list "By", says why, and presses Supersede."""
        form, button = self._form_of(SUPERSEDE)
        choices = form.get_by_label(BY, exact=True)
        [label] = [each for each in choices.locator("option").all_inner_texts() if each.startswith(LATER % version)]
        choices.select_option(label=label)
        form.get_by_label(REASON_FIELD, exact=True).fill(reason)
        self._follow(button, "buttons %r" % SUPERSEDE)

    def asks_for_a_reason_problem(self):
        return self._refused_saying(REFUSED_STATUSES["refused"], NEEDS_A_REASON)

    def shows_state_problem(self, state, saying):
        """Why the fact "State" does not read the state followed by why, if it does not."""
        shown = self._fact(STATE_FACT)
        if shown == "%s %s" % (state, saying):
            return None
        return "expected the state %r, saying %r; shown %r at %s" % (state, saying, shown, self.where())

    def shows_superseded_by_problem(self, version):
        """Why the delivery is not shown superseded by the later delivery of that version, if it is not."""
        shown = (self._fact(STATE_FACT).split(" ", 1)[0], self._fact(SUPERSEDED_BY))
        if shown == ("superseded", "version %d" % version):
            return None
        return "expected it superseded by version %d; shown %r at %s" % (version, shown, self.where())

    def shows_retrying_problem(self, tries, error):
        """Why the fact "State" does not show it retrying after that many tries, naming the error, if it does not."""
        shown = self._fact(STATE_FACT)
        if shown.startswith(RETRYING % tries) and error in shown:
            return None
        return "expected it retrying after try %d, saying %r; shown %r at %s" % (tries, error, shown, self.where())
