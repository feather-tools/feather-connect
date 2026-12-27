"""The dashboard's menu: grouped under headings, each group shown only to the people it is for (menu-by-role)."""

import pytest

from fcon_server.run_views import RUNS_PATH, Who, shell

MONITOR = ("Monitor", ["Overview", "Runs", "Data", "Workers"])
APPROVALS = ("Approvals", ["Holds"])
CONFIGURE = ("Configure", ["Flows", "Routes", "Packages", "Connections", "Connectors"])
ADMINISTRATION = ("Administration", ["Users", "API tokens", "Audit log", "Registry"])


@pytest.mark.parametrize(
    ("role", "may_decide_holds", "groups"),
    [
        ("viewer", False, [MONITOR]),
        ("viewer", True, [MONITOR]),
        ("operator", False, [MONITOR, CONFIGURE]),
        ("operator", True, [MONITOR, APPROVALS, CONFIGURE]),
        ("administrator", False, [MONITOR, CONFIGURE, ADMINISTRATION]),
        ("administrator", True, [MONITOR, APPROVALS, CONFIGURE, ADMINISTRATION]),
    ],
)
def test_the_menu_holds_the_groups_for_the_person(
    role: str, may_decide_holds: bool, groups: list[tuple[str, list[str]]]
) -> None:
    """A viewer's menu is Monitor only, even with the right to decide holds, and though a viewer may open Connectors."""
    who = Who("staging", "ann", role, may_decide_holds=may_decide_holds)

    shown = shell(who, current=RUNS_PATH, heading="Runs", path=RUNS_PATH).groups

    assert [(group.heading, [item.text for item in group.items]) for group in shown] == groups
