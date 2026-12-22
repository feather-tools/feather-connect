"""The simulator's control page, as a person sees the simulated ERP 1 on
it: the system's section, labelled by its title, and in it the table of the
events it sent to the hub. Every label, caption and column lives here (the
build contract of openspec/changes/erp-simulator, design decision 8.2,
and /work/briefs/132-qa-binding.md); the steps only ask questions.

What the page holds for ERP 1:

- A card, `<section>` labelled by its `<h2>` "ERP 1", showing one tab at a time; the one shown
  is chosen in the address's query (`/?erp-1=sent`).
- On its Sent tab, a table captioned "Events sent to the hub" (columns When, Event, Key, Answer), a row per push, the
  Event `price.changed`, the Key naming the price (its condition record, or its push's key) and the Answer the hub's status and
  phrase ("202 Accepted"); it refreshes itself with the page's other live parts (every 2 seconds).
"""

from playwright.sync_api import expect

SENT_TAB = "/?erp-1=sent"
SYSTEM_TITLE = "ERP 1"
EVENTS_CAPTION = "Events sent to the hub"
WHEN, EVENT, KEY, ANSWER = "When", "Event", "Key", "Answer"
SHOWN_WITHIN_MS = 10_000  # the live parts refresh every 2 seconds


class ErpControlPage:
    """The user's browser on the control page of the scenario's simulator, at ERP 1."""

    def __init__(self, world, simulator, accessibility):
        self.world = world
        self.simulator = simulator
        self.accessibility = accessibility
        self.page = None

    def open(self):
        """Opens the control page at ERP 1's Sent tab in the user's browser and checks it for accessibility."""
        self.page = self.world.signed_out()
        self.page.goto(self.simulator.url(SENT_TAB))
        expect(self._section()).to_be_visible()
        self.accessibility.check("the simulator's control page, with ERP 1", self.page)
        return self.page

    def _section(self):
        return self.page.get_by_role("region", name=SYSTEM_TITLE, exact=True)

    def _events(self):
        return self._section().get_by_role("table", name=EVENTS_CAPTION, exact=True)

    def _rows(self):
        """The rows of the "Events sent to the hub" table, each as {column: text}."""
        table = self._events()
        headers = [text.strip() for text in table.get_by_role("columnheader").all_inner_texts()]
        rows = []
        for row in table.get_by_role("row").all():
            cells = row.locator("td, th")
            if row.get_by_role("columnheader").count() == cells.count():
                continue  # the header row
            texts = [text.strip() for text in cells.all_inner_texts()]
            rows.append(dict(zip(headers, texts, strict=False)))
        return rows

    def shows_event(self, event, keys, answer):
        """(yes?, rows shown): whether the page, opened now, comes to show the
        event `event` for one of `keys` with an answer holding `answer`, within SHOWN_WITHIN_MS.
        """
        self.open()
        expect(self._events()).to_be_visible()
        rows = self._events().get_by_role("row").filter(has_text=event).filter(has_text=answer)
        try:
            expect(rows.first).to_be_visible(timeout=SHOWN_WITHIN_MS)
        except AssertionError:
            return False, self._rows()
        shown = self._rows()
        found = [
            one for one in shown
            if one.get(EVENT) == event and one.get(KEY) in keys and answer.lower() in one.get(ANSWER, "").lower()
        ]  # fmt: skip
        return bool(found), shown

    def accessibility_problems(self):
        """Every accessibility problem found on the pages checked in this scenario."""
        return self.accessibility.problems()
