"""Run the hub for an hour under load while things go wrong, and count what was lost or doubled (R6.1, Q-04, #47).

    uv run scripts/durability_run.py                       # one hour, a new seed, the report as text
    uv run scripts/durability_run.py --minutes 10 --json   # a shorter try, the report as JSON
    uv run scripts/durability_run.py --seed 42             # the same failures in the same order again

Needs Linux, Docker and the image postgres:18 already pulled; it pulls nothing. It starts a hub of its own
(`durability_hub.py`): a Postgres, two servers and two workers. The shop and the warehouse are outside it, in this
program (`outside_systems.py`), so nothing that is killed holds the truth. The shop changes orders by webhook, orders
that only a poll finds, and a long list that only a comparison finds; one change in 100 doubles a price and waits
for an approval, which this program gives or refuses. About every 90 seconds one thing goes wrong, drawn from the
seed. At the end the shop stops, one last poll and comparison run, and once no work is left the shop is compared
with the warehouse. Exit code 0 when nothing was lost, doubled, sent without approval, out of order or stuck, 1 when
something was, 2 when the run could not finish. The counts are in `durability_report.py`; the guide is
docs/runbook.md, How durable is it.
"""

import argparse
import hashlib
import hmac
import http.client
import json
import queue
import random
import secrets
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from durability_hub import (
    COMPARED,
    ORDERS,
    PACKAGE,
    POLLED,
    SECRET,
    SWITCHED_OFF,
    Hub,
    HubError,
    HubFaults,
    RefusedError,
)
from durability_report import Change, Decision, Failure, Record, Shop, format_report, judged, report_json
from outside_systems import OutsideSystems

SMALL_PRICE, BIG_PRICE = 100, 200  # the big one doubled, so it waits for approval
SENDERS = 8  # requests of the shop under way at once
RESEND_S = 1.0  # until the shop sends an event again that got no answer
ANSWERED_WITHIN_S = 300.0  # the longest an event waits for a server once the shop has stopped
WARM_UP_S = 1_200.0  # the longest the first copy of the shop may take
NAMES = {ORDERS: "webhook", POLLED: "poll", COMPARED: "comparison"}  # how the hub finds what changed in each


@dataclass(frozen=True)
class Load:
    """How much a run does, and how often something goes wrong."""

    minutes: float = 60
    orders: int = 400  # changed by webhook
    polled: int = 100  # changed where only a poll finds it
    compared: int = 100_000  # compared in full
    orders_per_s: float = 5
    polled_per_s: float = 1
    compare_every_min: int = 10
    compared_changes: int = 5_000  # changed between two comparisons, with no event
    compared_removals: int = 40  # removed between two, too few in a slice to count as a mass delete
    list_page_s: float = 3  # how long a page of the long list takes: the list over about a minute
    big_every: int = 100  # one change in so many doubles the price
    decide_after_s: tuple[float, float] = (10, 120)
    reject_every: int = 10  # one decision in so many refuses
    failure_every_s: tuple[float, float] = (60, 120)
    settle_minutes: float = (
        60  # how long the work left may take after the last failure: the longest wait between two tries
    )


class Clock:
    """How a run waits: each part of it until the run stops, or for so long."""

    def __init__(self) -> None:
        self.stopped = threading.Event()

    def every(self, seconds: float, do: Callable[[], None]) -> None:
        """Does it each so many seconds until the run stops; a turn that comes late is made up for."""
        due = time.monotonic() + seconds
        while not self.stopped.wait(max(0.0, due - time.monotonic())):
            do()
            due += seconds


class ShopSide:
    """The shop at work: what it changes in each of its systems, and the events it sends until they are answered."""

    def __init__(self, load: Load, dice: random.Random, ports: Sequence[int]) -> None:
        self.load = load
        self.systems = {
            ORDERS: OutsideSystems(),
            POLLED: OutsideSystems(),
            COMPARED: OutsideSystems(page_delay_s=load.list_page_s),
        }
        self.changes: dict[str, list[Change]] = {name: [] for name in self.systems}
        self._dice = dice
        self._ports = ports
        self._lock = threading.Lock()  # a change and its note are one, whoever makes it
        self._to_send: queue.Queue[str] = queue.Queue()
        self._next_new = load.compared + 1

    @property
    def urls(self) -> dict[str, str]:
        """Each system's address."""
        return {name: system.url for name, system in self.systems.items()}

    def fill(self) -> None:
        """The orders the shop starts with."""
        for name, count in ((ORDERS, self.load.orders), (POLLED, self.load.polled), (COMPARED, self.load.compared)):
            self._change(name, [{"id": number, "price": SMALL_PRICE} for number in range(1, count + 1)])
        for number in range(1, self.load.orders + 1):
            self._to_send.put(str(number))

    def _change(self, name: str, orders: Sequence[Mapping[str, Any]]) -> None:
        with self._lock:
            made = self.systems[name].change(*orders)
            at = time.time()
            self.changes[name] += [
                Change(NAMES[name], str(each["id"]), each["version"], at, each["price"]) for each in made
            ]

    def change_an_order(self) -> None:
        """One order changes and is sent; now and then its price doubles, and comes back at its next change."""
        key = self._dice.randint(1, self.load.orders)
        is_big = self._dice.randrange(self.load.big_every) == 0
        self._change(ORDERS, [{"id": key, "price": BIG_PRICE if is_big else SMALL_PRICE}])
        self._to_send.put(str(key))

    def change_a_polled_order(self) -> None:
        """One order changes where only a poll finds it."""
        self._change(POLLED, [{"id": self._dice.randint(1, self.load.polled), "price": SMALL_PRICE}])

    def change_the_long_list(self) -> None:
        """Many orders of the long list change, a few go and as many come, and no event says so."""
        system = self.systems[COMPARED]
        keys = self._dice.sample(
            sorted(system.orders(), key=int), self.load.compared_changes + self.load.compared_removals
        )
        self._change(COMPARED, [{"id": int(key), "price": SMALL_PRICE} for key in keys[self.load.compared_removals :]])
        with self._lock:
            system.remove(*keys[: self.load.compared_removals])
        new = range(self._next_new, self._next_new + self.load.compared_removals)
        self._next_new = new.stop
        self._change(COMPARED, [{"id": number, "price": SMALL_PRICE} for number in new])

    def take_back(self, keys: Sequence[str]) -> None:
        """The shop puts a refused price right again, and sends the orders."""
        self._change(ORDERS, [{"id": int(key), "price": SMALL_PRICE} for key in keys])
        for key in keys:
            self._to_send.put(key)

    # -- its events ---------------------------------------------------------------------------------------

    def send_until(self, is_over: Callable[[], bool]) -> None:
        """Sends each changed order's event, again under the same id until a server answers for it; one sender of many."""
        while not (is_over() and self._to_send.empty()):
            try:
                key = self._to_send.get(timeout=0.2)
            except queue.Empty:
                continue
            event = json.dumps({"id": f"evt-{secrets.token_hex(8)}", "key": key}).encode()
            tried, over_at = 0, None
            while not self._post(self._ports[tried % len(self._ports)], event):
                tried += 1
                if is_over():
                    over_at = over_at or time.monotonic()
                    if time.monotonic() - over_at > ANSWERED_WITHIN_S:
                        raise HubError("no server takes the shop's events")
                time.sleep(RESEND_S if tried % len(self._ports) == 0 else 0)
            self._to_send.task_done()

    def _post(self, port: int, body: bytes) -> bool:
        """Whether that server answered that it has the event."""
        signed = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            headers = {"Content-Type": "application/json", "X-Fcon-Signature": signed}
            connection.request("POST", f"/hooks/{PACKAGE}.{ORDERS}", body=body, headers=headers)
            return connection.getresponse().status == http.client.ACCEPTED
        except OSError, http.client.HTTPException:
            return False
        finally:
            connection.close()

    # -- what became of it --------------------------------------------------------------------------------

    def is_in_step(self, name: str) -> bool:
        """Whether the warehouse holds exactly what that system of the shop does."""
        system = self.systems[name]
        return system.records(name) == system.orders()

    def result(self) -> dict[str, Shop]:
        """What changed in each system, and what became of it."""
        return {
            NAMES[name]: Shop(
                tuple(self.changes[name]),
                system.effects(),
                system.orders(),
                system.records(name),
                [(each.at, len(each.keys)) for each in system.requests("write")],
            )
            for name, system in self.systems.items()
        }


class Approver:
    """Decides what waits for approval: each hold after a while of its own, most of them approved."""

    def __init__(self, hub: Hub, shop: ShopSide, load: Load, dice: random.Random) -> None:
        self._hub, self._shop, self._load, self._dice = hub, shop, load, dice
        self._due: dict[str, tuple[float, bool]] = {}  # hold -> when it is decided, and whether it is approved
        self.decisions: list[Decision] = []
        self.is_last = False  # at the end, everything that waits is decided at once

    def look(self) -> None:
        """Decides each hold whose time has come."""
        listed = self._hub.call("GET", "/holds")
        holds = cast(list[dict[str, Any]], listed["holds"]) if listed else []
        for hold in holds:
            if hold["state"] != "waiting":
                continue
            wait_s, approves = (
                self._dice.uniform(*self._load.decide_after_s),
                self._dice.randrange(self._load.reject_every) != 0,
            )
            due, approves = self._due.setdefault(hold["id"], (time.time() + wait_s, approves))
            if self.is_last or time.time() >= due:
                self._decide(hold["id"], approves=approves)

    def _decide(self, hold_id: str, *, approves: bool) -> None:
        """Decides the hold as it is shown now; one that no server answers for is decided again at the next look."""
        shown = self._hub.call("GET", f"/holds/{hold_id}")
        if shown is None:
            return
        keys = [str(each["key"]) for each in shown["hold"]["changes"]]
        body = {"row_version": shown["hold"]["row_version"], "reason": "the durability run decided it"}
        sent_at = time.time()
        try:
            self._hub.call("POST", f"/holds/{hold_id}/{'approve' if approves else 'reject'}", body)
        except RefusedError:
            return  # not decided: the hold changed since it was shown, and is decided again at the next look
        self.decisions.append(Decision(frozenset(keys), sent_at, approves))
        if not approves:  # with no answer too: the refusal may have been written before the server was killed
            self._shop.take_back(keys)


@dataclass
class DurabilityRun:
    """One run: the hub, the shop, the approver, the failures and what they wrote down."""

    hub: Hub
    shop: ShopSide
    approver: Approver
    load: Load
    seed: int
    clock: Clock = field(default_factory=Clock)
    measured_from: float = 0.0  # when the first copy had ended
    failures: list[Failure] = field(default_factory=list[Failure])
    problem: BaseException | None = None  # what stopped a part of the run

    def say(self, what: str) -> None:
        """Tells whoever watches what the run does now."""
        print(f"- {time.strftime('%H:%M:%S')} {what}", file=sys.stderr, flush=True)

    def _guarded(self, part: Callable[[], None]) -> Callable[[], None]:
        """A part of the run as a thread's work: what stops it stops the run, and is raised at its end."""

        def work() -> None:
            try:
                part()
            except BaseException as err:  # noqa: BLE001 - kept, and raised by the run itself
                self.problem = err
                self.clock.stopped.set()

        return work

    def _parts(self) -> list[Callable[[], None]]:
        """What goes on while the run lasts."""
        clock, load = self.clock, self.load
        return [
            lambda: clock.every(1 / load.orders_per_s, self.shop.change_an_order),
            lambda: clock.every(1 / load.polled_per_s, self.shop.change_a_polled_order),
            lambda: clock.every(load.compare_every_min * 60, self.shop.change_the_long_list),
            lambda: clock.every(1, self.approver.look),
            self._break_things,
        ]

    def _break_things(self) -> None:
        """One failure after another, each drawn from the seed, until the run stops; each is repaired before the next."""
        dice, faults = random.Random(self.seed), HubFaults(self.hub, self.clock.stopped)  # noqa: S311 - a schedule, not a secret
        while not self.clock.stopped.wait(dice.uniform(*self.load.failure_every_s)):
            what = dice.choice(sorted(faults.all))
            self.say(what)
            at = time.time()
            faults.all[what](dice)
            self.failures.append(Failure(what, at, time.time()))

    def _wait(self, is_done: Callable[[], bool], timeout_s: float) -> bool:
        """Whether it was done within that time."""
        deadline = time.monotonic() + timeout_s
        while not is_done():
            if time.monotonic() > deadline:
                return False
            time.sleep(1)
        return True

    def warm_up(self) -> None:
        """The shop's orders brought to the warehouse for the first time, before anything is measured."""
        self.shop.fill()
        self.hub.start_run(POLLED)
        self.hub.start_run(COMPARED)
        if not self._wait(self._is_quiet, WARM_UP_S):
            raise HubError(f"the first copy of the shop did not end: {self.hub.work_left()}")
        self.measured_from = time.time()
        for name, changes in self.shop.changes.items():
            self.say(f"{len(changes)} orders of {name} copied")
        for dataset in (POLLED, COMPARED):
            self.hub.set(f"{dataset}-out", "on", "on")

    def _is_quiet(self) -> bool:
        return all(map(self.shop.is_in_step, self.shop.systems)) and not self.hub.work_left()

    def _under_way(self, senders: Sequence[threading.Thread]) -> None:
        """The load and the failures, for as long as the run is told to last."""
        parts = [threading.Thread(target=self._guarded(each), daemon=True) for each in self._parts()]
        for each in parts:
            each.start()
        self.clock.stopped.wait(self.load.minutes * 60)
        self.clock.stopped.set()
        for each in parts:
            each.join()
        if self.problem is not None:  # before the senders: with no server left, theirs would never end
            raise self.problem
        for each in senders:
            each.join()
        if self.problem is not None:
            raise self.problem

    def _settle(self) -> dict[str, int]:
        """The last poll and comparison run, the last approvals given, and the work ends; what is left when it doesn't."""
        for dataset in (POLLED, COMPARED):
            self.hub.set(f"{dataset}-out", "schedule", SWITCHED_OFF)
            self.hub.start_run(dataset)
        self.approver.is_last = True

        def is_over() -> bool:
            self.approver.look()
            self.shop.send_until(lambda: True)
            return self._is_quiet()

        self._wait(is_over, self.load.settle_minutes * 60)
        return self.hub.work_left()

    def go(self) -> Record:
        """The whole run, from the first copy to the comparison of the shop with the warehouse."""
        senders = [
            threading.Thread(target=self._guarded(lambda: self.shop.send_until(self.clock.stopped.is_set)), daemon=True)
            for _each in range(SENDERS)
        ]
        for each in senders:
            each.start()
        self.warm_up()
        self.say(f"{self.load.minutes:g} minutes of load and failures, seed {self.seed}")
        self._under_way(senders)
        self.say("the shop stops; waiting until no work is left")
        left = self._settle()
        return Record(
            self.seed,
            self.load.minutes,
            self.shop.result(),
            self.approver.decisions,
            self.failures,
            left,
            self.measured_from,
            self.hub.given_up(),
            self.hub.tries(),
            BIG_PRICE,
        )


def run(load: Load, seed: int, folder: Path) -> Record:
    """Runs the hub and the shop under this load, everything of theirs in `folder`; what was written down."""
    dice = random.Random(seed)  # noqa: S311 - a schedule, not a secret
    ports: list[int] = []
    shop = ShopSide(load, dice, ports)
    hub = Hub(folder, shop.urls, load.compare_every_min)
    ports += hub.server_ports.values()
    with ExitStack[bool | None]() as running:
        for system in shop.systems.values():
            running.enter_context(system.running())
        running.enter_context(hub.running())
        return DurabilityRun(hub, shop, Approver(hub, shop, load, dice), load, seed).go()


def main(argv: Sequence[str], runs: Callable[[Load, int, Path], Record] = run) -> int:
    """Runs and prints the report; 0 when all that must be 0 is, 1 when something is not, 2 when it could not finish."""
    parser = argparse.ArgumentParser(prog="durability_run.py", description="Run the hub under load and failures.")
    parser.add_argument("--minutes", type=float, default=Load.minutes, help="how long the failures go on (default 60)")
    parser.add_argument(
        "--seed", type=int, default=secrets.randbelow(1_000_000), help="the failures' order (default new)"
    )
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--logs", type=Path, help="a new folder to keep the hub's logs in (default: they are removed)")
    args = parser.parse_args(argv)
    print(f"durability run: {args.minutes:g} minutes, seed {args.seed}", file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory(prefix="fcon-durability-") as folder:
        try:
            if args.logs is not None:
                args.logs.mkdir(parents=True)
            report = judged(runs(Load(minutes=args.minutes), args.seed, (args.logs or Path(folder)).resolve()))
        except Exception as problem:  # noqa: BLE001 - whatever stopped it, it says nothing about the hub: never exit code 1
            traceback.print_exc()
            print(f"durability_run.py: {problem}", file=sys.stderr)
            return 2
    print(report_json(report) if args.json else format_report(report))
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
