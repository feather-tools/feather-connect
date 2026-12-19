"""The dashboard's menu: grouped under headings, each group shown only when it holds an item the person may use (menu-by-role)."""

from fcon_server.run_views import RUNS_PATH, Who, shell


def test_an_operators_menu_is_grouped_under_monitor_and_configure() -> None:
    operator = Who("staging", "olive", "operator")

    groups = shell(operator, current=RUNS_PATH, heading="Runs", path=RUNS_PATH).groups

    assert [(group.heading, [item.text for item in group.items]) for group in groups] == [
        ("Monitor", ["Overview", "Runs", "Deliveries"]),
        ("Configure", ["Connections"]),
    ]
