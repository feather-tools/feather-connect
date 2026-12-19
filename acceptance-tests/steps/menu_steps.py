"""Steps of the dashboard's menu (dashboard-basics): which items it shows each person.

An item list is "runs, connections, flows": names joined by ", ". These steps
use regular expressions, which behave matches against the whole sentence, so
that a list never swallows a longer sentence about one item, such as "the menu
shows flows as not available yet, ..."."""

from behave import then, use_step_matcher

use_step_matcher("re")

ITEM_LIST = r"(?P<items>[a-z]+(?:, [a-z]+)*)"


def _names(items):
    """The item names of a list such as "runs, connections"."""
    return items.split(", ")


@then(r"the menu shows " + ITEM_LIST)
def step_menu_shows(context, items):
    missing = context.sidebar.missing(_names(items))
    assert not missing, "the menu does not show %s; it shows %s" % (missing, context.sidebar.shown())


@then(r"the menu does not show " + ITEM_LIST)
def step_menu_does_not_show(context, items):
    present = context.sidebar.present(_names(items))
    assert not present, "the menu shows %s; it shows %s" % (present, context.sidebar.shown())


use_step_matcher("parse")  # back to the matcher every other steps file expects
