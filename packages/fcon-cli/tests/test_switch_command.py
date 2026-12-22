"""Tests of `fcon switch`, `fcon packages` and `fcon retry --on-switched-on-version` (package-switch, design decisions 6 and 7).

Each posts to, or reads, the environment's API and says what came back: the switch asked for
(waiting for a worker, or until a worker has started the version), already on, cancelled or
restarted; each package's switched-on version, checksum and switch. The API's call is a stand-in
here, recording what was asked; the server's own tests switch for real.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fcon_cli import installing, server_commands, switching
from fcon_cli.environments import Environment

TOKEN = "fcon_" + "t" * 43
CHECKSUM = "c" * 64
type Fcon = Callable[..., tuple[int, str]]


class Api:
    """The API's answers, in order, and every call asked: its method, path and body."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[str, str, dict[str, object] | None]] = []

    def call(
        self, env: Environment, method: str, path: str, body: dict[str, object] | None = None, *, timeout_s: float = 60
    ) -> dict[str, object]:
        self.asked.append((method, path, body))
        return self.answers.pop(0)


@pytest.fixture
def staging(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_ENV_STAGING_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", TOKEN)


def answering(monkeypatch: pytest.MonkeyPatch, *answers: dict[str, Any]) -> Api:
    api = Api(*answers)
    for module in (switching, installing, server_commands):
        monkeypatch.setattr(module, "call", api.call)
    return api


def package(**changes: object) -> dict[str, Any]:
    """The API's answer for shop-flows, 1.2 switched on and switching to 1.3."""
    answer: dict[str, Any] = {
        "package": "shop-flows",
        "live": "1.2",
        "checksum": CHECKSUM,
        "target": "1.3",
        "state": "switching",
        "failed_starts": 0,
        "last_error": None,
        "live_withdrawn": False,
        "already": False,
        "waiting_for_worker": False,
    }
    return answer | changes


@pytest.mark.usefixtures("staging")
def test_switch_posts_the_version_and_reason_and_says_the_old_version_serves(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch
):
    api = answering(monkeypatch, package())

    code, output = fcon("switch", "shop-flows", "1.3", "--reason", "the new stock feed", "--env", "staging")

    assert api.asked == [
        ("POST", "/api/v1/packages/shop-flows/switch", {"version": "1.3", "reason": "the new stock feed"})
    ]
    assert (code, output.splitlines()) == (
        0,
        [
            (
                "switching shop-flows from 1.2 to 1.3: 1.2 serves until a worker has started 1.3;"
                " fcon packages --env staging shows it"
            )
        ],
    )


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (package(waiting_for_worker=True), "switching shop-flows from 1.2 to 1.3: waiting for a worker"),
        (
            package(live=None, checksum=None, waiting_for_worker=True),
            "switching shop-flows to 1.3: waiting for a worker",
        ),
        (package(target=None, state="none", already=True), "shop-flows 1.2 is already switched on"),
    ],
    ids=["waiting", "first", "already"],
)
def test_switch_says_where_the_package_stands(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any], said: str
):
    answering(monkeypatch, answer)

    assert fcon("switch", "shop-flows", "1.3", "--env", "staging")[1].splitlines() == [said]


@pytest.mark.usefixtures("staging")
def test_cancel_asks_to_cancel_and_says_what_stays_on(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    api = answering(monkeypatch, package(target=None, state="none"))

    output = fcon("switch", "shop-flows", "--cancel", "--env", "staging")[1]

    assert api.asked[0][2] == {"cancel": True, "reason": None}
    assert output.splitlines() == ["cancelled the switch of shop-flows: 1.2 stays switched on"]


@pytest.mark.usefixtures("staging")
def test_restart_asks_to_restart_and_says_the_switch_is_on_its_way(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    api = answering(monkeypatch, package())

    output = fcon("switch", "shop-flows", "--restart", "--env", "staging")[1]

    assert api.asked[0][2] == {"restart": True, "reason": None}
    assert output.splitlines()[0].startswith("switching shop-flows from 1.2 to 1.3: ")


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize(
    "arguments", [("shop-flows",), ("shop-flows", "1.3", "--cancel"), ("shop-flows", "--cancel", "--restart")], ids=repr
)
def test_switch_takes_a_version_or_cancel_or_restart(fcon: Fcon, arguments: tuple[str, ...]):
    code, output = fcon("switch", *arguments, "--env", "staging")

    assert code == 2
    assert (
        "error: fcon switch: give the version to switch to, or --cancel, or --restart [switch-asked-wrongly]." in output
    )


@pytest.mark.usefixtures("staging")
def test_packages_lists_each_package_and_its_switch(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    listed = [
        package(),
        package(package="stock-flows", live="2.0", target="2.1", state="failed", last_error="no free host slot"),
        package(package="tax-flows", live="1.0", target=None, state="none", live_withdrawn=True),
        package(package="new-flows", live=None, checksum=None, target=None, state="none"),
    ]
    api = answering(monkeypatch, {"packages": listed})

    code, output = fcon("packages", "--env", "staging")

    assert api.asked == [("GET", "/api/v1/packages", None)]
    assert (code, [line.split() for line in output.splitlines()]) == (
        0,
        [
            ["PACKAGE", "SWITCHED", "ON", "CHECKSUM", "STATE"],
            ["shop-flows", "1.2", CHECKSUM, "switching", "to", "1.3"],
            ["stock-flows", "2.0", CHECKSUM, "failed", "to", "switch", "to", "2.1:", "no", "free", "host", "slot"],
            ["tax-flows", "1.0", CHECKSUM, "running", "a", "withdrawn", "version"],
            ["new-flows", "none"],
        ],
    )


@pytest.mark.usefixtures("staging")
def test_packages_says_when_there_are_none(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    answering(monkeypatch, {"packages": []})

    assert fcon("packages", "--env", "staging")[1].splitlines() == ["no packages published."]


@pytest.mark.usefixtures("staging")
def test_withdrawing_the_switched_on_version_says_it_stays_on(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    withdrawn = {
        "package": "shop-flows",
        "version": "1.2",
        "checksum": CHECKSUM,
        "file_removed": False,
        "already": False,
        "libraries_removed": 0,
        "switched_on": True,
    }
    answering(monkeypatch, withdrawn)

    output = fcon("withdraw", "shop-flows", "1.2", "--env", "staging")[1]

    assert output.splitlines() == [
        (
            "withdrew shop-flows 1.2: it stays switched on, running a withdrawn version;"
            " switch shop-flows to another version: fcon switch shop-flows <version> --env staging"
        )
    ]


@pytest.mark.usefixtures("staging")
def test_a_retry_on_the_switched_on_version_asks_for_it(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    task = {
        "id": "00000000-0000-0000-0000-000000000001",
        "kind": "deliver",
        "state": "queued",
        "row_version": 3,
        "flow": "shop-flows.orders-sync",
    }
    api = answering(monkeypatch, {"row_version": 2}, task)

    code, output = fcon("retry", task["id"], "--on-switched-on-version", "--env", "staging")

    assert api.asked[1] == (
        "POST",
        f"/api/v1/tasks/{task['id']}/retry",
        {"row_version": 2, "reason": None, "on_switched_on_version": True},
    )
    assert (code, output.splitlines()) == (
        0,
        [f"the deliver task {task['id']} is queued to run again, on the switched-on version."],
    )
