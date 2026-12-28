"""What waits on a route, and what a delivery sent, as an operator sees them in the browser: the page
/routes/<name>/what-waits, and the section "What was sent" of /deliveries/<id>.

The dashboard is the scenario's own product, on the database the prices are delivered in
(pages/price_project.py), so the page counts the changes the scenario sent.

What the pages hold (openspec/changes/dashboard-pages, issue #188; openspec/changes/approval-ticks, issue #198):

- What waits has a section "Needs approval": a table captioned "Needs approval" (Needs approval, What waits, Source,
  Last 7 days), a row per choice, each with a checkbox labelled "Every delete", "Every new record", "Every update" or,
  for the flow's own code, the rule's name, and a select "What waits for <that label>". A row the flow requires has
  its checkbox ticked and disabled, a badge "required by the flow" and the words "The flow requires it, so it can't be
  unticked."; in the mode "No approval" every other checkbox is unticked and disabled, and the section says so. The
  form's button "Save choices" is answered with a redirect back to the page. A box stands for the setting
  `approval-rule.any-delete`, `-any-new` or `-any-update` (pages/approval_rules.py).
- A table captioned "Rules" (Rule, Value in force, Source, Last 7 days), there once the route has a rule, shows each
  rule's line with symbols (`price change > 30%`). Below it "Add a rule", a form with "Column" (a select of the fields
  sent in the last 7 days, or a text field when none were), "Condition", "Value", "What waits" and a button "Try".
  Trying asks for the page again with the choices in its address; it then says "'price change > 30%' would have held
  1 change of the last 7 days. Nothing is saved yet." and has a button "Save <name>", the name made by the page
  (`price-change`). A rule of the operator's has the source "operator: <who>, <when>".
- "What was sent" lists the delivery's changes as a hold does (pages/hold_pages.py): each a `details.change-line`
  whose summary has its key and what changes, which opens to a table with the columns Field, The source had, Was sent
  and There before; there is no button to approve or reject.

Every route, caption, label, column and text the steps rely on lives here; the steps only ask questions.
"""

from pages.connection_pages import OPERATOR, OPERATOR_SOURCE, DashboardScreen
from pages.hold_pages import CHANGE, MOVES, SAYS, TITLE
from pages.price_project import PRICE
from pages.route_pages import route_path

WHAT_WAITS_PATH = "%s/what-waits"

# The choices ticked: each choice, by the spec's words, and its checkbox's label.
CHOICES_CAPTION = "Needs approval"
CHOICE_COLUMNS = {"choice": "Needs approval", "waits": "What waits", "source": "Source"}
CHOICES = {"every delete": "Every delete", "every new record": "Every new record", "every update": "Every update"}
SAVE_CHOICES = "Save choices"
REQUIRED_BADGE = "required by the flow"
CANT_UNTICK = "The flow requires it, so it can't be unticked."
NO_APPROVAL_NOTICE = 'In "No approval" only what the flow requires waits.'

# The rules, and the rule maker below them.
RULES_CAPTION = "Rules"
RULE_COLUMNS = {"rule": "Rule", "value": "Value in force", "source": "Source"}
COLUMN_FIELD, CONDITION_FIELD, VALUE_FIELD, WAITS_FIELD = "Column", "Condition", "Value", "What waits"
CHANGES_BY_PERCENT = "changes by more than a percentage"
THE_CHANGE = "the change"
TRY, SAVE = "Try", "Save %s"
LIMIT_NAME = "price-change"  # the name the page makes for a rule of how far a price moves
PRICE_LIMIT = "%s change > %s"
WOULD_HAVE_HELD = "would have held %d change%s of the last 7 days."
TRIED = ".tried"
DECIDING = ("Approve", "Reject", "Send", "Delete")  # how a button that decides begins
_BOX_LABEL = "box => box.labels.length ? box.labels[0].innerText : (box.getAttribute('aria-label') || '')"


def _words(text):
    return " ".join(text.split())


class WhatWaitsPage(DashboardScreen):
    """/routes/<name>/what-waits: the choices a route's operator ticks, and its rules, made and tried before they are
    saved."""

    def open(self, route):
        """Opens the route's page."""
        self._open(WHAT_WAITS_PATH % route_path(route))

    # -- the choices ticked --------------------------------------------------------------------------

    def _box(self, choice):
        """The checkbox of a choice, by the spec's words; fails unless the page has exactly one."""
        box = self.page.get_by_role("checkbox", name=CHOICES[choice], exact=True)
        if box.count() != 1:
            raise AssertionError("%d checkboxes %r (expected 1) at %s" % (box.count(), CHOICES[choice], self.where()))
        return box

    def _save_box(self, choice, ticked):
        """Ticks or unticks the choice on the page open now, saves the choices, and checks that the page it is sent
        back to shows the box so."""
        self._box(choice).set_checked(ticked)
        self._follow(self.page.get_by_role("button", name=SAVE_CHOICES, exact=True), "buttons %r" % SAVE_CHOICES)
        if self._box(choice).is_checked() != ticked:
            raise AssertionError("%r is %sticked after saving, at %s" % (
                CHOICES[choice], "un" if ticked else "", self.where()))  # fmt: skip

    def tick(self, route, choice):
        """Opens the route's page, ticks the choice and saves the choices."""
        self.open(route)
        self._save_box(choice, ticked=True)

    def untick(self, choice):
        """Unticks the choice on the route's page open now, and saves the choices."""
        self._save_box(choice, ticked=False)

    def _choice_rows(self):
        """The rows of the table of choices, each {column key: text}; fails when the page has no such table."""
        rows = self._rows(CHOICES_CAPTION, CHOICE_COLUMNS)
        if rows is None:
            raise AssertionError("no table %r at %s" % (CHOICES_CAPTION, self.where()))
        return rows

    def unticked_as_flows_problem(self, choice):
        """Why the choice is not shown unticked with a source other than an operator's, if it is not."""
        if self._box(choice).is_checked():
            return "%r is still ticked at %s" % (CHOICES[choice], self.where())
        row = next((row for row in self._choice_rows() if row["choice"].startswith(CHOICES[choice])), None)
        if row is None or OPERATOR_SOURCE.match(row["source"]):
            return "expected %r with the flow's source, the choices shown: %r" % (CHOICES[choice], self._choice_rows())
        return None

    def only_ticked_problem(self, choice):
        """Why the choice is not the only box ticked, every other one unticked and disabled under the notice of the
        mode "No approval", if it is not."""
        boxes = self.page.get_by_role("table", name=CHOICES_CAPTION, exact=True).get_by_role("checkbox")
        if not boxes.count():
            return "no checkboxes in the table %r at %s" % (CHOICES_CAPTION, self.where())
        shown = [(_words(box.evaluate(_BOX_LABEL)), box.is_checked(), box.is_disabled()) for box in boxes.all()]
        wrong = [(label, checked, disabled) for label, checked, disabled in shown
                 if (label == CHOICES[choice]) != checked or not (checked or disabled)]  # fmt: skip
        if wrong:
            return "expected only %r ticked and the others disabled, the boxes (label, ticked, disabled): %r at %s" % (
                CHOICES[choice], shown, self.where())  # fmt: skip
        said = _words(self.page.locator("main").inner_text())
        return None if NO_APPROVAL_NOTICE in said else "the page does not say %r at %s" % (NO_APPROVAL_NOTICE, self.where())

    def required_problem(self, choice):
        """Why the choice is not shown ticked, disabled and required by the flow, if it is not."""
        box = self._box(choice)
        if not (box.is_checked() and box.is_disabled()):
            return "%r is ticked: %s, disabled: %s at %s" % (
                CHOICES[choice], box.is_checked(), box.is_disabled(), self.where())  # fmt: skip
        row = _words(self.page.locator("tr").filter(has=box).inner_text())
        missing = [words for words in (REQUIRED_BADGE, CANT_UNTICK) if words not in row]
        return "the row of %r says %r, without %r" % (CHOICES[choice], row, missing) if missing else None

    # -- the rule maker -------------------------------------------------------------------------------

    def _choose(self, label, value):
        """Chooses `value` in the field labelled so: a select's option, or a text field's text."""
        field = self.page.get_by_label(label, exact=True)
        if field.count() != 1:
            raise AssertionError("%d fields %r (expected 1) at %s" % (field.count(), label, self.where()))
        if field.evaluate("field => field.tagName") == "SELECT":
            field.select_option(label=value)
        else:
            field.fill(value)

    def try_price_limit(self, route, limit):
        """Opens the route's page and makes, with the rule maker, a rule for a price that moves more than `limit`
        (such as 30%), holding that change alone; then tries it."""
        self.open(route)
        self._choose(COLUMN_FIELD, PRICE)
        self._choose(CONDITION_FIELD, CHANGES_BY_PERCENT)
        self._choose(VALUE_FIELD, limit.rstrip("%"))
        self._choose(WAITS_FIELD, THE_CHANGE)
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
        self.open(route)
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
