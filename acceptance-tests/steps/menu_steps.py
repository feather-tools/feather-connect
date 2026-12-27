"""Steps of the dashboard's menu (dashboard-basics): which groups it shows each person, and what each holds.

Groups and pages are named as the menu shows them, joined by ", " and in the menu's order."""

from behave import then


@then("the menu shows the groups {groups}, and no other")
def step_menu_shows_groups(context, groups):
    shown = context.sidebar.groups()
    assert list(shown) == groups.split(", "), "the menu's groups are %s" % list(shown)


@then("the menu's group {group} holds {pages}")
def step_menu_group_holds(context, group, pages):
    shown = context.sidebar.groups()
    assert shown.get(group) == pages.split(", "), "the menu is %s" % shown
