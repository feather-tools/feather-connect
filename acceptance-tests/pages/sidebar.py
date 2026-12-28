"""The sidebar of every page behind sign-in: the groups of its menu, and the pages each group holds.

The menu is the navigation called "Main". Each group is a heading with the list of its links right
after it; a group that is not for the person is not in the page at all.
"""

from playwright.sync_api import Page

MENU = "Main"  # the sidebar's accessible name (its `aria-label`)


class Sidebar:
    def __init__(self, world):
        self.world = world

    @property
    def page(self) -> Page:
        return self.world.signed_out()  # the page the user signed in on

    def groups(self):
        """The menu as shown: each group's heading -> the texts of its links, both in the page's order."""
        menu = self.page.get_by_role("navigation", name=MENU)
        shown = {}
        for heading in menu.get_by_role("heading").all():
            links = heading.locator("xpath=following-sibling::*[1]").get_by_role("link")
            shown[heading.inner_text().strip()] = [text.strip() for text in links.all_inner_texts()]
        return shown
