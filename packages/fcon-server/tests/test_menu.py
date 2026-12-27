"""The dashboard's menu: grouped under headings, each group shown only when it holds an item the person may use (menu-by-role)."""

from fcon_server.run_views import RUNS_PATH, Who, shell


def test_an_operators_menu_is_grouped_under_headings() -> None:
    operator = Who("staging", "olive", "operator")

    groups = shell(operator, current=RUNS_PATH, heading="Runs", path=RUNS_PATH).groups

    assert [(group.heading, [item.text for item in group.items]) for group in groups] == [
        ("Monitor", ["Overview", "Runs", "Data", "Workers"]),
        ("Configure", ["Connections", "Connectors"]),
        ("Build", ["Flows", "Routes", "Packages"]),
    ]


def test_a_viewers_menu_is_monitor_only_though_a_viewer_may_open_connectors() -> None:
    viewer = Who("staging", "vera", "viewer")

    groups = shell(viewer, current=RUNS_PATH, heading="Runs", path=RUNS_PATH).groups

    assert [group.heading for group in groups] == ["Monitor"]
