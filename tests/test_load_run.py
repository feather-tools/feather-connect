"""`scripts/load_run.py` and `load_hub.py`: what a load run measures, and the hubs it measures it on (#283).

The parts are tested with values and fakes: the pace of the events, what counts as arrived, the exit codes, the
commands that start a machine of a fixed size. The last tests take each measurement for real with a small load,
with Docker and the image postgres:18: they are marked `docker`, and fail, never skip, without them. None says how fast
anything is: times vary on a shared machine, so only the weekly run compares them.
"""

import http.server
import itertools
import json
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import ClassVar

import durability_hub
import load_run
import pytest
from durability_hub import HubError
from durability_report import Change
from load_hub import LoadHub, Machine, Sizes
from load_report import Measured
from load_run import Load, Webhook, arrival_times, new_hub, share, until
from outside_systems import Effect, OutsideSystems

SMALL = Load(
    sizes=Sizes(first=10_000, approvals=2_000, turn=500),
    first_loads=1,
    events_per_s=10,
    orders=20,
    warm_up_s=2,
    answering_s=3,
    arrive_within_s=15,
    silent_s=2,
    day_s=3,
    smallest=Machine(processors=1, memory_gb=1),
)


def test_the_share_of_the_times_is_the_time_so_many_are_within():
    assert share([float(each) for each in range(1, 101)], 95) == 95
    assert share([3.0, 1.0, 2.0], 99) == 3
    assert share([7.0], 1) == 7


@pytest.fixture
def opened() -> Iterator[ExitStack]:
    """What a test opened, a shop's systems and a hub's relay, closed at its end."""
    with ExitStack() as closing:
        yield closing


def _shop(opened: ExitStack) -> OutsideSystems:
    return opened.enter_context(OutsideSystems().running())


def _hub(opened: ExitStack, folder: Path, machine: Machine | None = None) -> LoadHub:
    hub = new_hub(SMALL, folder / "hub", machine)
    opened.enter_context(hub.relay.running())
    return hub


# The webhook


class _Hook(http.server.BaseHTTPRequestHandler):
    """The hub's webhook: answers each event with `status`, after `wait_s`."""

    status = 202
    wait_s = 0.0
    bodies: ClassVar[list[dict[str, str]]] = []

    def do_POST(self) -> None:
        type(self).bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        time.sleep(type(self).wait_s)
        self.send_response(type(self).status)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass  # quiet


@pytest.fixture
def hook() -> Iterator[int]:
    """The port of a webhook that takes every event."""
    _Hook.status, _Hook.wait_s, _Hook.bodies = 202, 0.0, []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def test_events_come_at_their_pace_while_earlier_ones_wait_for_their_answer(opened: ExitStack, hook: int):
    _Hook.wait_s = 0.5
    sender = Webhook(Load(events_per_s=20, orders=5), _shop(opened), hook)

    began = time.monotonic()
    events = sender.send_for(0.5)

    assert len(events) == len(sender.changes) == 10
    assert time.monotonic() - began < 4  # one after another they would take 5 s
    assert all(each.answered_s is not None and each.answered_s >= 0.5 for each in events)
    assert sorted(body["key"] for body in _Hook.bodies) == sorted(each.key for each in sender.changes)
    assert [round(later.due - first.due, 2) for first, later in itertools.pairwise(events)] == [0.05] * 9


def test_an_event_that_is_refused_was_not_taken(opened: ExitStack, hook: int):
    _Hook.status = 503

    (event,) = Webhook(Load(events_per_s=10), _shop(opened), hook).send_for(0.1)

    assert event.answered_s is None


def test_an_event_with_no_server_was_not_taken(opened: ExitStack, free_port: int):
    (event,) = Webhook(Load(events_per_s=10), _shop(opened), free_port).send_for(0.1)

    assert event.answered_s is None


def test_a_server_that_never_answers_holds_the_events_for_their_longest_wait_only(
    opened: ExitStack, hook: int, monkeypatch: pytest.MonkeyPatch
):
    _Hook.wait_s = 3.0  # far longer than the longest wait
    monkeypatch.setattr(load_run, "NOT_TAKEN_S", 0.3)
    monkeypatch.setattr(load_run, "SENDERS", 2)
    sender = Webhook(Load(events_per_s=20, orders=5), _shop(opened), hook)

    began = time.monotonic()
    events = sender.send_for(1.0)

    assert time.monotonic() - began < 2.0  # one after another, two at a time, they would take 3 s
    assert len(events) == 20
    assert all(each.answered_s is None for each in events)


def test_an_event_whose_longest_wait_is_over_before_it_is_sent_is_never_sent(opened: ExitStack, hook: int):
    sender = Webhook(Load(events_per_s=10), _shop(opened), hook)

    event = sender._send(time.time() - load_run.NOT_TAKEN_S)  # pyright: ignore[reportPrivateUsage]

    assert (event.answered_s, event.is_sent) == (None, False)
    assert sender.changes == []
    assert _Hook.bodies == []


def test_events_of_which_the_server_took_none_stop_the_run():
    load_run.taken([load_run.Event(1.0, None), load_run.Event(2.0, 0.5)], "a destination that answers")

    with pytest.raises(HubError, match="the server took none of 2 events with a destination that answers"):
        load_run.taken([load_run.Event(1.0, None), load_run.Event(2.0, None)], "a destination that answers")


def test_the_approvals_take_the_time_of_their_changes_not_of_their_first_records():
    sent = [
        ("load-flows.to-plain", 9.0, 10),
        ("load-flows.to-gated", 8.0, 10),
        ("load-flows.to-plain", 2.0, 10),
        ("load-flows.to-gated", 3.0, 10),
    ]

    assert load_run.changes_took(sent, 10) == {"plain": 2.0, "gated": 3.0}


@pytest.mark.parametrize(
    "sent",
    [
        [
            ("load-flows.to-plain", 9.0, 10),
            ("load-flows.to-gated", 8.0, 10),
            ("load-flows.to-gated", 3.0, 10),
        ],  # plain's changes never came
        [
            ("load-flows.to-plain", 9.0, 10),
            ("load-flows.to-gated", 8.0, 10),
            ("load-flows.to-plain", 2.0, 4),
            ("load-flows.to-gated", 3.0, 10),
        ],  # only some
        [
            ("load-flows.to-plain", 9.0, 4),
            ("load-flows.to-gated", 8.0, 10),
            ("load-flows.to-plain", 2.0, 10),
            ("load-flows.to-gated", 3.0, 10),
        ],  # only some the first time, so not every one later is a change
    ],
)
def test_approvals_of_another_load_stop_the_run(sent: list[tuple[str, float, int]]):
    with pytest.raises(HubError, match="not 10 twice"):
        load_run.changes_took(sent, 10)


class _Warehouse(OutsideSystems):
    """A warehouse where order 1's second change arrived ten seconds after the epoch, and nothing else did."""

    def effects(self, route: str | None = None, key: object = None) -> list[Effect]:
        return [Effect("orders", "1", "upsert", 2, 1, 10.0)]


def test_a_change_arrives_with_a_newer_one_of_its_order_and_one_that_never_did_counts_until_the_look(opened: ExitStack):
    changes = [Change("orders", "1", 1, 4.0), Change("orders", "1", 2, 8.0), Change("orders", "2", 3, 9.0)]

    warehouse = opened.enter_context(_Warehouse().running())

    assert arrival_times(changes, warehouse, 100.0) == ([6.0, 2.0, 91.0], 2)


def test_an_event_never_sent_counts_as_not_arrived(opened: ExitStack):
    changes = [Change("orders", "1", 2, 8.0)]
    events = [load_run.Event(8.0, 0.1), load_run.Event(9.0, None, is_sent=False)]

    warehouse = opened.enter_context(_Warehouse().running())

    assert arrival_times(changes, warehouse, 100.0, events) == ([2.0, 91.0], 1)


def test_the_first_load_counts_only_when_every_record_was_sealed():
    assert load_run.sealed_rate([(4.0, 1_000)], 1_000) == 250

    with pytest.raises(HubError, match="sealed 900 records, not 1,000"):
        load_run.sealed_rate([(4.0, 900)], 1_000)


# Waiting for the hub


class _Hub:
    """A hub whose work failed, or never ends."""

    def __init__(self, failed: int, ended: Sequence[str] = ()) -> None:
        self.failed = failed
        self._ended = ended

    def ended(self) -> Sequence[str]:
        return self._ended

    def rows(self, query: object) -> list[tuple[int]]:
        return [(self.failed,)]

    def work_left(self) -> dict[str, int]:
        return {"seal tasks failed": self.failed}


def test_work_that_fails_ends_the_wait_at_once():
    with pytest.raises(HubError, match="work failed while the run waited for the seal"):
        until(_Hub(1), lambda: False, "the seal")  # pyright: ignore[reportArgumentType] - it has what `until` reads


def test_a_process_that_ended_ends_the_wait_at_once():
    with pytest.raises(HubError, match="worker ended while the run waited for the seal"):
        until(_Hub(0, ["worker"]), lambda: False, "the seal")  # pyright: ignore[reportArgumentType] - as above


def test_a_wait_that_never_ends_is_given_up(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(load_run, "FINISH_WITHIN_S", 0.01)
    monkeypatch.setattr(load_run, "LOOK_EVERY_S", 0.01)

    with pytest.raises(HubError, match="gave up after 0 s waiting for the seal"):
        until(_Hub(0), lambda: False, "the seal")  # pyright: ignore[reportArgumentType] - as above


# The hub


def test_a_hub_of_a_fixed_size_limits_the_database_and_the_hub_alike(opened: ExitStack, tmp_path: Path):
    hub = _hub(opened, tmp_path, Machine(processors=2, memory_gb=4))
    limits = ["--cpus=2", "--memory=4g", "--memory-swap=4g"]

    assert hub.database()[2:5] == limits
    command = hub.process_command(["worker"])
    assert command[:2] == ["docker", "exec"]
    assert command[-4:] == [sys.executable, "-m", "fcon_cli", "worker"]
    assert "FCON_DATABASE_URL" in command
    assert not any("feather@" in word for word in command)  # the database's password is named, never written out


def test_a_hub_on_the_whole_machine_has_no_limits(opened: ExitStack, tmp_path: Path):
    hub = _hub(opened, tmp_path)

    assert not any(word.startswith("--cpus") for word in hub.database())
    assert hub.process_command(["worker"])[0] == sys.executable


def test_the_systems_own_python_is_refused_before_anything_is_measured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, "base_prefix", "/usr")

    with pytest.raises(HubError, match="set UV_MANAGED_PYTHON=1"):
        load_run.measure(SMALL, ["first-load", "day"], tmp_path)


def test_the_systems_own_python_is_enough_without_the_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, "base_prefix", "/usr")
    monkeypatch.setattr(load_run, "processor", lambda: "4 x fast")

    assert load_run.measure(SMALL, [], tmp_path).values == {}


def test_a_process_that_stopped_by_itself_is_named(opened: ExitStack, tmp_path: Path):
    hub = _hub(opened, tmp_path)
    hub.processes["worker"] = subprocess.Popen([sys.executable, "-c", ""])
    hub.processes["worker"].wait()

    assert hub.ended() == ["worker"]


@pytest.mark.docker
def test_a_webhook_that_nothing_comes_of_stops_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def nothing(hub: LoadHub) -> None:
        """The hub's flow stays off, so its events wait for ever."""

    monkeypatch.setattr(LoadHub, "turn_on", nothing)

    with pytest.raises(HubError, match="no event arrived at the destination"):
        load_run.webhook(SMALL, tmp_path)


# The report and the exit codes


def _measured(rate: float) -> Measured:
    return Measured("4 x fast", {"size": 1}, {"first-load": rate}, {}, "2027-01-03", "abc")


def _gives(rate: float) -> load_run.Measures:
    def measures(load: Load, names: Sequence[str], folder: Path) -> Measured:
        return _measured(rate)

    return measures


def test_a_run_with_nothing_too_slow_ends_with_0_and_keeps_its_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    out = tmp_path / "report.json"

    assert load_run.main(["--out", str(out)], _gives(20_000)) == 0

    assert "PASS" in capsys.readouterr().out
    assert json.loads(out.read_text(encoding="utf-8"))["values"] == {"first-load": 20_000}


def test_a_run_slower_than_the_earlier_ones_ends_with_1(tmp_path: Path):
    for number in range(3):
        load_run.main(["--out", str(tmp_path / f"{number}.json")], _gives(30_000))

    assert load_run.main(["--earlier", str(tmp_path)], _gives(20_000)) == 1


def test_a_run_that_could_not_finish_ends_with_2(capsys: pytest.CaptureFixture[str]):
    def stops(load: Load, names: Sequence[str], folder: Path) -> Measured:
        raise HubError("no hub")

    assert load_run.main([], stops) == 2

    assert "load_run.py: no hub" in capsys.readouterr().err


def test_a_report_that_could_not_be_kept_ends_with_2(tmp_path: Path):
    assert load_run.main(["--out", str(tmp_path / "missing" / "report.json")], _gives(20_000)) == 2


def test_only_what_is_named_is_measured(tmp_path: Path):
    asked: list[tuple[Sequence[str], Path]] = []

    def note(load: Load, names: Sequence[str], folder: Path) -> Measured:
        asked.append((names, folder))
        return _measured(20_000)

    load_run.main(["--only", "day", "--only", "webhook", "--logs", str(tmp_path)], note)
    load_run.main([], note)

    assert asked[0] == (["day", "webhook"], tmp_path)
    assert asked[1][0] == ["first-load", "webhook", "day", "approvals"]


def test_a_machine_that_does_not_name_its_processors_is_named_by_their_kind(monkeypatch: pytest.MonkeyPatch):
    def unnamed(path: Path, encoding: str) -> str:
        return "processor\t: 0\n"

    monkeypatch.setattr(Path, "read_text", unnamed)
    monkeypatch.setattr(load_run.platform, "machine", lambda: "aarch64")

    assert load_run.processor() == "aarch64"


def test_the_script_says_how_it_is_used():
    done = subprocess.run([sys.executable, load_run.__file__, "--help"], capture_output=True, text=True, check=True)

    assert "--earlier" in done.stdout


# Each measurement, for real


@pytest.mark.docker
def test_a_small_run_measures_every_number(tmp_path: Path):
    before = _containers()

    run = load_run.measure(SMALL, list(load_run.MEASUREMENTS), tmp_path)

    assert set(run.values) == {"first-load", "arrival", "answer", "day", "plain", "gated"}
    assert all(value > 0 for value in run.values.values())
    assert "0 of 50 not taken" in run.notes["answer"]
    assert run.notes["arrival"].startswith("30 of 30 had arrived")
    assert run.commit
    assert _containers() <= before  # its own are gone


def _containers() -> set[str]:
    """The names of the runs' containers there are."""
    command = ["docker", "ps", "--all", "--filter", f"label={durability_hub.LABEL}", "--format", "{{.Names}}"]
    return set(subprocess.run(command, capture_output=True, text=True, check=True).stdout.split())
