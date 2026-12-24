"""A shop's flows with something in every number, for the tests of the pages under Overview, imported by name.

`declare`: records a package version declaring entries, each given with its definition. `a_shop`:
the orders and order lines of a shop, read through the connection "shop" within the budget
"shop-api", a flow sending the orders to a warehouse and to a report's folder, and a daily report
that waits for both datasets; three orders read, the warehouse refusing order 1003, the report's
delivery waiting, a day waiting for the order lines, and the budget used up with a read waiting.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from psycopg.types.json import Jsonb
from server_kit import DATASET_DEFINITION, Ledger, an_order

from fcon_server.budgets.blocks import Granted, take
from fcon_server.delivery import recording, sending
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.context import Context
from fcon_server.store.tables import BUDGET, CATALOG_DEFINITION, CATALOG_ENTRY, PACKAGE_VERSION, READINESS_PERIOD
from fcon_server.store.transaction import Store, Transaction

DAY = datetime(2026, 10, 18, tzinfo=UTC)
type Definition = Mapping[str, object]


def connector(name: str, connection: str | None = None) -> dict[str, object]:
    """A connector as a definition holds it: its class, and the connection it uses if any."""
    used = {} if connection is None else {"connection": connection}
    return {"class": name, "described": {}, "settings_schema": None, **used}


def declare(store: Store, context: Context, package: str, entries: Mapping[tuple[str, str], Definition]) -> list[UUID]:
    """Records a package version declaring the entries, by kind and full name; gives their ids in order."""
    ids: list[UUID] = []
    with store.transaction(context) as tx:
        version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})["id"]
        for (kind, name), definition in entries.items():
            of_package = {"package": package, "package_version_id": version}
            entry = tx.insert(CATALOG_ENTRY, {"kind": kind, "name": name, "is_in_code": True, **of_package})
            values = {"package_version_id": version, "entry_id": entry["id"], "name": name}
            tx.insert(CATALOG_DEFINITION, {**values, "definition": Jsonb({"name": name, **definition})})
            ids.append(UUID(str(entry["id"])))
    return ids


@dataclass(frozen=True)
class Shop:
    """The shop's entries by id, and the ledger of its route to the warehouse."""

    warehouse: Ledger
    flow_id: UUID
    report_id: UUID
    lines_id: UUID


def refuse(ledger: Ledger, delivery_id: UUID, key: str, reason: str) -> None:
    """Sends the delivery, the destination applying every record but the one of this key, which it refuses."""
    attempt = ledger.started(delivery_id)

    def send(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            changes = sending.block_changes(tx, attempt, block.number).changes
            answers = [
                recording.Answer.to(each, "refused", reason=reason)
                if each.key == key
                else recording.Answer.to(each, "applied", dest_id=f"W-{each.key}")
                for each in changes
            ]
            recording.block_done(tx, attempt, block.number, answers)
        recording.finish(tx, attempt)

    ledger.run(send)


def _entries() -> dict[tuple[str, str], Definition]:
    """What the shop's package declares."""
    orders, lines, flow = "shop.orders", "shop.order-lines", "shop.orders-to-warehouse"
    read = {**DATASET_DEFINITION, "source": connector("fcon_shop.Orders", "shop"), "budget": "shop-api"}
    ready = {
        "datasets": [{"dataset": orders, "route": None}, {"dataset": lines, "route": None}],
        "period": "day",
        "time_zone": "UTC",
        "split": None,
        "quiet": None,
    }
    sent = {"flow": flow, "dataset": orders, "write_mode": "upsert"}
    return {
        ("dataset", orders): read,
        ("dataset", lines): read,
        ("flow", flow): {"dataset": orders, "settings": {"on": "on"}},
        ("flow", "shop.daily-report"): {"dataset": orders, "settings": {"on": "on"}, "ready": ready},
        ("route", "shop.warehouse"): {
            **sent,
            "settings": {"on": "on"},
            "destination": connector("fcon_warehouse.Orders", "warehouse"),
        },
        ("route", "shop.report-folder"): {**sent, "destination": connector("fcon_files.CsvFolder")},
    }


def fill_the_budget(store: Store, context: Context, name: str, per_day: int) -> None:
    """Allows the budget so many calls a day and takes them all."""
    with store.transaction(context) as tx:
        tx.insert(BUDGET, {"name": name, "per_day": per_day})
    while isinstance(take(store, context.tenant_id, name, "high", want=per_day, cost=1), Granted):
        pass


def wait_for_the_budget(store: Store, context: Context, flow_id: UUID, budget: str) -> None:
    """Adds a run of the flow whose read waits for the budget."""
    with store.transaction(context) as tx:
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="hand", start_key="budget"))
        task_id = add_task(tx, NewTask("read", flow_id, "1.0", run_id=run_id))
        tx.execute(
            "UPDATE fcon.task SET state = 'waiting', waiting_reason = 'budget', waits_for_budget = %(budget)s"
            " WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id, "budget": budget},
        )


def a_period(store: Store, context: Context, flow_id: UUID, starts_at: datetime, **more: object) -> None:
    """Adds a day a flow waits for."""
    values = {"flow_id": flow_id, "starts_at": starts_at, "ends_at": starts_at + timedelta(days=1), "state": "waiting"}
    with store.transaction(context) as tx:
        tx.insert(READINESS_PERIOD, values | more)


def a_shop(store: Store, context: Context) -> Shop:
    """The shop's package, its orders read and sent, and what waits."""
    orders, lines, flow, report, warehouse, _folder = declare(store, context, "shop", _entries())
    ledger = Ledger(store, context, orders, warehouse)
    refuse(ledger, ledger.seal(an_order(1001), an_order(1002), an_order(1003)), "1003", "unknown product")
    a_period(store, context, report, DAY, waiting_for=Jsonb(["shop.order-lines"]))
    fill_the_budget(store, context, "shop-api", 100)
    wait_for_the_budget(store, context, flow, "shop-api")
    return Shop(ledger, flow, report, lines)
