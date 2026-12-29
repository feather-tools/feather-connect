"""`scripts/durability_run.py` and `durability_hub.py`: the load, the failures and the hub of a durability run (#47).

The parts are tested with values and fakes: the shop's changes, the approver's decisions, what each failure
does and how it is repaired, the exit codes. The last test runs the whole of it for real for a minute, with
Docker and the image postgres:18: it is marked `docker`, and fails, never skips, without them.
"""

import http.server
import json
import random
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import Any, ClassVar, cast

import durability_hub
import durability_run
import pytest
from durability_hub import COMPARED, ORDERS, POLLED, Hub, HubError, HubFaults, RefusedError
from durability_report import Record, Shop, judged
from durability_run import Approver, Clock, DurabilityRun, Load, ShopSide

SMALL = Load(orders=5, polled=3, compared=20, compared_changes=4, compared_removals=2, big_every=1)


@pytest.fixture
def opened() -> Iterator[ExitStack]:
    """What a test opened, a shop's systems and a hub's relay, closed at its end."""
    with ExitStack() as closing:
        yield closing


def _dice() -> random.Random:
    return random.Random(1)  # noqa: S311 - a schedule, not a secret


def _shop_side(opened: ExitStack, load: Load = SMALL, ports: tuple[int, ...] = ()) -> ShopSide:
    shop = ShopSide(load, _dice(), ports)
    for system in shop.systems.values():
        opened.enter_context(system.running())
    return shop


def _hub(opened: ExitStack, folder: Path) -> Hub:
    hub = Hub(folder, {}, 1)
    opened.enter_context(hub.relay.running())
    return hub


# The load


def test_the_shop_starts_with_every_order_and_sends_those_of_its_webhook(opened: ExitStack):
    shop = _shop_side(opened)

    shop.fill()

    assert {name: len(system.orders()) for name, system in shop.systems.items()} == {
        ORDERS: 5,
        POLLED: 3,
        COMPARED: 20,
    }
    assert {name: len(changes) for name, changes in shop.changes.items()} == {ORDERS: 5, POLLED: 3, COMPARED: 20}


def test_one_change_in_so_many_doubles_the_price(opened: ExitStack):
    always, never = _shop_side(opened), _shop_side(opened, Load(orders=5, big_every=10**9))

    always.change_an_order()
    never.change_an_order()

    assert always.changes[ORDERS][0].price == 200
    assert never.changes[ORDERS][0].price == 100


def test_an_order_only_a_poll_finds_changes_there(opened: ExitStack):
    shop = _shop_side(opened)

    shop.change_a_polled_order()

    assert [each.shop for each in shop.changes[POLLED]] == ["poll"]


def test_the_long_list_keeps_its_length_as_orders_change_go_and_come(opened: ExitStack):
    shop = _shop_side(opened)
    shop.fill()

    shop.change_the_long_list()

    assert len(shop.systems[COMPARED].orders()) == 20
    assert {"21", "22"} <= shop.systems[COMPARED].orders().keys()
    assert len(shop.changes[COMPARED]) == 20 + 4 + 2


def test_the_warehouse_is_in_step_once_it_holds_what_the_shop_does(opened: ExitStack):
    shop = _shop_side(opened)
    assert shop.is_in_step(ORDERS)

    shop.change_an_order()

    assert not shop.is_in_step(ORDERS)
    assert shop.result()["webhook"].arrived == {}


class _Hook(http.server.BaseHTTPRequestHandler):
    """The hub's webhook: takes an event once `refuses` is used up, noting each event's id."""

    refuses = 0
    refused_with = 503
    ids: ClassVar[list[str]] = []

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).ids.append(body["id"])
        self.send_response(type(self).refused_with if type(self).refuses else 202)
        type(self).refuses = max(0, type(self).refuses - 1)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass  # quiet


@pytest.fixture
def hook() -> Iterator[http.server.HTTPServer]:
    server = http.server.HTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _Hook.ids, _Hook.refuses, _Hook.refused_with = [], 0, 503
    yield server
    server.shutdown()
    server.server_close()


def test_an_event_is_sent_again_under_its_id_until_a_server_takes_it(
    opened: ExitStack, hook: http.server.HTTPServer, free_port: int, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(durability_run, "RESEND_S", 0.01)
    _Hook.refuses = 1
    shop = _shop_side(opened, ports=(free_port, hook.server_address[1]))  # the first server is down
    shop.take_back(["3"])
    waited = iter([False, True])

    shop.send_until(lambda: next(waited, True))

    assert len(_Hook.ids) == 2
    assert len(set(_Hook.ids)) == 1


def test_an_event_no_server_takes_ends_the_run_that_is_over(
    opened: ExitStack, free_port: int, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(durability_run, "RESEND_S", 0.01)
    monkeypatch.setattr(durability_run, "ANSWERED_WITHIN_S", 0.05)
    shop = _shop_side(opened, ports=(free_port,))
    shop.take_back(["3"])

    with pytest.raises(HubError, match="no server takes the shop's events"):
        shop.send_until(lambda: True)


# The approver


class FakeHub:
    """A hub that answers the approver's calls and notes what is done to it."""

    def __init__(self, holds: list[dict[str, Any]] | None = None) -> None:
        self.holds = holds
        self.shown: dict[str, Any] | None = {"hold": {"row_version": 3, "changes": [{"key": "1"}, {"key": "2"}]}}
        self.takes_decisions = True
        self.refuses_decisions = False
        self.done: list[str] = []
        self.relay = self

    def call(self, method: str, path: str, body: Mapping[str, object] | None = None) -> dict[str, Any] | None:
        if path == "/holds":
            return None if self.holds is None else {"holds": self.holds}
        if method == "GET":
            return self.shown
        assert body is not None
        self.done.append(f"{path} at {body['row_version']}")
        if self.refuses_decisions:
            raise RefusedError(f"{method} {path}: 409")
        return {} if self.takes_decisions else None

    def kill(self, name: str) -> None:
        self.done.append(f"kill {name}")

    def start(self, name: str) -> None:
        self.done.append(f"start {name}")

    def kill_database(self) -> None:
        self.done.append("kill the database")

    def start_database(self) -> None:
        self.done.append("start the database")

    def slow(self, delay_s: float) -> None:
        self.done.append("slow" if delay_s else "fast")

    def cut(self) -> None:
        self.done.append("cut")


WAITING = {"id": "h1", "state": "waiting"}


def _approver(
    opened: ExitStack, hub: FakeHub, *, rejects: bool = False, after_s: float = 0
) -> tuple[Approver, ShopSide]:
    load = Load(decide_after_s=(after_s, after_s), reject_every=1 if rejects else 10**9)
    shop = _shop_side(opened)
    return Approver(cast(Hub, hub), shop, load, _dice()), shop


def test_a_hold_is_approved_as_it_was_shown(opened: ExitStack):
    hub = FakeHub([WAITING, {"id": "h0", "state": "approved"}])
    approver, _ = _approver(opened, hub)

    approver.look()

    assert hub.done == ["/holds/h1/approve at 3"]
    assert [(each.keys, each.is_approved) for each in approver.decisions] == [(frozenset({"1", "2"}), True)]


def test_a_refused_price_is_put_right_by_the_shop(opened: ExitStack):
    hub = FakeHub([WAITING])
    approver, shop = _approver(opened, hub, rejects=True)

    approver.look()

    assert hub.done == ["/holds/h1/reject at 3"]
    assert [(each.key, each.price) for each in shop.changes[ORDERS]] == [("1", 100), ("2", 100)]


def test_a_refusal_with_no_answer_may_count_so_the_shop_puts_the_price_right(opened: ExitStack):
    hub = FakeHub([WAITING])
    hub.takes_decisions = False
    approver, shop = _approver(opened, hub, rejects=True)

    approver.look()

    assert len(shop.changes[ORDERS]) == 2


@pytest.mark.parametrize("rejects", [False, True])
def test_a_decision_a_server_refused_counts_for_nothing(opened: ExitStack, rejects: bool):
    hub = FakeHub([WAITING])
    hub.refuses_decisions = True
    approver, shop = _approver(opened, hub, rejects=rejects)

    approver.look()

    assert (approver.decisions, len(shop.changes[ORDERS])) == ([], 0)


def test_a_hold_waits_its_time_but_not_at_the_end(opened: ExitStack):
    hub = FakeHub([WAITING])
    approver, _ = _approver(opened, hub, after_s=1000)

    approver.look()
    assert hub.done == []
    approver.is_last = True
    approver.look()

    assert hub.done == ["/holds/h1/approve at 3"]


def test_nothing_is_decided_while_no_server_answers(opened: ExitStack):
    unlisted, unshown = FakeHub(None), FakeHub([WAITING])
    unshown.shown = None

    for hub in (unlisted, unshown):
        approver, shop = _approver(opened, hub, rejects=True)
        approver.look()
        assert shop.changes[ORDERS] == []


# The failures


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("both workers killed", ["kill worker-1", "kill worker-2", "start worker-1", "start worker-2"]),
        ("both servers killed", ["kill server-1", "kill server-2", "start server-1", "start server-2"]),
        ("the database killed", ["kill the database", "start the database"]),
        ("the database slow", ["slow", "fast"]),
    ],
)
def test_each_failure_is_repaired(name: str, expected: list[str]):
    assert _done(name) == expected


@pytest.mark.parametrize("name", ["a worker killed", "a server killed"])
def test_one_of_two_killed_is_the_one_started_again(name: str):
    killed, started = _done(name)

    assert killed.removeprefix("kill ") == started.removeprefix("start ")


def test_the_connections_are_cut_a_few_times():
    assert set(_done("the database's connections cut")) == {"cut"}


def _done(name: str) -> list[str]:
    """What the failure of that name does to the hub, in a run that has stopped, so it waits for nothing."""
    hub, stopped = FakeHub(), threading.Event()
    stopped.set()
    HubFaults(cast(Hub, hub), stopped).all[name](_dice())
    return hub.done


# How a run goes on and ends


def test_a_turn_that_comes_late_is_made_up_for():
    clock, turns = Clock(), 0

    def turn() -> None:
        nonlocal turns
        turns += 1
        if turns == 1:
            time.sleep(0.1)
        if turns == 5:
            clock.stopped.set()

    clock.every(0.01, turn)

    assert turns == 5


def _run_of(opened: ExitStack, tmp_path: Path, load: Load) -> DurabilityRun:
    shop = _shop_side(opened, load)
    hub = _hub(opened, tmp_path)
    return DurabilityRun(hub, shop, Approver(hub, shop, load, _dice()), load, 1)


def test_a_part_that_breaks_ends_the_run_with_its_error(
    opened: ExitStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    run = _run_of(opened, tmp_path, SMALL)

    def broken() -> None:
        raise HubError("broken")

    monkeypatch.setattr(run, "_parts", lambda: [broken])

    with pytest.raises(HubError, match="broken"):
        run._under_way([])  # pyright: ignore[reportPrivateUsage]


def test_a_sender_that_breaks_ends_the_run_with_its_error(
    opened: ExitStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    run = _run_of(opened, tmp_path, SMALL)
    monkeypatch.setattr(run, "_parts", list)
    run.clock.stopped.set()

    def broken() -> None:
        time.sleep(0.05)  # as the parts have ended already
        run.problem = HubError("no server")

    sender = threading.Thread(target=broken)
    sender.start()

    with pytest.raises(HubError, match="no server"):
        run._under_way([sender])  # pyright: ignore[reportPrivateUsage]


def test_a_first_copy_that_never_ends_stops_the_run(opened: ExitStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    run = _run_of(opened, tmp_path, SMALL)
    monkeypatch.setattr(run.hub, "start_run", lambda dataset: None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    monkeypatch.setattr(run.hub, "work_left", lambda: {"reads queued": 1})
    monkeypatch.setattr(durability_run, "WARM_UP_S", 0)

    with pytest.raises(HubError, match="did not end: {'reads queued': 1}"):
        run.warm_up()


def test_the_approver_gets_no_answer_while_every_server_is_down(opened: ExitStack, tmp_path: Path):
    hub = _hub(opened, tmp_path)

    assert hub.call("GET", "/holds") is None
    assert not hub.is_ready("server-1")


def test_a_failure_of_the_server_is_no_answer(opened: ExitStack, tmp_path: Path, hook: http.server.HTTPServer):
    _Hook.refuses = 1
    hub = _hub(opened, tmp_path)
    hub.server_ports = {"server-1": hook.server_address[1]}

    assert hub.call("POST", "/holds/h1/approve", {"id": "h1"}) is None


def test_a_refusal_of_what_was_asked_is_said(opened: ExitStack, tmp_path: Path, hook: http.server.HTTPServer):
    _Hook.refuses, _Hook.refused_with = 1, 409
    hub = _hub(opened, tmp_path)
    hub.server_ports = {"server-1": hook.server_address[1]}

    with pytest.raises(RefusedError, match="409"):
        hub.call("POST", "/holds/h1/approve", {"id": "h1"})


def test_a_refusal_after_a_server_that_failed_is_no_answer(
    opened: ExitStack, tmp_path: Path, hook: http.server.HTTPServer, free_port: int
):
    _Hook.refuses, _Hook.refused_with = 1, 409  # the first may have decided it before it died: the hold is decided
    hub = _hub(opened, tmp_path)
    hub.server_ports = {"server-1": free_port, "server-2": hook.server_address[1]}

    assert hub.call("POST", "/holds/h1/approve", {"id": "h1"}) is None


def _nothing_happened(load: Load, seed: int, folder: Path) -> Record:
    empty = Shop((), (), {}, {}, ())
    return Record(seed, load.minutes, {"webhook": empty, "poll": empty, "comparison": empty}, (), (), {})


def test_a_run_that_passes_ends_with_0(capsys: pytest.CaptureFixture[str], tmp_path: Path):
    arguments = ["--minutes", "3", "--seed", "9", "--logs", str(tmp_path / "logs")]

    assert durability_run.main(arguments, _nothing_happened) == 0

    assert capsys.readouterr().out.startswith("Durability run of 3 minutes, seed 9: PASS")
    assert (tmp_path / "logs").is_dir()


def test_a_folder_of_logs_named_from_here_is_given_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    folders: list[Path] = []

    def note(load: Load, seed: int, folder: Path) -> Record:
        folders.append(folder)
        return _nothing_happened(load, seed, folder)

    durability_run.main(["--logs", "logs"], note)

    assert folders == [tmp_path / "logs"]


def test_a_run_that_lost_something_ends_with_1(capsys: pytest.CaptureFixture[str]):
    def lost(load: Load, seed: int, folder: Path) -> Record:
        empty = Shop((), (), {}, {}, ())
        shops = {"webhook": Shop((), (), {"1": {}}, {}, ()), "poll": empty, "comparison": empty}
        return Record(seed, load.minutes, shops, (), (), {})

    assert durability_run.main(["--json"], lost) == 1

    assert json.loads(capsys.readouterr().out)["counts"]["Lost"] == 1


@pytest.mark.parametrize("problem", [HubError("no hub"), OSError("no hub"), KeyError("no hub")])
def test_a_run_that_could_not_finish_ends_with_2(problem: Exception, capsys: pytest.CaptureFixture[str]):
    def stops(load: Load, seed: int, folder: Path) -> Record:
        raise problem

    assert durability_run.main([], stops) == 2

    assert "no hub" in capsys.readouterr().err


def test_the_script_says_how_it_is_used():
    script = Path(durability_run.__file__)

    done = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True, check=True)

    assert "--minutes" in done.stdout


# The whole of it


@pytest.mark.docker
def test_a_minute_of_load_and_failures_loses_nothing(tmp_path: Path):
    load = Load(
        minutes=1,
        orders=100,
        polled=20,
        compared=2_000,
        compare_every_min=1,
        compared_changes=200,
        compared_removals=10,
        list_page_s=0.1,
        big_every=20,
        decide_after_s=(1, 10),
        reject_every=2,
        failure_every_s=(8, 12),
        settle_minutes=8,
    )

    before = _containers()

    record = durability_run.run(load, 11, tmp_path)

    report = judged(record)
    assert report.passed, report
    assert record.failures
    assert record.decisions
    assert _containers() <= before  # its own is gone


def _containers() -> set[str]:
    """The names of the durability runs' containers there are."""
    command = ["docker", "ps", "--all", "--filter", f"label={durability_hub.LABEL}", "--format", "{{.Names}}"]
    return set(subprocess.run(command, capture_output=True, text=True, check=True).stdout.split())
