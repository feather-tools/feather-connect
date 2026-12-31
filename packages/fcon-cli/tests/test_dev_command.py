"""Tests of `fcon dev <flow>` (dev-loop, design decisions 1, 3 and 4).

The hub's API is a stand-in, recording what was asked; `uv` is not run, and the package file is one the
build is said to have written. What the server does with each call is the server's own tests', and the
whole chain runs for real in the acceptance suite.
"""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from fcon_cli import dev_loop, installing, switching
from fcon_cli.dev_loop import Clock, Hears, Try, try_flow
from fcon_cli.environments import Environment
from fcon_cli.problems import Level
from fcon_cli.project.findings import Finding, Report, UsedWronglyError

TOKEN = "fcon_" + "t" * 43
HUB = Environment("dev", "http://127.0.0.1:8088", TOKEN)
VERSION = "0.1.0.post20261230141500"
RUN = "01a2c739-0000-7000-8000-000000000001"
type Json = dict[str, Any]
type Fcon = Callable[..., tuple[int, str]]


class Ticking:
    """A clock a second further on at each sleep."""

    def __init__(self) -> None:
        self.at = 0.0

    def clock(self) -> Clock:
        start = datetime(2026, 12, 30, 14, 15, tzinfo=UTC)
        return Clock(lambda: start + timedelta(seconds=self.at), lambda: self.at, self.sleep)

    def sleep(self, seconds: float) -> None:
        self.at += seconds


def a_route(**changes: object) -> Json:
    route: Json = {
        "name": "shop-flows.crm", "received": 3, "deliveries": [], "delivery_count": 1, "set_aside": [],
        "set_aside_count": 0, "holds": [], "hold_count": 0, "others": [], "other_count": 0,
        "is_others_moving": False, "first_received": 0,
    }  # fmt: skip
    return route | {"deliveries": [a_delivery()]} | changes


def a_delivery(state: str = "applied", **changes: object) -> Json:
    return {
        "id": "d",
        "state": state,
        "reason": None,
        "error": None,
        "is_stuck": False,
        "is_moving": False,
        "received": 3,
    } | changes


def a_record(key: str, **shown: object) -> Json:
    return {"id": f"r{key}", "key": key, "is_of_run": True} | shown


def a_run(*routes: Json, **changes: object) -> Json:
    counts = {"read": 3, "added": 3, "changed": 0, "unchanged": 0, "deleted": 0, "set_aside": 0, "held": 0}
    run: Json = {
        "id": RUN, "state": "succeeded", "is_over": True, "counts": counts, "failed": [], "tried_again": [],
        "set_aside_at_read": [],
        "routes": list(routes or [a_route()]),
    }  # fmt: skip
    return run | changes


class Hub:
    """The hub's answers: what each call gives now, a list giving one after the other and then its last."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        self.answers: dict[str, Any] = {
            "GET /api/v1/status": {"protected": False, "live_workers": 1},
            "POST /api/v1/packages/shop-flows/install": self.install("installed"),
            "POST /api/v1/packages/shop-flows/switch": self.package(None, "switching"),
            "GET /api/v1/packages": {"packages": [self.package(VERSION, "none")]},
            "POST /api/v1/flows/shop-flows.orders-sync/runs": {"runs": [RUN]},
            f"GET /api/v1/runs/{RUN}": a_run(),
        }

    def install(self, state: str) -> Json:
        return {
            "package": "shop-flows", "version": VERSION, "checksum": "c", "published_by": "token:1", "state": state,
            "chosen": False, "already": False, "waiting_for_worker": False, "refusal": None,
        }  # fmt: skip

    def package(self, live: str | None, state: str, **changes: object) -> Json:
        return {
            "package": "shop-flows", "live": live, "target": VERSION, "state": state, "failed_starts": 0,
            "last_error": None, "already": False, "waiting_for_worker": False,
        } | changes  # fmt: skip

    def call(self, env: Environment, method: str, path: str, body: object = None, *, timeout_s: float = 0) -> Any:
        assert env.name == "dev"
        self.asked.append((method, path))
        answer = self.answers[f"{method} {path}"]
        if not isinstance(answer, list):
            return answer
        in_turn = cast(list[Json], answer)
        return in_turn.pop(0) if len(in_turn) > 1 else in_turn[0]


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch, project: Path) -> Iterator[Hub]:
    """The hub's stand-in, the test's project `shop-flows` with the flow `orders-sync`, and a build that succeeds."""
    found = Hub()
    for module in (dev_loop, installing, switching):
        monkeypatch.setattr(module, "call", found.call)

    def built(start: Path, *, bundle: bool = False) -> Report:
        report = Report("build")
        report.data = {"package_file": f"dist/shop-flows-{VERSION}.fcon"}
        return report

    def published(env: Environment, report: Report, file: Path, where: str) -> tuple[str, str]:
        found.asked.append(("PUT", where))
        return "shop-flows", VERSION

    monkeypatch.setattr(dev_loop, "build", built)
    monkeypatch.setattr(dev_loop, "publish", published)
    yield found


def tried(flow: str = "orders-sync", env: Environment = HUB, said: list[str] | None = None) -> Report:
    heard: list[str] = [] if said is None else said
    report = Report("dev")
    try_flow(report, Path.cwd(), env, Try(flow, timeout_s=5), Hears(heard.append, Ticking().clock()))
    return report


def refusal(flow: str = "orders-sync", env: Environment = HUB) -> Finding:
    with pytest.raises(UsedWronglyError) as refused:
        tried(flow, env)
    return refused.value.finding


# -- the chain ------------------------------------------------------------------------------------


def test_a_try_publishes_installs_switches_and_runs_the_flow(hub: Hub):
    said: list[str] = []

    report = tried(said=said)

    assert [each for each in hub.asked if each[0] != "GET"] == [
        ("PUT", f"shop-flows-{VERSION}.fcon"),
        ("POST", "/api/v1/packages/shop-flows/install"),
        ("POST", "/api/v1/packages/shop-flows/switch"),
        ("POST", "/api/v1/flows/shop-flows.orders-sync/runs"),
    ]
    assert report.ok
    assert report.lines == [
        "ran the flow orders-sync: read 3, added 3, changed 0, unchanged 0, deleted 0, set aside 0, held 0.",
        "crm: received 3, set aside 0, held 0; deliveries: applied.",
    ]
    assert (report.data["package"], report.data["version"], report.data["runs"]) == ("shop-flows", VERSION, [RUN])
    assert said[0] == "building shop-flows" and said[-1] == "running orders-sync"


def test_each_step_is_waited_for(hub: Hub):
    hub.answers["POST /api/v1/packages/shop-flows/install"] = [hub.install("installing"), hub.install("installed")]
    hub.answers["GET /api/v1/packages"] = [
        {"packages": [hub.package(None, "switching")]},
        {"packages": [hub.package(VERSION, "none")]},
    ]
    hub.answers[f"GET /api/v1/runs/{RUN}"] = [a_run(is_over=False), a_run()]

    assert tried().ok


def test_a_flow_over_a_table_of_slices_adds_its_runs_up(hub: Hub):
    second = RUN[:-1] + "2"
    hub.answers["POST /api/v1/flows/shop-flows.orders-sync/runs"] = {"runs": [RUN, second]}
    hub.answers[f"GET /api/v1/runs/{second}"] = a_run(a_route(received=2), id=second)

    report = tried()

    assert report.lines[0].startswith("ran the flow orders-sync in 2 runs: read 6")
    assert report.lines[1] == "crm: received 5, set aside 0, held 0; deliveries: applied, applied."


# -- refused before anything is sent -------------------------------------------------------------


def test_a_server_on_another_machine_is_refused_before_anything_is_sent(hub: Hub):
    found = refusal(env=Environment("staging", "https://staging.example.com", TOKEN))

    assert (found.code, hub.asked) == ("not-this-machine", [])
    assert "https://staging.example.com" in found.message


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ({"protected": True, "live_workers": 1}, "protected-server"),
        ({"protected": False, "live_workers": 0}, "no-worker"),
    ],
)
def test_a_hub_that_cannot_be_used_is_refused_before_anything_is_built(hub: Hub, status: Json, code: str):
    hub.answers["GET /api/v1/status"] = status

    assert refusal().code == code
    assert hub.asked == [("GET", "/api/v1/status")]


def test_a_flow_the_project_has_not_is_refused_naming_those_it_has(hub: Hub):
    found = refusal("returns-sync")

    assert (found.code, found.fix, hub.asked) == ("no-such-flow", "Name one of its flows: orders-sync.", [])


def test_a_project_with_no_flow_says_how_to_start_one(hub: Hub, project: Path):
    (project / "src" / "shop_flows" / "orders_sync.py").unlink()

    assert "fcon new flow" in refusal().fix


def test_a_failing_check_sends_nothing(hub: Hub, project: Path):
    (project / "fcon.toml").write_text("", encoding="utf-8")

    report = tried()

    assert (report.exit_code, report.closing, hub.asked) == (1, "nothing was sent: the check fails.", [])


def test_a_failing_build_sends_nothing(hub: Hub, monkeypatch: pytest.MonkeyPatch):
    def failing(start: Path, *, bundle: bool = False) -> Report:
        report = Report("build")
        report.add(Finding(Level.ERROR, "uv-missing", "fcon build", "uv is not installed", "Install uv."))
        return report

    monkeypatch.setattr(dev_loop, "build", failing)

    report = tried()

    assert ([each.code for each in report.findings], report.closing) == (
        ["uv-missing"],
        "nothing was sent: the build fails.",
    )
    assert hub.asked == [("GET", "/api/v1/status")]


# -- what stops a try ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("call", "answer", "waited"),
    [
        ("POST /api/v1/packages/shop-flows/install", "installing", "installing shop-flows"),
        ("GET /api/v1/packages", "switching", "switching to shop-flows"),
        (f"GET /api/v1/runs/{RUN}", "running", "the run of shop-flows.orders-sync"),
    ],
)
def test_a_wait_ends_saying_what_it_waited_for(hub: Hub, call: str, answer: str, waited: str):
    hub.answers[call] = {
        "installing": hub.install("installing"),
        "switching": {"packages": [hub.package(None, "switching")]},
        "running": a_run(is_over=False),
    }[answer]

    found = refusal()

    assert found.code == "took-too-long"
    assert waited in found.message and "within 5 seconds" in found.message


def test_a_version_a_worker_cannot_start_says_why(hub: Hub):
    failed = hub.package(None, "switching", failed_starts=1, last_error="no module named shop")
    hub.answers["GET /api/v1/packages"] = {"packages": [failed]}

    found = refusal()

    assert (found.code, found.message) == ("switch-failed", "a worker could not start it: no module named shop")


@pytest.mark.parametrize(
    ("call", "answer"),
    [
        ("GET /api/v1/status", {}),
        ("GET /api/v1/packages", {"packages": []}),
        (f"GET /api/v1/runs/{RUN}", {"is_over": True}),
    ],
)
def test_an_answer_of_another_shape_is_said(hub: Hub, call: str, answer: Json):
    hub.answers[call] = answer

    assert refusal().code == "unexpected-answer"


# -- what the run did ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("delivery", "code", "says", "exit_code"),
    [
        (a_delivery("failed", error="no answer"), "delivery-failed", "the delivery failed: no answer", 1),
        (a_delivery("held", reason="too many deletes"), "held", "the delivery waits for approval: too many deletes", 0),
        (a_delivery("waiting", is_stuck=True), "delivery-behind", "waits behind an earlier one", 1),
    ],
)
def test_a_delivery_that_needs_a_person_is_a_finding(hub: Hub, delivery: Json, code: str, says: str, exit_code: int):
    hub.answers[f"GET /api/v1/runs/{RUN}"] = a_run(a_route(deliveries=[delivery]))

    report = tried()

    [found] = report.findings
    assert (found.code, found.where, report.exit_code) == (code, "route crm", exit_code)
    assert says in found.message


def test_an_earlier_tries_failed_delivery_is_an_error_though_nothing_changed(hub: Hub):
    others = [a_delivery("failed", id="old", error="no answer"), a_delivery("waiting", id="next", is_stuck=True)]
    hub.answers[f"GET /api/v1/runs/{RUN}"] = a_run(a_route(deliveries=[], delivery_count=0, others=others))

    report = tried()

    [found] = report.findings
    assert (found.code, report.exit_code) == ("delivery-failed", 1)
    assert found.message == "from before this run: the delivery failed: no answer"
    assert found.fix.endswith("fcon deliveries retry old --env dev")


def test_a_route_new_in_this_version_says_what_it_was_first_sent(hub: Hub):
    sending = a_run(a_route(others=[a_delivery("applying", is_moving=True)], is_others_moving=True))
    hub.answers[f"GET /api/v1/runs/{RUN}"] = [sending, a_run(a_route(others=[a_delivery()], first_received=3))]

    report = tried()

    assert report.lines[-1] == "crm: new in this version, so it was first sent every record: received 3."
    [shown] = report.data["routes"]  # pyright: ignore[reportGeneralTypeIssues, reportUnknownVariableType]
    assert shown["received"] == 6


def test_a_run_out_of_time_says_what_it_is_stopped_by(hub: Hub):
    moving = a_delivery("waiting", is_moving=True, error="connection refused")
    again = [{"id": "t", "kind": "read", "error": "no such host"}]
    others = [a_delivery("applying", is_moving=True)]
    run = a_run(a_route(deliveries=[moving]), a_route(others=others, is_others_moving=True))
    hub.answers[f"GET /api/v1/runs/{RUN}"] = run | {"is_over": False, "tried_again": again}

    said = refusal().message

    assert "the read is tried again: no such host; shop-flows.crm is waiting: connection refused;" in said
    assert said.endswith("shop-flows.crm is applying")


def test_a_record_an_earlier_try_left_set_aside_is_said_again(hub: Hub):
    left = a_record("2", reason="the name is too long", is_of_run=False)
    hub.answers[f"GET /api/v1/runs/{RUN}"] = a_run(a_route(set_aside=[left], set_aside_count=1))

    [found] = tried().findings

    assert found.message == "from before this run: record 2 is set aside: the name is too long"


def test_what_another_of_the_flows_runs_did_is_said_once(hub: Hub):
    failed, aside = a_delivery("failed", id="b", error="no answer"), a_record("2", reason="too long")
    hub.answers["POST /api/v1/flows/shop-flows.orders-sync/runs"] = {"runs": [RUN, "other"]}
    hub.answers[f"GET /api/v1/runs/{RUN}"] = a_run(
        a_route(others=[failed], set_aside=[aside | {"is_of_run": False}], set_aside_count=1)
    )
    hub.answers["GET /api/v1/runs/other"] = a_run(a_route(deliveries=[failed], set_aside=[aside], set_aside_count=1))

    report = tried()

    said = [each.message for each in report.findings]
    assert said == ["the delivery failed: no answer", "record 2 is set aside: too long"]
    assert "set aside 1" in report.lines[-1]


def test_a_record_set_aside_at_read_is_counted_once_among_the_flows_runs(hub: Hub):
    counts = a_run()["counts"] | {"set_aside": 1}
    hub.answers["POST /api/v1/flows/shop-flows.orders-sync/runs"] = {"runs": [RUN, "other"]}
    for run_id in (RUN, "other"):
        hub.answers[f"GET /api/v1/runs/{run_id}"] = a_run(
            counts=counts, set_aside_at_read=[a_record("9", reason="no key")]
        )

    report = tried()

    assert [each.message for each in report.findings] == ["record 9 is set aside: no key"]
    assert "set aside 1," in report.lines[0]


def test_more_deliveries_than_are_listed_are_counted(hub: Hub):
    hub.answers[f"GET /api/v1/runs/{RUN}"] = a_run(a_route(delivery_count=51))

    assert tried().lines[-1].endswith("deliveries: applied and 50 more.")


def test_records_set_aside_and_held_are_warnings(hub: Hub):
    route = a_route(
        set_aside=[a_record("2", reason="the name is too long")], set_aside_count=1,
        holds=[
            a_record("3", op="delete", rule="mass-delete", waits_for="approval"),
            a_record("4", op="new", rule=None, waits_for="approval"),
            a_record("5", op="update", rule=None, waits_for="earlier"),
            a_record("6", op="new", rule=None, waits_for="parent"),
        ],
        hold_count=4,
    )  # fmt: skip
    hub.answers[f"GET /api/v1/runs/{RUN}"] = a_run(route, set_aside_at_read=[a_record("9", reason="no key")])

    report = tried()

    assert [each.message for each in report.findings] == [
        "record 9 is set aside: no key",
        "record 2 is set aside: the name is too long",
        "the delete of record 3 waits for approval: mass-delete",
        "the new of record 4 waits for approval",
        "the update of record 5 waits behind an earlier change of it",
        "the new of record 6 waits for its parent's record",
    ]
    assert report.exit_code == 0
    [shown] = report.data["routes"]  # pyright: ignore[reportGeneralTypeIssues, reportUnknownVariableType]
    assert shown["holds"][0] == {"key": "3", "op": "delete", "reason": "mass-delete"}


@pytest.mark.parametrize(
    ("changes", "code", "says"),
    [
        ({"state": "failed", "failed": [{"kind": "read", "error": "refused"}]}, "read-failed", "refused"),
        ({"state": "failed", "failed": [{"kind": "seal", "error": "empty"}]}, "run-failed", "empty"),
        ({"state": "cancelled"}, "run-failed", "the run ended cancelled"),
    ],
)
def test_a_run_that_did_not_succeed_is_an_error(hub: Hub, changes: Json, code: str, says: str):
    hub.answers[f"GET /api/v1/runs/{RUN}"] = a_run(**changes)

    report = tried()

    assert [(each.code, each.message) for each in report.findings] == [(code, says)]
    assert report.exit_code == 1


# -- the command line -----------------------------------------------------------------------------


@pytest.fixture
def dev(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FCON_ENV_DEV_URL", HUB.url)
    monkeypatch.setenv("FCON_ENV_DEV_TOKEN", TOKEN)


@pytest.mark.usefixtures("dev")
def test_the_command_tries_the_flow_on_the_environment_dev(hub: Hub, fcon: Fcon):
    code, output = fcon("dev", "orders-sync")

    assert code == 0
    assert "building shop-flows ..." in output and "crm: received 3" in output


@pytest.mark.usefixtures("dev")
def test_the_json_answer_is_one_object_with_the_token_masked(hub: Hub, fcon: Fcon):
    hub.answers[f"GET /api/v1/runs/{RUN}"] = a_run(a_route(deliveries=[a_delivery("failed", error=f"refused {TOKEN}")]))

    code, output = fcon("dev", "orders-sync", "--json")

    answer = json.loads(output)
    assert (code, answer["command"], answer["flow"], answer["counts"]["read"]) == (1, "dev", "orders-sync", 3)
    assert answer["routes"][0]["deliveries"] == [{"state": "failed", "reason": "refused ****"}]


def test_a_hub_with_no_address_is_a_command_used_wrongly(hub: Hub, fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("FCON_ENV_DEV_URL", raising=False)

    code, output = fcon("dev", "orders-sync")

    assert (code, "FCON_ENV_DEV_URL" in output) == (2, True)


@pytest.mark.usefixtures("dev")
def test_a_wait_ends_after_the_seconds_asked(hub: Hub, fcon: Fcon):
    hub.answers["GET /api/v1/packages"] = {"packages": [hub.package(None, "switching")]}

    code, output = fcon("dev", "orders-sync", "--timeout", "1")

    assert (code, "[took-too-long]" in output) == (2, True)


@pytest.mark.parametrize("seconds", ["0", "3601", "soon"])
def test_a_wait_of_no_sense_is_refused(fcon: Fcon, seconds: str):
    code, output = fcon("dev", "orders-sync", "--timeout", seconds)

    assert (code, "not a number of seconds" in output) == (2, True)


def test_the_clock_a_try_waits_by_is_the_machines():
    clock = Clock()

    assert clock.now().tzinfo is UTC
    assert clock.monotonic() <= clock.monotonic()
