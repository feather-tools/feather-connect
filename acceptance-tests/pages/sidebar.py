"""The sidebar of every page behind sign-in: which items its menu shows. The
names the specs use for the items, and the labels the page shows for them,
live here; the steps only ask questions."""

from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeout

MENU = "Main"  # the sidebar's accessible name (its `aria-label`)
NAVIGATION_WAIT_MS = 1500  # how long a click is given to start loading another page

# What the specs call an item -> the label the menu shows for it.
LABELS = {
    "overview": "Overview",
    "runs": "Runs",
    "deliveries": "Deliveries",
    "holds": "Holds",
    "connections": "Connections",
    "flows": "Flows",
    "datasets": "Datasets",
    "users": "Users",
    "tokens": "Tokens",
}


class Sidebar:
    def __init__(self, world):
        self.world = world

    @property
    def page(self) -> Page:
        return self.world.signed_out()  # the page the user signed in on

    def shown(self):
        """The text of every item the menu holds, built or planned, in order."""
        menu = self.page.get_by_role("navigation", name=MENU)
        return [text.strip() for text in menu.get_by_role("listitem").all_inner_texts()]

    def missing(self, names):
        """Of the items the spec names, those the menu does not show."""
        present = self.present(names)
        return [name for name in names if name not in present]

    def present(self, names):
        """Of the items the spec names, those the menu shows. A planned item's
        text starts with its label and goes on with when it is expected."""
        shown = self.shown()
        return [name for name in names if any(text.split()[:1] == [LABELS[name]] for text in shown)]

    def _item(self, name):
        """The menu's list item for the item the spec names (its text starts
        with the label), or None when the menu does not show it."""
        menu = self.page.get_by_role("navigation", name=MENU)
        for item in menu.get_by_role("listitem").all():
            if item.inner_text().split()[:1] == [LABELS[name]]:
                return item
        return None

    def planned(self, name):
        """(its text, marked not available?) of the item the spec names, or
        (None, False) when the menu does not show it. Not available is what a
        screen reader hears: an element in the item with aria-disabled="true"."""
        item = self._item(name)
        if item is None:
            return None, False
        return item.inner_text().strip(), item.locator('[aria-disabled="true"]').count() > 0

    def choose(self, name):
        """Click the item the spec names: (the page's address before, after).
        The click itself must work; then another page has NAVIGATION_WAIT_MS to start loading."""
        item = self._item(name)
        assert item is not None, "the menu does not show %s; it shows %s" % (name, self.shown())
        before = self.page.url
        item.click()
        try:
            self.page.wait_for_url(lambda url: url != before, timeout=NAVIGATION_WAIT_MS)
        except PlaywrightTimeout:
            pass  # no other page was loaded: the address stays as it was
        return before, self.page.url
