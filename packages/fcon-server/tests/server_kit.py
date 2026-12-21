"""Rows the server's tests make, imported by name (pytest's `pythonpath`).

`a_delivery`: a waiting delivery of a route, dataset and slice of its own, for a deliver task to
name now that a task's delivery is a foreign key (delivery-ledger).
`a_catalog`: a dataset by day of its own, its flow and the flow's routes, recorded in a package version of their own.
`a_pushed_catalog`: a dataset fed by events, of its own, and the flows reading it (events-and-readiness).
`Ledger`: one route of such a dataset, with what the ledger's tests do to it: seal records, start
a delivery, apply it whole, move it, read it.
`ScriptedHost`: a package host that sends frames written ahead, for a session's tests of a host
that breaks the rules.
`BudgetService`: the budget service as one task's calls use it, answering each take as it is told.
"""

import io
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import IO
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_sdk.boundary.frames import Frame, read_frame, write_frame
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.core.partitions import Field, Scheme, Values
from fcon_server.budgets import Block, Granted, MustWait, NeverFits
from fcon_server.data.reading import ReadSettings, start_read
from fcon_server.data.versions import Dataset
from fcon_server.delivery import ledger, order, recording, sending
from fcon_server.delivery.order import BeingDelivered, Paused, Started, WaitingBehind
from fcon_server.hosting.process import Crash, StopReason, crash_of
from fcon_server.store.context import Context
from fcon_server.store.tables import CATALOG_DEFINITION, CATALOG_ENTRY, DELIVERY, PACKAGE_VERSION, PARTITION
from fcon_server.store.transaction import Store, Transaction

BY_DAY = Scheme((Field("day", "day", "ordered_at"),))
DATASET_DEFINITION = {"key": "order_id", "partition": [vars(field) for field in BY_DAY.fields], "time_zone": "UTC"}


def a_delivery(tx: Transaction) -> UUID:
    """Adds a package declaring a dataset and a route, a slice of the dataset and a starting delivery; gives its id."""
    package = f"shop-{secrets.token_hex(3)}"
    version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})
    dataset, route = (
        tx.insert(
            CATALOG_ENTRY,
            {
                "kind": kind,
                "name": f"{package}.{kind}",
                "package": package,
                "package_version_id": version["id"],
                "is_in_code": True,
            },
        )["id"]
        for kind in ("dataset", "route")
    )
    partition = tx.insert(PARTITION, {"dataset_id": dataset, "values": Jsonb({}), "values_key": "{}"})
    delivery = tx.insert(
        DELIVERY,
        {
            "route_id": route,
            "dataset_id": dataset,
            "partition_id": partition["id"],
            "commit_number": 1,
            "kind": "starting",
            "content": "state",
            "state": "waiting",
        },
    )
    return UUID(str(delivery["id"]))


def _entry(tx: Transaction, kind: str, name: str, version: object, definition: object) -> UUID:
    """Adds one catalog entry of the version's package and its definition in that version; gives the entry's id."""
    entry = tx.insert(
        CATALOG_ENTRY,
        {"kind": kind, "name": name, "package": name.split(".")[0], "package_version_id": version, "is_in_code": True},
    )
    values = {"package_version_id": version, "entry_id": entry["id"], "name": name, "definition": Jsonb(definition)}
    tx.insert(CATALOG_DEFINITION, values)
    return UUID(str(entry["id"]))


def a_catalog(
    store: Store, context: Context, routes: Mapping[str, Mapping[str, object]]
) -> tuple[UUID, dict[str, UUID]]:
    """Records a package version declaring the dataset `<package>.orders`, by day, and its flow's routes.

    The flow is `<package>.orders-copy`. Each route is given as its name and its definition's own
    items. Gives the dataset's id and the routes'.
    """
    package = f"shop-{secrets.token_hex(3)}"
    dataset = f"{package}.orders"
    flow = f"{package}.orders-copy"
    with store.transaction(context) as tx:
        version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})["id"]
        dataset_id = _entry(tx, "dataset", dataset, version, {"name": dataset, **DATASET_DEFINITION})
        route_names = [f"{package}.{name}" for name in routes]
        _entry(tx, "flow", flow, version, {"name": flow, "dataset": dataset, "routes": route_names, "settings": {}})
        route_ids = {
            name: _entry(
                tx,
                "route",
                f"{package}.{name}",
                version,
                {"name": f"{package}.{name}", "flow": flow, "dataset": dataset, "write_mode": "upsert", **items},
            )
            for name, items in routes.items()
        }
    return dataset_id, route_ids


@dataclass(frozen=True)
class PushedCatalog:
    """A dataset fed by events, by its full name and id, its flows' ids by local name, and its source's connection."""

    dataset: str
    dataset_id: UUID
    flows: dict[str, UUID]
    connection: str


def a_pushed_catalog(
    store: Store,
    context: Context,
    *,
    event_kind: str = "full",
    buckets: int = 4,
    flows: tuple[str, ...] = ("orders-copy",),
    webhook: str | None = None,
) -> PushedCatalog:
    """Records a package version declaring the dataset `<package>.order-events`, fed by events, and flows reading it.

    The dataset is keyed by `order_id` and split into `buckets` of its key's hash; its events are
    `event_kind` (full or trigger). With a `webhook` secret, signed `hmac-sha256`, its source reads
    through the connection `<package>-orders`, which `PushedCatalog.connection` names. Every flow is
    switched off, as the product's default is.
    """
    package = f"shop-{secrets.token_hex(3)}"
    dataset = f"{package}.order-events"
    connection = f"{package}-orders"
    source: dict[str, object] = {
        "class": "shop.Orders",
        "described": {},
        "settings_schema": None,
        "connection": connection,
    }
    signed = {} if webhook is None else {"secret": webhook, "signature": "hmac-sha256"}
    definition: dict[str, object] = {
        "name": dataset,
        "key": "order_id",
        "partition": [{"name": "bucket", "kind": "bucket", "source": "", "buckets": buckets}],
        "time_zone": "UTC",
        "change": {"kind": "events", **signed},
        "event_kind": event_kind,
    }
    if webhook is not None:
        definition["source"] = source
    with store.transaction(context) as tx:
        version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})["id"]
        dataset_id = _entry(tx, "dataset", dataset, version, definition)
        flow_ids = {
            name: _entry(
                tx,
                "flow",
                f"{package}.{name}",
                version,
                {"name": f"{package}.{name}", "dataset": dataset, "settings": {}},
            )
            for name in flows
        }
    return PushedCatalog(dataset, dataset_id, flow_ids, connection)


def an_order(order_id: int, day: str = "2026-10-18", amount: str = "10.00") -> dict[str, object]:
    """An order of the day `day`."""
    return {"order_id": order_id, "ordered_at": f"{day}T09:30:00+00:00", "amount": amount}


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


@dataclass
class Ledger:
    """A route of a dataset by day of its own, and what the ledger's tests do to it."""

    store: Store
    tenant: Context
    dataset_id: UUID
    route_id: UUID

    @property
    def dataset(self) -> Dataset:
        """The dataset as a read knows it."""
        return Dataset(self.dataset_id, "order_id", BY_DAY)

    def read_in(self, *records: dict[str, object], slices: list[Values] | None = None, block_size: int = 1000) -> None:
        """Reads and seals the records into the dataset, `block_size` to a records block."""
        read = start_read(self.store, self.tenant, self.dataset, slices, ReadSettings(block_size=block_size))
        read.add(list(records))
        read.seal()

    def seal(self, *records: dict[str, object], slices: list[Values] | None = None, block_size: int = 1000) -> UUID:
        """Reads and seals the records, as `read_in`; gives the id of the route's newest delivery."""
        self.read_in(*records, slices=slices, block_size=block_size)
        return self.deliveries()[-1]

    def deliveries(self) -> list[UUID]:
        """The route's deliveries, by commit then id."""
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_all(
                _Id,
                "SELECT id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s"
                " ORDER BY commit_number, id",
                {"route_id": self.route_id},
            )
        return [row.id for row in found]

    def start(self, delivery_id: UUID) -> Started | WaitingBehind | Paused | BeingDelivered:
        """Starts the delivery in a transaction of its own."""
        with self.store.transaction(self.tenant) as tx:
            return order.start(tx, delivery_id)

    def started(self, delivery_id: UUID) -> Started:
        """Starts the delivery, which must start."""
        answer = self.start(delivery_id)
        assert isinstance(answer, Started), answer
        return answer

    def move(self, delivery_id: UUID, *states: ledger.DeliveryState) -> None:
        """Moves the delivery through `states`, one transaction each."""
        for state in states:
            with self.store.transaction(self.tenant) as tx:
                ledger.move(tx, ledger.read(tx, delivery_id), state)

    def read(self, delivery_id: UUID) -> ledger.Delivery:
        """The delivery's row as it is now."""
        with self.store.transaction(self.tenant) as tx:
            return ledger.read(tx, delivery_id)

    def apply(self, delivery_id: UUID) -> Started:
        """Starts the delivery, sends every block as applied, and finishes it; gives its attempt."""
        attempt = self.started(delivery_id)

        def send(tx: Transaction) -> None:
            for block in sending.blocks_to_send(tx, attempt):
                changes = sending.block_changes(tx, attempt, block.number).changes
                answers = [recording.Answer.to(change, "applied", dest_id=f"W-{change.key}") for change in changes]
                recording.block_done(tx, attempt, block.number, answers)
            recording.finish(tx, attempt)

        self.run(send)
        return attempt

    def run[T](self, work: Callable[[Transaction], T]) -> T:
        """Runs `work` in a transaction of the tenant's own and gives what it gives."""
        with self.store.transaction(self.tenant) as tx:
            return work(tx)


class ScriptedHost:
    """A host that sends frames written ahead, whatever it is told, and keeps what the supervisor sent it."""

    def __init__(self, *frames: tuple[dict[str, object], bytes], broken: bool = False) -> None:
        self.incoming: IO[bytes] = io.BytesIO()
        for header, body in frames:
            write_frame(self.incoming, header, body)
        self.incoming.seek(0)
        self.outgoing: IO[bytes] = _BrokenPipe() if broken else io.BytesIO()
        self.redactor = Redactor()
        self.stopped_for: StopReason | None = None

    def stop(self, why: StopReason) -> None:
        """Remembers why it was stopped."""
        self.stopped_for = why

    def ended(self, timeout_s: float = 10.0) -> Crash:
        """Its end: exited with status 1, or stopped as it was told."""
        return crash_of(1, self.stopped_for)

    def told(self) -> list[Frame]:
        """The frames the supervisor sent it."""
        self.outgoing.seek(0)
        return list(iter(lambda: read_frame(self.outgoing), None))


class _BrokenPipe(io.BytesIO):
    """A pipe whose reader has gone."""

    def write(self, data: object) -> int:  # pyright: ignore[reportIncompatibleMethodOverride]  # refuses everything
        raise BrokenPipeError


@dataclass
class BudgetService:
    """The budget service as one task's calls use it (`hosting.calls.Budgets`): each take answered as told, each ask kept."""

    takes: list[Granted | MustWait | NeverFits] = field(default_factory=list[Granted | MustWait | NeverFits])
    refused_estimate: NeverFits | None = None
    budget: str = "shop-api"
    taken: list[tuple[int, int]] = field(default_factory=list[tuple[int, int]])
    given_back: list[tuple[Block, int]] = field(default_factory=list[tuple[Block, int]])
    estimates: list[int] = field(default_factory=list[int])

    def take(self, want: int, cost: int) -> Granted | MustWait | NeverFits:
        """The next answer it was told to give; keeps what was asked."""
        self.taken.append((want, cost))
        return self.takes.pop(0)

    def give_back(self, block: Block, unused: int) -> None:
        """Keeps what was given back."""
        self.given_back.append((block, unused))

    def estimate_fits(self, estimate: int) -> NeverFits | None:
        """The refusal it was told to give, None when told none; keeps the estimate."""
        self.estimates.append(estimate)
        return self.refused_estimate
