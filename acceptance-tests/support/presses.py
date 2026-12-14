"""A hurried person's double press: one button pressed twice, a tenth of a second apart; and the slow
server that makes a double press a real test.

Shared by the scenarios that check a second press sends nothing (Reload on the runs, Save on a
connection's page, Run now, Test connection). The mouse presses where the button is: a locator's
click would wait for the first press's page to answer, so the second press would never land on the
old page.
"""

import time

BETWEEN_PRESSES_S = 0.1
SLOW_ANSWER_S = 1.0  # how late a slow server's answer to a form comes


def press_twice(page, button, timeout=None):
    """Presses the button (a locator) twice, BETWEEN_PRESSES_S apart; waits `timeout` ms at most for it to show."""
    box = button.bounding_box(timeout=timeout)
    if box is None:
        raise AssertionError("no button to press at %s" % page.url)
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.click(x, y)
    time.sleep(BETWEEN_PRESSES_S)
    page.mouse.click(x, y)


def answer_forms_slowly(page, at):
    """From now on the answer to every form the page posts to an address `at(url)` accepts comes SLOW_ANSWER_S late."""

    def slowly(route):
        if route.request.method == "POST":
            time.sleep(SLOW_ANSWER_S)  # a second press has had its chance to send
        route.continue_()

    page.route(at, slowly)
