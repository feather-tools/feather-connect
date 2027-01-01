"""The hub of a load test: one server and one worker, its package, and, for the day's records, a machine of a fixed size.

`scripts/load_run.py` starts a fresh one for each number it measures. It is the durability run's hub
(`durability_hub.py`) with a package of its own and nothing between it and its database. The package makes the
records of the bulk loads itself, so no outside system slows them; only the webhook's orders come from the shop
of `outside_systems.py`, which notes when each arrived at the warehouse.
"""

import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

import psycopg
from durability_hub import IMAGE, LABEL, SECRET, Hub, HubError
from restore_drill import fcon_command, run_command

NEVER = "2100-01-01T00:00:00+00:00"
# The datasets, each with a flow `<dataset>-out` and a route `to-<dataset>`.
FIRST, ORDERS = "first", "orders"  # a first load of new records; the orders a webhook names
PLAIN, GATED = "plain", "gated"  # the same records, sent without and with an approval rule
DAY = ("day-1", "day-2", "day-3", "day-4")  # changed records without end, as many at once as the worker has places
TURNS = 5  # so many polls of the day's bring each of its records once; the next ones change them
REPOSITORY = Path(__file__).resolve().parents[1]

CODE = '''"""The load tests' package: records it makes itself, and the orders of a shop's webhook."""

import json
import urllib.request

import fcon_sdk as fc

BLOCK = 5_000
URL = %(url)r


def record(number, turn):
    """One record of ten fields, about 200 bytes as JSON; its price moves a little with each turn."""
    return {"id": number, "turn": turn, "price": 100 + turn %% 2, "quantity": number %% 7, "status": "paid",
            "customer": "customer " + str(number %% 90_000), "city": "city " + str(number %% 500),
            "ordered_at": "2026-12-01T10:00:00Z", "currency": "EUR", "note": "order " + str(number) + " of the load test"}


class Made(fc.Source):
    """Records made on the spot: `count` a read, out of `keys` ids, the next ones each time."""

    connection = "shop"

    def __init__(self, count, keys=None):
        self.count, self.keys = count, keys or count

    def read(self, ctx, pos, partition=None):
        """The next turn's records, a block at a time."""
        turn = (pos or 0) + 1
        first = (turn - 1) * self.count
        for start in range(0, self.count, BLOCK):
            end = min(start + BLOCK, self.count)
            numbers = range(first + start, first + end)
            yield fc.Block([record(each %% self.keys, turn) for each in numbers], cursor=turn, last=end == self.count)


class Sink(fc.Destination):
    """A warehouse that takes everything at once."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write(self, ctx, block):
        """Says it has every change."""
        return fc.Outcomes({each.change_id: fc.Outcome("applied", dest_id=each.change_id) for each in block.changes})


def ask(url, **asked):
    """One question to a system outside, as JSON; an answer that never comes is a passing error."""
    request = urllib.request.Request(url, data=json.dumps(asked, default=str).encode())
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return json.loads(answer.read())
    except (OSError, ValueError) as err:
        raise fc.Retry(reason="no answer: " + type(err).__name__)


class Shop(fc.Source):
    """A shop that names a changed order in an event, and is asked for it by key."""

    connection = "shop"

    def fetch(self, ctx, keys):
        """What it has now of each key."""
        found = {str(each["id"]): each for each in ask(URL + "/shop/fetch", keys=list(keys))}
        yield fc.Block(list(found.values()), deletes=[fc.Deleted(key) for key in keys if key not in found], last=True)


class Warehouse(fc.Destination):
    """The warehouse outside, which updates its records by key and notes when each came."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write(self, ctx, block):
        """Sends the block's changes in one request."""
        changes = [{"change_id": each.change_id, "idem_key": each.idem_key, "op": each.op, "key": each.key,
                    "record": each.record and dict(each.record)} for each in block.changes]
        said = ask(URL + "/warehouse/orders/write", changes=changes)
        words = {"applied": "applied", "repeat": "already_current"}
        return fc.Outcomes({each: fc.Outcome(words[answer], dest_id=each) for each, answer in said.items()})


orders = fc.Dataset("orders", source=Shop(), key="id", partition=fc.ByKeyHash(16),
                    change=fc.Events(secret=fc.Secret("orders_webhook"), signature="hmac-sha256"))
orders_out = fc.Flow("orders-out", orders, to=[fc.Route(Warehouse("warehouse"), name="to-orders")])


def bulk(name, count, keys=None, change=None, **route):
    """A dataset of records made on the spot, and its flow."""
    dataset = fc.Dataset(name, source=Made(count, keys), key="id", change=change or fc.Cursor("turn"))
    return dataset, fc.Flow(name + "-out", dataset, to=[fc.Route(Sink("sink"), name="to-" + name, **route)])


first, first_out = bulk("first", %(first)d, change=fc.Full())
plain, plain_out = bulk("plain", %(approvals)d)
gated, gated_out = bulk("gated", %(approvals)d, approval=fc.Approval(rules={"price-moves": "price change > 50%%"}))

day_1, day_1_out = bulk("day-1", %(turn)d, keys=%(keys)d)
day_2, day_2_out = bulk("day-2", %(turn)d, keys=%(keys)d)
day_3, day_3_out = bulk("day-3", %(turn)d, keys=%(keys)d)
day_4, day_4_out = bulk("day-4", %(turn)d, keys=%(keys)d)
'''


@dataclass(frozen=True)
class Sizes:
    """How many records each bulk load has."""

    first: int = 1_000_000
    approvals: int = 100_000
    turn: int = 10_000  # one poll's changed records, of the day's


@dataclass(frozen=True)
class Machine:
    """The size of the two machines of a deployment: the hub's, its server and worker sharing it, and the database's."""

    processors: int
    memory_gb: int

    def limits(self) -> list[str]:
        """The size as Docker's words."""
        return [f"--cpus={self.processors}", f"--memory={self.memory_gb}g", f"--memory-swap={self.memory_gb}g"]


def python_folders() -> list[str]:
    """The folders this Python runs from, which a machine of a fixed size needs to run it too.

    Raises HubError for the system's own Python: it needs the system's libraries, and the container has others.
    """
    if Path(sys.base_prefix) == Path("/usr"):
        raise HubError(
            "the day's hub needs a Python of uv's own, not the system's: set UV_MANAGED_PYTHON=1, uv sync again"
        )
    # uv links the environment's Python to a folder named 3.14, itself a link to the one named 3.14.x: both are needed.
    linked = (Path(sys.prefix) / "bin" / "python").readlink().parents[1]
    return sorted({sys.prefix, sys.base_prefix, str(linked)})


@dataclass
class LoadHub(Hub):
    """A hub under load: one server, one worker, on the whole of this machine or on two of a fixed size."""

    package: ClassVar[str] = "load-flows"
    module: ClassVar[str] = "load_flows"
    workers: ClassVar[Sequence[str]] = ("worker",)

    sizes: Sizes = field(default_factory=Sizes)
    machine: Machine | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        self.hub_machine = f"{self.container}-hub"
        self.server_ports = {"server": self.server_ports["server-1"]}
        self.environment |= {"FCON_DATABASE_URL": self.direct_url, "FCON_ENVIRONMENT": "load"}

    def code(self) -> str:
        """The code of the load tests' package."""
        sizes = self.sizes
        return CODE % {
            "url": self.urls[ORDERS],
            "first": sizes.first,
            "approvals": sizes.approvals,
            "turn": sizes.turn,
            "keys": sizes.turn * TURNS,
        }

    def prepare(self) -> None:
        """Gives the webhook its secret and turns its flow on; the bulk loads are started by hand, one at a time."""
        self.fcon("connections", "set-secret", "shop", f"{ORDERS}_webhook", "--reason", "load", stdin=SECRET + "\n")
        self.turn_on()
        if self.machine is not None:
            run_command(self._machine_command(self.machine))

    def turn_on(self) -> None:
        """The webhook's flow runs from now on."""
        self.set(f"{ORDERS}-out", "on", "on")

    def pause(self, dataset: str) -> None:
        """Nothing of the dataset is sent from now on."""
        self.set(f"to-{dataset}", "paused-until", NEVER)

    def ended(self) -> list[str]:
        """The names of its processes that have stopped by themselves."""
        return [name for name, process in self.processes.items() if process.poll() is not None]

    def count_up(self) -> None:
        """Has the database count its tables now, as it does by itself once a hub has run for a few minutes."""
        with psycopg.connect(self.direct_url, autocommit=True, connect_timeout=5) as connection:
            connection.execute("ANALYZE")

    # -- the machines of a fixed size -----------------------------------------------------------------------

    def database(self) -> list[str]:
        """The command that starts its Postgres, on a machine of its own size when one is named."""
        command = super().database()
        return command if self.machine is None else [*command[:2], *self.machine.limits(), *command[2:]]

    def _machine_command(self, machine: Machine) -> list[str]:
        """The command that starts the hub's machine: an idle container of that size, which sees the files the hub runs from.

        Its server and worker run inside it, from this checkout, so they share its processors and memory.
        """
        words = ["docker", "run", "-d", "--pull=never", "--init", "--name", self.hub_machine, "--label", LABEL]
        words += [*machine.limits(), "--network=host", "--user", f"{os.getuid()}:{os.getgid()}"]
        for folder in (str(REPOSITORY), *python_folders()):
            words += ["-v", f"{folder}:{folder}:ro"]
        words += ["-v", f"{self.folder}:{self.folder}", "-e", f"HOME={self.folder}", "-w", str(self.folder)]
        return [*words, "--entrypoint", "sleep", IMAGE, "infinity"]

    def process_command(self, words: Sequence[str]) -> list[str]:
        """An `fcon` command as the hub's machine runs it."""
        if self.machine is None:
            return super().process_command(words)
        told: list[str] = [word for name in self.environment if name.startswith("FCON_") for word in ("-e", name)]
        return ["docker", "exec", *told, self.hub_machine, *fcon_command(*words)]

    def remove(self) -> None:
        """Removes its containers, and what runs in them."""
        try:
            super().remove()
        finally:
            if self.machine is not None:
                run_command(["docker", "rm", "-f", "-v", self.hub_machine])
