"""The sidebar of every page behind sign-in: which items its menu shows. The
names the specs use for the items, and the labels the page shows for them,
live here; the steps only ask questions."""

from playwright.sync_api import Page

MENU = "Main"  # the sidebar's accessible name (its `aria-label`)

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

    def planned(self, name):
        """(its text, marked not available?) of the item the spec names, or
        (None, False) when the menu does not show it. Not available is what a
        screen reader hears: an element in the item with aria-disabled="true"."""
        menu = self.page.get_by_role("navigation", name=MENU)
        for item in menu.get_by_role("listitem").all():
            text = item.inner_text().strip()
            if text.split()[:1] == [LABELS[name]]:
                return text, item.locator('[aria-disabled="true"]').count() > 0
        return None, False
