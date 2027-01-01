"""Measure the hub's speed against its targets: Q-01, Q-02, Q-03 and Q-18 of docs/requirements.md (#283).

    uv run scripts/load_run.py                            # everything, about 45 minutes, the report as text
    uv run scripts/load_run.py --only first-load          # one of: first-load, webhook, day, approvals
    uv run scripts/load_run.py --earlier runs --out runs/new.json   # compared with earlier runs, and kept

Needs Linux, Docker and the image postgres:18 already pulled; it pulls nothing. Each measurement starts a hub of
its own (`load_hub.py`), on an empty database, so none slows the next:

- **first-load**: a million new records read by one worker until their version is sealed, three times; the middle counts.
- **webhook**: 50 events a second, first with a destination that answers, then with one that does not. From when an
  event was due, until its answer and until its change (or a newer one of its order) is at the destination.
- **day**: changed records for 20 minutes, as fast as the smallest setup sends them, scaled to a day.
- **approvals**: 100,000 changed records sent without and with an approval rule. Reported only (#185).

Exit code 0 when no number is too slow, 1 when one is, 2 when the run could not finish. What is too slow is decided in
`load_report.py`; the guide is docs/runbook.md, How fast is it.
"""

import argparse
import hashlib
import hmac
import http.client
import json
import platform
import random
import secrets
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, LiteralString

from durability_hub import SECRET, HubError
from durability_report import Change, Shop, arrivals
from load_hub import DAY, FIRST, GATED, ORDERS, PLAIN, TURNS, LoadHub, Machine, Sizes, python_folders
from load_report import Measured, earlier_runs, format_report, judged, report_json
from outside_systems import OutsideSystems

SENDERS = 64  # events under way at once: enough that a slow answer does not hold the next one back
NOT_TAKEN_S = 30.0  # the longest the shop waits for an answer
ROUTE = "orders"  # what the package calls the warehouse's route
DAY_S = 86_400
FINISH_WITHIN_S = 1_500.0  # the longest a bulk load may take: a seal that never ends stops the run here
LOOK_EVERY_S = 0.25


@dataclass(frozen=True)
class Load:
    """How much a run does. Two runs are compared only when it is the same."""

    sizes: Sizes = field(default_factory=Sizes)
    first_loads: int = 3
    events_per_s: int = 50
    orders: int = 2_000  # the webhook's, each changed again and again
    warm_up_s: float = 60  # of events before those measured
    answering_s: float = 300  # of events with a destination that answers
    arrive_within_s: float = 60  # how long after the last of them an event may still arrive
    silent_s: float = 300  # of events with one that does not
    day_s: float = 1_200
    smallest: Machine = field(default_factory=lambda: Machine(processors=2, memory_gb=4))


@dataclass(frozen=True)
class Found:
    """What one measurement found: its numbers by the names of `load_report.SPEEDS`, and a note on each."""

    values: Mapping[str, float]
    notes: Mapping[str, str]


def say(what: str) -> None:
    """Tells whoever watches what the run does now."""
    print(f"- {time.strftime('%H:%M:%S')} {what}", file=sys.stderr, flush=True)


def share(values: Sequence[float], percent: int) -> float:
    """The value that so many in 100 of these are at or under."""
    ordered = sorted(values)
    return ordered[max(0, -(-len(ordered) * percent // 100) - 1)]


# -- bulk loads ------------------------------------------------------------------------------------------------

_SEALED: LiteralString = """
    SELECT extract(epoch FROM version.sealed_at - version.read_started_at)::float8, version.records_read
    FROM fcon.version AS version WHERE version.state = 'sealed'
"""
_SENT: LiteralString = """
    SELECT route.name, extract(epoch FROM delivery.applied_at - delivery.created_at)::float8, delivery.applied
    FROM fcon.delivery AS delivery
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE delivery.state = 'applied' ORDER BY delivery.applied_at
"""
_FAILED: LiteralString = "SELECT count(*) FROM fcon.task WHERE state = 'failed'"


def check_processes(hub: LoadHub, what: str) -> None:
    """Raises HubError when a process of the hub has ended: its speed then says nothing."""
    if ended := hub.ended():
        raise HubError(f"{' and '.join(ended)} ended while the run waited for {what}")


def check(hub: LoadHub, what: str) -> None:
    """Raises HubError when a process of the hub has ended, or a piece of its work failed."""
    check_processes(hub, what)
    if hub.rows(_FAILED) != [(0,)]:
        raise HubError(f"work failed while the run waited for {what}: {hub.work_left()}")


def until(hub: LoadHub, is_done: Callable[[], bool], what: str) -> None:
    """Returns once it is done; raises HubError when the hub is not well meanwhile, or after the longest time."""
    deadline = time.monotonic() + FINISH_WITHIN_S
    while not is_done():
        check(hub, what)
        if time.monotonic() > deadline:
            raise HubError(f"gave up after {FINISH_WITHIN_S:.0f} s waiting for {what}: {hub.work_left()}")
        time.sleep(LOOK_EVERY_S)


def sealed_rate(sealed: Sequence[tuple[Any, ...]], size: int) -> float:
    """Records a second of the one version sealed; raises HubError unless it has every record, as a shorter load says nothing."""
    ((seconds, records),) = sealed
    if records != size:
        raise HubError(f"the first load sealed {records:,} records, not {size:,}")
    return records / seconds


def first_load(load: Load, folder: Path) -> Found:
    """New records read into an empty hub until they are sealed, each time in a new one; nothing is sent."""
    rates: list[float] = []
    for number in range(1, load.first_loads + 1):
        hub = new_hub(load, folder / f"first-load-{number}")
        with hub.running():
            hub.pause(FIRST)
            hub.start_run(FIRST)
            until(hub, lambda hub=hub: bool(hub.rows(_SEALED)), "the first load's seal")
            rates.append(sealed_rate(hub.rows(_SEALED), load.sizes.first))
        say(f"first load {number}: {rates[-1]:,.0f} records a second")
    each = ", ".join(f"{rate:,.0f}" for rate in rates)
    return Found({"first-load": statistics.median(rates)}, {"first-load": f"each time: {each}"})


def approvals(load: Load, folder: Path) -> Found:
    """The same changed records sent without and with an approval rule that lets each of them through."""
    hub = new_hub(load, folder / "approvals")
    with hub.running():
        for _turn in range(2):  # the first brings the records, the second changes each
            for dataset in (PLAIN, GATED):
                hub.start_run(dataset)
                until(hub, lambda: not hub.work_left(), f"{dataset}'s records to be sent")
            hub.count_up()
        took = changes_took(hub.rows(_SENT), load.sizes.approvals)
    return Found(
        {PLAIN: took[PLAIN], GATED: took[GATED]}, {GATED: f"{took[GATED] / took[PLAIN]:.1f} times as long as without"}
    )


def changes_took(sent: Sequence[tuple[Any, ...]], size: int) -> dict[str, float]:
    """How long each of the approvals' routes took to send its changes: its second delivery, the first brought the records.

    Raises HubError unless each route sent twice, the second time every record: a number of another load says nothing.
    """
    took: dict[str, float] = {}
    for dataset in (PLAIN, GATED):
        mine = [(seconds, count) for name, seconds, count in sent if name.endswith(f"to-{dataset}")]
        if [count for _seconds, count in mine] != [size, size]:  # the records, then their changes
            raise HubError(f"{dataset} sent {[count for _seconds, count in mine]} records, not {size:,} twice")
        took[dataset] = mine[1][0]
    return took


class Polls:
    """The day's flows, each polled again as soon as its last changes were sent."""

    def __init__(self, hub: LoadHub) -> None:
        self._hub = hub
        self.started = dict.fromkeys(DAY, 0)

    def go_on(self) -> int:
        """Starts the next poll of each flow that has sent its last one's; how many records have arrived so far."""
        sent = self._hub.rows(_SENT)
        for dataset in DAY:
            if sum(name.endswith(f"to-{dataset}") for name, _seconds, _count in sent) == self.started[dataset]:
                self._hub.start_run(dataset)
                self.started[dataset] += 1
        return sum(count for _name, _seconds, count in sent)


def day(load: Load, folder: Path) -> Found:
    """Changed records from several flows at once, as fast as the smallest setup sends them."""
    hub = new_hub(load, folder / "day", load.smallest)
    with hub.running():
        polls = Polls(hub)

        def has_every_record() -> bool:
            """Whether each flow has sent all its records once, so every later one is a change."""
            polls.go_on()
            return min(polls.started.values()) > TURNS

        def is_over() -> bool:
            """Whether the measured time is up; the polls go on until then."""
            polls.go_on()
            return time.monotonic() - began >= load.day_s

        until(hub, has_every_record, "the day's records to be sent once")
        hub.count_up()
        began, before = time.monotonic(), polls.go_on()
        until(hub, is_over, "the day's changes")
        arrived, seconds = polls.go_on() - before, time.monotonic() - began
    return Found({"day": arrived / seconds * DAY_S}, {"day": f"{arrived:,} arrived in {seconds / 60:.0f} minutes"})


# -- the webhook -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Event:
    """One event the shop sent: when it was due, and how long its answer took from then; None when it was not taken.

    One the shop never got to send, its longest wait over before a sender was free, is not sent: nor is its change made.
    """

    due: float
    answered_s: float | None
    is_sent: bool = True


class Webhook:
    """The shop at a steady pace: each order it changes is sent at its moment, whether or not the last was answered."""

    def __init__(self, load: Load, shop: OutsideSystems, port: int) -> None:
        self.load, self.shop, self.port = load, shop, port
        self.changes: list[Change] = []
        self._dice = random.Random(283)  # noqa: S311 - which order changes, not a secret
        self._lock = threading.Lock()  # a change and its note are one, and the dice are shared

    def send_for(self, seconds: float) -> list[Event]:
        """Sends events for so long; what became of each."""
        began, began_at = time.monotonic(), time.time()
        with ThreadPoolExecutor(SENDERS) as senders:
            sent: list[Future[Event]] = []
            for number in range(round(seconds * self.load.events_per_s)):
                after = number / self.load.events_per_s
                time.sleep(max(0.0, began + after - time.monotonic()))
                sent.append(senders.submit(self._send, began_at + after))
            return [each.result() for each in sent]

    def _send(self, due: float) -> Event:
        """Changes an order and tells the hub; an event whose sender was free only after its longest wait is not sent.

        So a server that takes events and never answers holds each sender for the rest of that wait at most, and the
        events behind them do not pile up: every `send_for` ends within its time and one longest wait.
        """
        if (left_s := due + NOT_TAKEN_S - time.time()) <= 0:
            return Event(due, None, is_sent=False)
        with self._lock:
            key = self._dice.randint(1, self.load.orders)
            ((made),) = self.shop.change({"id": key, "price": 100})
            self.changes.append(Change(ROUTE, str(key), made["version"], due))
        is_taken = self._post(json.dumps({"id": f"evt-{secrets.token_hex(8)}", "key": str(key)}).encode(), left_s)
        return Event(due, time.time() - due if is_taken else None)

    def _post(self, body: bytes, within_s: float) -> bool:
        """Whether the server answered, within so many seconds, that it has the event."""
        signed = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=within_s)
        try:
            headers = {"Content-Type": "application/json", "X-Fcon-Signature": signed}
            connection.request("POST", f"/hooks/{LoadHub.package}.{ORDERS}", body=body, headers=headers)
            return connection.getresponse().status == http.client.ACCEPTED
        except OSError, http.client.HTTPException:
            return False
        finally:
            connection.close()


def taken(events: Sequence[Event], case: str) -> None:
    """Raises HubError when the server took none of the events: their wait then says the webhook is down, not slow."""
    if all(each.answered_s is None for each in events):
        raise HubError(f"the server took none of {len(events):,} events with {case}")


def arrival_times(
    changes: Sequence[Change], shop: OutsideSystems, looked_at: float, events: Sequence[Event] = ()
) -> tuple[list[float], int]:
    """How long each change took to arrive, and how many did; one that did not counts as arriving when it was looked at.

    So does each of the events that was never sent: the hub, too slow to answer, held back the load it was measured at.
    """
    arrived = arrivals(Shop(changes, shop.effects(ROUTE), {}, {}, ()))
    times = [arrived.get((each.key, each.version), looked_at) - each.at for each in changes]
    times += [looked_at - each.due for each in events if not each.is_sent]
    return times, len(arrived)


def answer_times(events: Sequence[Event]) -> list[float]:
    """How long each event waited for its answer; one that was not taken counts as the longest wait."""
    return [NOT_TAKEN_S if each.answered_s is None else each.answered_s for each in events]


def webhook(load: Load, folder: Path) -> Found:
    """Events at a steady pace: how long until each is answered, and until each has arrived."""
    with ExitStack[bool | None]() as running:
        shop = OutsideSystems()
        running.enter_context(shop.running())
        hub = new_hub(load, folder / "webhook", url=shop.url)
        running.enter_context(hub.running())
        sender = Webhook(load, shop, hub.server_ports["server"])
        sender.send_for(load.warm_up_s)
        hub.count_up()
        warm = len(sender.changes)
        answering = sender.send_for(load.answering_s)
        measured = sender.changes[warm:]
        time.sleep(load.arrive_within_s)
        check(hub, "the events to arrive")
        taken(answering, "a destination that answers")
        times, arrived = arrival_times(measured, shop, time.time(), answering)
        if not arrived:
            raise HubError("no event arrived at the destination")
        say(f"{arrived:,} of {len(measured):,} events arrived; now the destination stops answering")
        shop.hold("write")
        silent = sender.send_for(load.silent_s)
        check_processes(hub, "the events of a silent destination")  # not its work, which fails here by design
        taken(silent, "a destination that does not answer")
    slowest = max((answering, silent), key=lambda events: share(answer_times(events), 99))
    waits = answer_times(slowest)
    not_taken = sum(each.answered_s is None for each in [*answering, *silent])
    return Found(
        {"arrival": share(times, 95), "answer": share(waits, 99) * 1_000},
        {
            "arrival": f"{arrived:,} of {len(times):,} had arrived {load.arrive_within_s:.0f} s after the last; "
            f"the middle one took {statistics.median(times):,.1f} s",
            "answer": f"with a destination that {'answers' if slowest is answering else 'does not answer'}, the slower case; "
            f"the middle one took {statistics.median(waits) * 1_000:,.0f} ms; "
            f"{not_taken} of {len(answering) + len(silent):,} not taken",
        },
    )


# -- the run -----------------------------------------------------------------------------------------------------

type Measuring = Callable[[Load, Path], Found]
MEASUREMENTS: dict[str, Measuring] = {
    "first-load": first_load,
    "webhook": webhook,
    "day": day,
    "approvals": approvals,
}


def new_hub(load: Load, folder: Path, machine: Machine | None = None, url: str = "") -> LoadHub:
    """A hub that is not started yet, its files in a new folder."""
    folder.mkdir(parents=True)
    return LoadHub(folder, {ORDERS: url}, 1, sizes=load.sizes, machine=machine)


def processor() -> str:
    """This machine's processors, as it names them: runs on another kind are not compared."""
    lines = Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines()
    names = [line.split(":", 1)[1].strip() for line in lines if line.startswith("model name")]
    return f"{len(names)} x {names[0]}" if names else platform.machine()


def commit() -> str:
    """The commit this checkout is at."""
    words = ["git", "-C", str(Path(__file__).parent), "rev-parse", "HEAD"]
    return subprocess.run(words, capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603 - fixed words


def measure(load: Load, names: Sequence[str], folder: Path) -> Measured:
    """Takes the measurements of these names, one after another."""
    began = datetime.now(UTC).isoformat(timespec="seconds")
    values: dict[str, float] = {}
    notes: dict[str, str] = {}
    if "day" in names:
        python_folders()  # a Python the day's hub can't run on is said now, not after the other measurements
    for name in names:
        say(f"measuring {name}")
        found = MEASUREMENTS[name](load, folder)
        say(", ".join(f"{each} {value:,.1f}" for each, value in found.values.items()))
        values |= found.values
        notes |= found.notes
    as_json: dict[str, Any] = asdict(load)
    return Measured(processor(), as_json, values, notes, began, commit())


type Measures = Callable[[Load, Sequence[str], Path], Measured]


def main(argv: Sequence[str], measures: Measures = measure) -> int:
    """Measures and prints the report; 0 when nothing is too slow, 1 when something is, 2 when it could not finish."""
    parser = argparse.ArgumentParser(prog="load_run.py", description="Measure the hub's speed against its targets.")
    parser.add_argument("--only", choices=MEASUREMENTS, action="append", help="measure only this (may be repeated)")
    parser.add_argument("--earlier", type=Path, help="a folder with the JSON reports of earlier runs, to compare with")
    parser.add_argument("--out", type=Path, help="a file to keep the report in as JSON")
    parser.add_argument("--logs", type=Path, help="a new folder to keep the hubs' logs in (default: they are removed)")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="fcon-load-") as scratch:
        try:
            earlier = earlier_runs(args.earlier) if args.earlier else []
            folder = args.logs or Path(scratch)
            run = measures(Load(), args.only or list(MEASUREMENTS), folder.resolve())
            lines = judged(run, earlier)
            if args.out is not None:
                args.out.write_text(report_json(run, lines) + "\n", encoding="utf-8")
        except Exception as problem:  # noqa: BLE001 - whatever stopped it says nothing about the speed: never exit code 1
            traceback.print_exc()
            print(f"load_run.py: {problem}", file=sys.stderr)
            return 2
    print(format_report(run, lines, earlier))
    return 1 if any(each.is_too_slow for each in lines) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
