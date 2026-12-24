"""What waits on a route, and what a delivery sent, as an operator sees them in the browser: the page
/routes/<name>/what-waits, and the section "What was sent" of /deliveries/<id>.

The dashboard is the scenario's own product, on the database the prices are delivered in
(pages/price_project.py), so the page counts the changes the scenario sent.

What the pages hold (openspec/changes/dashboard-pages, issue #188):

- What waits has a table captioned "Rules" (Rule, Value in force, Source, Last 7 days), there once the route has a
  rule, and below it a form with the fields "Name" and "Rule" and a button "Try". Trying asks for the page again with
  the value in its address; it then says "'price moves over 30%' would have held 1 change of the last 7 days. Nothing
  is saved yet." and has a button "Save <name>". A rule of the operator's has the source "operator: <who>, <when>".
- "What was sent" lists the delivery's changes as a hold does (pages/hold_pages.py): each a `details.change-line`
  whose summary has its key and what changes, which opens to a table with the columns Field, The source had, Was sent
  and There before; there is no button to approve or reject.

Every route, caption, label, column and text the steps rely on lives here; the steps only ask questions.
"""

from pages.connection_pages import OPERATOR, OPERATOR_SOURCE, DashboardScreen
from pages.hold_pages import CHANGE, MOVES, SAYS, TITLE
from pages.price_project import PRICE
from pages.route_pages import route_path

RULES_CAPTION = "Rules"
RULE_COLUMNS = {"rule": "Rule", "value": "Value in force", "source": "Source"}
NAME_FIELD, RULE_FIELD, TRY, SAVE = "Name", "Rule", "Try", "Save %s"
LIMIT_NAME = "price-limit"  # what the operator calls the rule; the words name only its limit
PRICE_LIMIT = "%s moves over %s"
WOULD_HAVE_HELD = "would have held %d change%s of the last 7 days."
TRIED = ".tried"
DECIDING = ("Approve", "Reject", "Send", "Delete")  # how a button that decides begins


def _words(text):
    return " ".join(text.split())


class WhatWaitsPage(DashboardScreen):
    """/routes/<name>/what-waits: a route's rules, tried before they are saved."""

    def try_price_limit(self, route, limit):
        """Types a rule about how far a price may move, and tries it."""
        self._open("%s/what-waits" % route_path(route))
        self.page.get_by_label(NAME_FIELD, exact=True).fill(LIMIT_NAME)
        self.page.get_by_label(RULE_FIELD, exact=True).fill(PRICE_LIMIT % (PRICE, limit))
        self._follow(self.page.get_by_role("button", name=TRY, exact=True), "buttons %r" % TRY)

    def would_have_held_problem(self, count):
        """Why the page does not say the rule tried would have held that many changes, if it does not."""
        expected = WOULD_HAVE_HELD % (count, "" if count == 1 else "s")
        said = _words(" ".join(self.page.locator(TRIED).all_inner_texts()))
        return None if expected in said else "expected %r, the page says %r at %s" % (expected, said, self.where())

    def saved_nothing_problem(self, route):
        """Why the route has a rule already, on its page opened anew in another tab, if it has."""
        answer = self.page.request.get(self.page.url.split("?")[0])
        if answer.status == 200 and LIMIT_NAME not in answer.text():
            return None
        return "the page of %s, answered %d, names %r before it was saved" % (route, answer.status, LIMIT_NAME)

    def save(self):
        """Saves the rule tried."""
        name = SAVE % LIMIT_NAME
        self._follow(self.page.get_by_role("button", name=name, exact=True), "buttons %r" % name)

    def shows_operators_limit_problem(self, route, limit):
        """Why the route's page does not show the limit as this operator's, set during the scenario, if it does not."""
        self._open("%s/what-waits" % route_path(route))
        rows = self._rows(RULES_CAPTION, RULE_COLUMNS) or []
        row = next((row for row in rows if row["rule"] == LIMIT_NAME), None)
        if row is None or row["value"] != PRICE_LIMIT % (PRICE, limit):
            return "expected the rule %r, the rules shown: %r at %s" % (PRICE_LIMIT % (PRICE, limit), rows, self.where())
        source = OPERATOR_SOURCE.match(row["source"])
        if source is None or source["who"] != OPERATOR[0]:
            return "expected a source naming %s and the time, shown %r" % (OPERATOR[0], row["source"])
        return self._when_problem(source["at"], row["source"])


class WhatWasSent(DashboardScreen):
    """The changes a delivery sent, on its page."""

    def price_went_problem(self, item, before, price):
        """Why the page does not show the item's price going from `before` to `price`, if it does not."""
        expected = MOVES.rsplit(",", 1)[0] % (PRICE, before, price)
        lines = self.page.locator(CHANGE)
        shown = [(_words(line.locator(TITLE).inner_text()), _words(" ".join(line.locator(SAYS).all_inner_texts())))
                 for line in lines.all()]  # fmt: skip
        if any(title == str(item) and says.startswith(expected) for title, says in shown):
            return None
        return "expected item %s saying %r, the changes shown: %r at %s" % (item, expected, shown[:10], self.where())

    def offers_a_decision(self):
        """The buttons of the page that would decide something."""
        names = [_words(text) for text in self.page.locator("main button").all_inner_texts()]
        return [name for name in names if name.startswith(DECIDING)]
