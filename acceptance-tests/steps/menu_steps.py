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


@then(r"the menu shows (?P<item>[a-z]+) as not available yet, planned for (?P<release>\S+)")
def step_menu_shows_planned(context, item, release):
    text, not_available = context.sidebar.planned(item)
    assert text is not None, "the menu does not show %s; it shows %s" % (item, context.sidebar.shown())
    assert not_available, "the menu shows %s as available: %r" % (item, text)
    assert release in text.split(), "the menu shows %s without %s: %r" % (item, release, text)


@then(r"choosing (?P<item>[a-z]+) leaves the user on the same page")
def step_choosing_leaves_on_same_page(context, item):
    before, after = context.sidebar.choose(item)
    assert after == before, "choosing %s took the user from %s to %s" % (item, before, after)


use_step_matcher("parse")  # back to the matcher every other steps file expects
