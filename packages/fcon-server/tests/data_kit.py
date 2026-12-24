"""What the tests of the Data pages and their services do to a ledger, imported by name (pytest's `pythonpath`).

`define_also`: another recorded definition of the ledger's dataset, as an older package version's.
`name_of`, `slice_id_of`: the dataset's full name, and its slice's id by the slice's number of day.
`mark`: a version moved to a state, as retention or a lost disk leaves it. `refuse`: a delivery
sent, every change refused. `wait`: a record waiting on the route.
"""

from dataclasses import dataclass
from secrets import token_hex
from uuid import UUID

from psycopg.types.json import Jsonb
from server_kit import DATASET_DEFINITION, Ledger

from fcon_server.data.versions import VERSION_COLUMNS, VersionRow, VersionState, move_state
from fcon_server.delivery import recording, sending
from fcon_server.store.tables import CATALOG_DEFINITION, HOLD, PACKAGE_VERSION, WAITING_RECORD
from fcon_server.store.transaction import Transaction
from fcon_server.users.rights import Caller, Role

DAY_18, DAY_19 = {"day": "2026-10-18"}, {"day": "2026-10-19"}


@dataclass(frozen=True)
class _Name:
    """An entry's name and package."""

    name: str
    package: str


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


def viewer_of(ledger: Ledger) -> Caller:
    """A viewer of the ledger's tenant."""
    return Caller(ledger.tenant, Role.VIEWER)


def operator_of(ledger: Ledger) -> Caller:
    """An operator of the ledger's tenant."""
    return Caller(ledger.tenant, Role.OPERATOR)


def name_of(ledger: Ledger, entry_id: UUID | None = None) -> str:
    """The full name of the ledger's dataset, or of another entry."""
    sql = "SELECT name, package FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
    found = ledger.run(lambda tx: tx.fetch_one(_Name, sql, {"id": entry_id or ledger.dataset_id}))
    assert found is not None
    return found.name


def define_also(ledger: Ledger, **items: object) -> None:
    """Records another version of the package, whose definition of the dataset has these items too."""
    name = name_of(ledger)

    def work(tx: Transaction) -> None:
        values = {"package": name.split(".")[0], "version": f"0.{token_hex(3)}", "checksum": "0" * 64}
        version = tx.insert(PACKAGE_VERSION, values)["id"]
        definition = Jsonb({"name": name, **DATASET_DEFINITION, **items})
        entry = {"package_version_id": version, "entry_id": ledger.dataset_id, "name": name, "definition": definition}
        tx.insert(CATALOG_DEFINITION, entry)

    ledger.run(work)


def slice_id_of(ledger: Ledger, day: str = "2026-10-18") -> UUID:
    """The id of the dataset's slice of the day."""
    sql = "SELECT id FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s AND \"values\" ->> 'day' = %(day)s"
    found = ledger.run(lambda tx: tx.fetch_one(_Id, sql, {"id": ledger.dataset_id, "day": day}))
    assert found is not None
    return found.id


def mark(ledger: Ledger, number: int, state: VersionState, day: str = "2026-10-18") -> None:
    """Moves the slice's version `number` to the state."""
    slice_id = slice_id_of(ledger, day)

    def work(tx: Transaction) -> None:
        sql = f"SELECT {VERSION_COLUMNS} FROM fcon.version WHERE tenant_id = %(tenant_id)s AND partition_id = %(id)s AND number = %(number)s"  # noqa: S608  # the module's own columns
        version = tx.fetch_one(VersionRow, sql, {"id": slice_id, "number": number})
        assert version is not None
        move_state(tx, version, state, {})

    ledger.run(work)


def refuse(ledger: Ledger, delivery_id: UUID, reason: str = "credit limit exceeded") -> None:
    """Starts the delivery, and records every change of it as refused, for the reason."""
    attempt = ledger.started(delivery_id)

    def work(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            changes = sending.block_changes(tx, attempt, block.number).changes
            answers = [recording.Answer.to(change, "refused", reason=reason) for change in changes]
            recording.block_done(tx, attempt, block.number, answers)
        recording.finish(tx, attempt)

    ledger.run(work)


def wait(ledger: Ledger, delivery_id: UUID, key: str, waits_for: str) -> None:
    """Makes the record of the delivery wait on the route."""

    def work(tx: Transaction) -> None:
        values = {"route_id": ledger.route_id, "delivery_id": delivery_id}
        hold = tx.insert(HOLD, {**values, "kind": "records", "dataset_id": ledger.dataset_id, "state": "waiting"})
        waiting = {**values, "block_number": 1, "row_index": 0, "key": key, "waits_for": waits_for, "state": "waiting"}
        more = {"approval": {"hold_id": hold["id"]}, "parent": {"parent_route_id": ledger.route_id, "parent_key": "7"}}
        tx.insert(WAITING_RECORD, waiting | more.get(waits_for, {}))

    ledger.run(work)
