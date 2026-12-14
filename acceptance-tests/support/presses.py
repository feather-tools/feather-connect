"""A hurried person's double press: one button pressed twice, a tenth of a second apart.

Shared by the scenarios that check a second press sends nothing (Reload on the runs, Save on a
connection's page). The mouse presses where the button is: a locator's click would wait for the
first press's page to answer, so the second press would never land on the old page.
"""

import time

BETWEEN_PRESSES_S = 0.1


def press_twice(page, button, timeout=None):
    """Presses the button (a locator) twice, BETWEEN_PRESSES_S apart; waits `timeout` ms at most for it to show."""
    box = button.bounding_box(timeout=timeout)
    if box is None:
        raise AssertionError("no button to press at %s" % page.url)
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.click(x, y)
    time.sleep(BETWEEN_PRESSES_S)
    page.mouse.click(x, y)
