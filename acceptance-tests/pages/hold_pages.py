"""The dashboard's Holds pages, as an approver sees them in the browser: the holds at /holds, a hold's page
at /holds/<id>, and the page that says what a decision will do.

The dashboard is the scenario's own product: the environment `fcon holds` calls (pages/approvals.py), on the
database the prices are delivered in, so the page and the command show the same holds.

What the pages hold (openspec/changes/dashboard-pages, design decisions 10 to 12):

- The sidebar's item "Holds" leads to the list, a table captioned "Holds": Slice (a link to the hold), Route,
  Why it waits, Changes, Waiting for and State. One who is no approver is answered 403, whatever their role.
- A hold's page opens with a line (`.opening`) such as "1 change waits to go to shop-flows.tills. 199 others of
  the delivery already went.", and buttons "Approve all" and "Reject all". A table of groups follows, captioned
  "By reason", or "By <field>" at ?by=field, each with a button "Approve" and "Reject", naming its group to a
  screen reader. Then the changes, each a `details.change-line`: its summary has the record's title in bold, its
  key when the title is another, and what changes ("price 100.00 → 200.00, +100%"); it opens to a table with the
  columns Field, The source has, Would be sent and There now.
- Each button leads to a page that changes nothing, whose forms say what they do: "Send 1 change" and "Delete 40
  records", each on its own. A form that works is answered with a redirect to the hold's page.
- To an approver who may not see personal data no value is shown, only each key and why it waits.

Every route, caption, label, column and text the steps rely on lives here; the steps only ask questions.
"""

import re
from urllib.parse import urlparse

from pages.approval_rules import PRICE_MOVES
from pages.connection_pages import DashboardScreen
from pages.price_project import PRICE
from support.presses import answer_forms_slowly

LIST_PATH = "/holds"
LIST_CAPTION = "Holds"
LIST_COLUMNS = {"slice": "Slice", "route": "Route", "why": "Why it waits", "changes": "Changes", "state": "State"}
WAITING_STATE = "Waiting"

OPENING = ".opening"
WAITS_TO_GO = "%s to go to %s."  # how many changes wait, and the route
CHANGE = "details.change-line"
TITLE, KEY, SAYS, WHY = "summary strong", "summary .detail", "summary .says", "summary .why"
MOVES = "%s %s → %s, %s"  # a field, its value now, the one that would be sent, and by how much it moves
FIELD_COLUMNS = ["Field", "The source has", "Would be sent", "There now"]
BY_FIELD = "?by=field"

APPROVE_ALL = "Approve all"
APPROVE_GROUP = "Approve %s"
SEND, DELETE = "Send %s", "Delete %s"
REASON = "Reason"

HOLD_TABLE, UPDATE, APPROVED = "fcon.hold", "update", "approved"


def _changes(count):
    """A number of changes as the pages say it."""
    return "%d change%s" % (count, "" if count == 1 else "s")


def _words(text):
    return " ".join(text.split())


class HoldPages(DashboardScreen):
    """The list of holds, a hold, and the confirmation of its decision."""

    def __init__(self, world_, approvals, audit_log):
        super().__init__(world_)
        self.approvals = approvals  # pages/approvals.py: which hold waits on a route
        self.audit_log = audit_log
        self.slow = False
        self.hold = None  # the hold opened last, as `fcon holds` lists it

    # -- opening them ---------------------------------------------------------------------

    def open(self):
        self._go(LIST_PATH)

    def _path(self, route):
        """The page of the one hold waiting on the route."""
        self.hold = self.approvals.only_hold(route)
        return "%s/%s" % (LIST_PATH, self.hold["id"])

    def open_hold(self, route, grouped=""):
        """The page of the one hold waiting on the route, found in the list and opened."""
        path = self._path(route)
        self._open(LIST_PATH)
        link = self._table(LIST_CAPTION).locator('a[href="%s"]' % path)
        self._follow(link, "links to the hold on %s" % route)
        if grouped:
            self._open(path + grouped)

    def server_slow(self):
        """From now on the server's answer to every form of the Holds pages comes late (support/presses.py)."""
        self.slow = True
        answer_forms_slowly(self.page, lambda url: urlparse(url).path.startswith(LIST_PATH + "/"))

    # -- who may ---------------------------------------------------------------------------

    def refused_problem(self):
        """Why the list was not refused: a 403, with no hold listed."""
        return self._page_refused_problem(LIST_CAPTION, "shop-flows")

    def approval_refused_problem(self, route):
        """Why approving the hold, posted without the page's button, is not refused to this person, if it is not."""
        path = self._path(route)
        fields = {"decision": "approve", "version": str(self.hold["row_version"]), "reason": "sent by hand"}
        return self._post_by_hand("%s/decide" % path, fields)

    # -- the list -----------------------------------------------------------------------------

    def lists_problem(self, store, route, count, reason):
        """Why the list does not show the route's one hold so: of the store, with that many changes, for that reason."""
        rows = self._rows(LIST_CAPTION, LIST_COLUMNS) or []
        name = self.approvals.project.full_name(route)
        found = [row for row in rows if row["route"] == name]
        expected = {"route": name, "why": reason, "changes": str(count), "state": WAITING_STATE}
        if len(found) == 1 and str(store) in found[0].pop("slice") and found[0] == expected:
            return None
        return "expected the row %r of store %s, the holds listed: %r at %s" % (expected, store, rows, self.where())

    # -- a hold --------------------------------------------------------------------------------

    def opens_with_problem(self, count, route):
        """Why the page does not open with that many changes waiting to go to the route, if it does not."""
        waits = "%s %s" % (_changes(count), "waits" if count == 1 else "wait")
        expected = WAITS_TO_GO % (waits, self.approvals.project.full_name(route))
        shown = _words(" ".join(self.page.locator(OPENING).all_inner_texts()))
        return None if shown.startswith(expected) else "expected %r, it opens with %r" % (expected, shown)

    def _change(self, item):
        """The line of the item's one change, as a locator."""
        named = re.compile(r"^\s*%s\s*$" % item)
        lines = self.page.locator(CHANGE)
        found = lines.filter(has=self.page.locator("%s, %s" % (TITLE, KEY)).filter(has_text=named))
        if found.count() != 1:
            shown = [_words(text) for text in lines.all_inner_texts()]
            raise AssertionError("%d changes of item %s (expected 1): %r" % (found.count(), item, shown[:10]))
        return found

    def _in_change(self, item, part):
        """The text of a part of the item's line, "" when it has none."""
        return _words(" ".join(self._change(item).locator(part).all_inner_texts()))

    def price_moves_problem(self, item, now, price, moved):
        """Why the item's line does not say its price goes from `now` to `price`, by so much, if it does not."""
        expected = MOVES % (PRICE, now, price, moved)
        says = self._in_change(item, SAYS)
        return None if expected in says.split("; ") else "expected %r, the line says %r" % (expected, says)

    def opened_problem(self, item, now, price):
        """Why the item's line does not open to the price at the source, as it would be sent and there now, if so."""
        line = self._change(item)
        table = line.get_by_role("table")
        if table.count():
            return "the change of item %s is open before anyone opens it" % item
        line.locator("summary").click()
        headings = [_words(text) for text in table.get_by_role("columnheader").all_inner_texts()]
        row = table.locator("tbody tr").filter(has=self.page.locator("th", has_text=re.compile(r"^\s*%s\b" % PRICE)))
        cells = [_words(text) for text in row.locator("td").all_inner_texts()]
        if headings == FIELD_COLUMNS and cells == [price, price, now]:
            return None
        return "expected %r under %r, shown %r under %r" % ([price, price, now], FIELD_COLUMNS, cells, headings)

    def waits_by_rule_problem(self, item):
        """Why the page does not show the item waiting, and the name of the rule that holds it, if it does not."""
        why = self._in_change(item, WHY)
        if why and self.page.get_by_role("link", name=PRICE_MOVES, exact=True).count() == 1:
            return None
        return "item %s waits because %r, and no group is called %r" % (item, why, PRICE_MOVES)

    def values_shown(self, values):
        """Those of the values that are anywhere in a page the scenario was answered, its address included."""
        return [value for value in values if any(value in address + html for address, html in self.sources)]

    def titled_problem(self, item, title):
        """Why the item's line is not titled so, with its number beside it, if it is not."""
        shown = (self._in_change(item, TITLE), self._in_change(item, KEY))
        return None if shown == (title, str(item)) else "the change is titled %r" % (shown,)

    # -- deciding ---------------------------------------------------------------------------------

    def _button(self, name):
        return self.page.get_by_role("button", name=name, exact=True)

    def _press(self, name):
        self._follow(self._button(name), "buttons %r" % name)

    def start_to_approve(self, route):
        """Opens the hold and presses Approve all: the page that says what it will do."""
        self.open_hold(route)
        self._press(APPROVE_ALL)

    def approve_department(self, route, department, count=1):
        """Groups the hold by its department, approves that one, and confirms its `count` changes."""
        self.open_hold(route, BY_FIELD)
        self._press(APPROVE_GROUP % department)
        self.send(count)

    def send(self, count):
        """Confirms the `count` changes, on the confirmation open."""
        self._press(SEND % _changes(count))

    def offers_problem(self, changes, deletes):
        """Why the confirmation does not offer the changes and the deletes each in a form of its own, if it does not."""
        names = [SEND % _changes(changes), DELETE % ("%d records" % deletes)]
        forms = [self._button(name).locator("xpath=ancestor::form") for name in names]
        if [form.count() for form in forms] == [1, 1] and forms[0].locator("button", has_text=names[1]).count() == 0:
            return None
        shown = [_words(text) for text in self.page.locator("main button").all_inner_texts()]
        return "expected the buttons %r, each in its own form, shown %r at %s" % (names, shown, self.where())

    def double_click_send(self, route, count=1):
        """Starts to approve the hold, then presses the confirmation's Send twice."""
        if not self.slow:
            raise AssertionError("the scenario did not slow the server: a double click would prove nothing")
        self.start_to_approve(route)
        name = SEND % _changes(count)
        self._press_twice(self._button(name), "buttons %r" % name)

    def approved_once_problem(self):
        """Why the hold decided last was not approved exactly once, as the audit log keeps it, if so."""
        decided = [record["after"].get("state") for record in self.audit_log.records()
                   if (record["table_name"], record["action"]) == (HOLD_TABLE, UPDATE)
                   and self.hold["id"] in str(record["row_key"])]  # fmt: skip
        return None if decided == [APPROVED] else "the hold was decided %d times: %r" % (len(decided), decided)
