"""The engine's three tables, as the migration makes them (engine-core design decision 4).

`fcon.run`, `fcon.task` and `fcon.task_attempt`: kinds and states as text with a `CHECK`, a
`CHECK` per kind on which references are set, and references to flows, partitions and deliveries
indexed, each with its foreign key (flows and partitions: task 1.5; deliveries: #36). Each
test writes raw rows in a transaction it rolls back, naming a flow and partitions made for it.
"""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from uuid import UUID

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb
from server_kit import a_delivery

from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

type Connection = psycopg.Connection[tuple[object, ...]]
type Insert = Callable[..., UUID]

AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)  # a second scheduled run's time
WHO = {"created_at": AT, "created_by": "system:test"}
CHANGES = {**WHO, "updated_at": AT, "updated_by": "system:test", "row_version": 1}
A_PARTITION = "a partition of the test's tenant"  # `add_task` puts a real partition's id in its place
A_DELIVERY = "a delivery of the test's tenant"  # and a real delivery's id in this one's


@pytest.fixture
def connection(database_url: str) -> Iterator[Connection]:
    with psycopg.connect(database_url) as connection:
        yield connection
        connection.rollback()


def insert(connection: Connection, table: str, values: dict[str, object]) -> None:
    connection.execute(
        sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            sql.Identifier("fcon", table),
            sql.SQL(", ").join(sql.Identifier(column) for column in values),
            sql.SQL(", ").join(sql.Placeholder(column) for column in values),
        ),
        values,
    )


@pytest.fixture
def add_run(connection: Connection, tenant: Context, flow_id: UUID) -> Insert:
    def add(**values: object) -> UUID:
        row: dict[str, object] = {
            "tenant_id": tenant.tenant_id,
            "id": new_id(),
            "flow_id": flow_id,
            "started_by": "schedule",
            "state": "queued",
            "scheduled_at": AT,
            **CHANGES,
            **values,
        }
        insert(connection, "run", row)
        return UUID(str(row["id"]))

    return add


@pytest.fixture
def add_task(
    connection: Connection,
    tenant: Context,
    add_run: Insert,
    flow_id: UUID,
    new_partition: Callable[[Context], UUID],
    store: Store,
) -> Insert:
    def add(**values: object) -> UUID:
        if values.get("partition_id") == A_PARTITION:
            values["partition_id"] = new_partition(tenant)
        if values.get("delivery_id") == A_DELIVERY:
            with store.transaction(tenant) as tx:
                values["delivery_id"] = a_delivery(tx)
        row: dict[str, object] = {
            "tenant_id": tenant.tenant_id,
            "id": new_id(),
            "kind": "plan",
            "state": "queued",
            "run_id": values.pop("run_id") if "run_id" in values else add_run(),
            "flow_id": flow_id,
            "package_version": "1.0.0",
            "priority": "normal",
            "not_before": AT,
            **CHANGES,
            **values,
        }
        insert(connection, "task", row)
        return UUID(str(row["id"]))

    return add


def test_a_task_of_an_unknown_kind_is_refused(add_task: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_task(kind="fetch")


def test_a_task_in_an_unknown_state_is_refused(add_task: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_task(state="running")


def test_a_task_of_an_unknown_priority_is_refused(add_task: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_task(priority="urgent")


@pytest.mark.parametrize(
    "references",
    [
        {"kind": "plan"},
        {"kind": "read"},
        {"kind": "read", "partition_id": A_PARTITION, "interval_at": AT},
        {"kind": "seal", "partition_id": A_PARTITION},
        {"kind": "deliver", "delivery_id": A_DELIVERY},
        {"kind": "deliver", "delivery_id": A_DELIVERY, "partition_id": A_PARTITION, "run_id": None},
    ],
    ids=repr,
)
def test_a_task_with_the_references_its_kind_takes_goes_in(add_task: Insert, references: dict[str, object]):
    add_task(**references)


@pytest.mark.parametrize(
    "references",
    [
        {"kind": "plan", "partition_id": A_PARTITION},
        {"kind": "plan", "run_id": None},
        {"kind": "read", "delivery_id": A_DELIVERY},
        {"kind": "seal"},
        {"kind": "seal", "partition_id": A_PARTITION, "interval_at": AT},
        {"kind": "deliver"},
        {"kind": "deliver", "delivery_id": A_DELIVERY, "interval_at": AT},
    ],
    ids=repr,
)
def test_a_task_with_references_its_kind_does_not_take_is_refused(add_task: Insert, references: dict[str, object]):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_task(**references)


def test_a_waiting_task_without_its_reason_is_refused(add_task: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_task(state="waiting")


def test_a_waiting_task_of_an_unknown_reason_is_refused(add_task: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_task(state="waiting", waiting_reason="tired")


def test_a_claimed_task_without_its_token_is_refused(add_task: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_task(state="claimed", lease_ends_at=AT)


def test_a_task_waiting_for_a_task_that_is_not_there_is_refused(add_task: Insert):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add_task(state="waiting", waiting_reason="predecessor", waits_for_task_id=new_id())


def test_a_task_of_a_run_that_is_not_there_is_refused(add_task: Insert):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add_task(run_id=new_id())


def test_a_run_of_a_flow_that_is_not_there_is_refused(add_run: Insert):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add_run(flow_id=new_id())


def test_a_task_of_a_flow_that_is_not_there_is_refused(add_task: Insert):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add_task(flow_id=new_id())


def test_a_task_of_a_partition_that_is_not_there_is_refused(add_task: Insert):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add_task(kind="seal", partition_id=new_id())


def test_a_run_started_in_an_unknown_way_is_refused(add_run: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_run(started_by="whim")


def test_a_run_in_an_unknown_state_is_refused(add_run: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_run(state="paused")


@pytest.mark.parametrize(
    "start",
    [
        {"started_by": "schedule", "scheduled_at": AT},
        {"started_by": "day", "scheduled_at": None, "day": AT.date(), "time_zone": "Europe/Paris"},
        {"started_by": "readiness", "scheduled_at": None, "start_key": "2026-11-30"},
        {"started_by": "hand", "scheduled_at": None, "start_key": "request-1"},
        {"started_by": "backfill", "scheduled_at": None},
    ],
    ids=repr,
)
def test_a_run_with_the_start_key_its_kind_takes_goes_in(add_run: Insert, start: dict[str, object]):
    add_run(**start)


@pytest.mark.parametrize(
    "start",
    [
        {"started_by": "schedule", "scheduled_at": None},
        {"started_by": "schedule", "start_key": "request-1"},
        {"started_by": "day", "scheduled_at": None, "day": AT.date()},
        {"started_by": "readiness", "scheduled_at": None},
        {"started_by": "hand", "start_key": "request-1"},
        {"started_by": "backfill"},
    ],
    ids=repr,
)
def test_a_run_with_a_start_key_its_kind_does_not_take_is_refused(add_run: Insert, start: dict[str, object]):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_run(**start)


def test_a_skipped_run_without_its_reason_is_refused(add_run: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_run(state="skipped")


def test_a_run_with_a_reason_that_is_not_skipped_is_refused(add_run: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_run(skip_reason="previous run still going")


def attempt(tenant: Context, task_id: UUID, **values: object) -> dict[str, object]:
    return {
        "tenant_id": tenant.tenant_id,
        "id": new_id(),
        "task_id": task_id,
        "claim_token": new_id(),
        "attempt": 1,
        "outcome": "done",
        "started_at": AT,
        "ended_at": AT,
        **WHO,
        **values,
    }


def test_an_attempt_of_a_task_goes_in(connection: Connection, tenant: Context, add_task: Insert):
    insert(connection, "task_attempt", attempt(tenant, add_task(), outcome="retried", error_class="passing"))


def test_an_attempt_with_an_unknown_outcome_is_refused(connection: Connection, tenant: Context, add_task: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(connection, "task_attempt", attempt(tenant, add_task(), outcome="lost"))


def test_an_attempt_with_an_unknown_error_class_is_refused(connection: Connection, tenant: Context, add_task: Insert):
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(connection, "task_attempt", attempt(tenant, add_task(), outcome="failed", error_class="fatal"))


def test_an_attempt_of_a_task_that_is_not_there_is_refused(connection: Connection, tenant: Context):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        insert(connection, "task_attempt", attempt(tenant, new_id()))


REFERENCES = """
    SELECT c.relname, a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
    WHERE c.relnamespace = 'fcon'::regnamespace AND c.relname IN ('run', 'task', 'task_attempt')
        AND a.attname LIKE '%%\\_id' AND a.attname NOT IN ('tenant_id', 'id') AND NOT a.attisdropped
"""
LED_BY = """
    SELECT 1 FROM pg_index i
    WHERE i.indrelid = ('fcon.' || %s)::regclass AND i.indpred IS NULL
        AND i.indkey[0] = (SELECT attnum FROM pg_attribute WHERE attrelid = i.indrelid AND attname = 'tenant_id')
        AND i.indkey[1] = (SELECT attnum FROM pg_attribute WHERE attrelid = i.indrelid AND attname = %s)
"""


def test_every_reference_has_an_index_led_by_the_tenant(connection: Connection):
    references = {(str(table), str(column)) for table, column in connection.execute(REFERENCES).fetchall()}
    indexed = {reference for reference in references if connection.execute(LED_BY, list(reference)).fetchall()}

    assert (
        indexed
        == references
        == {
            ("run", "flow_id"),
            ("task", "run_id"),
            ("task", "flow_id"),
            ("task", "partition_id"),
            ("task", "delivery_id"),
            ("task", "waits_for_task_id"),
            ("task_attempt", "task_id"),
        }
    )


# -- runs of one slice (issue 94, design decision 3) ---------------------------------------------------


def test_two_slices_scheduled_at_one_time_each_get_a_run(add_run: Insert):
    add_run(slice=Jsonb({"store": "store-01"}))
    add_run(slice=Jsonb({"store": "store-02"}))


def test_one_slice_scheduled_twice_at_one_time_is_refused(add_run: Insert):
    add_run(slice=Jsonb({"store": "store-01"}))

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_run(slice=Jsonb({"store": "store-01"}))


def test_a_flow_scheduled_twice_at_one_time_without_a_slice_is_refused(add_run: Insert):
    add_run()

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_run()


# -- one open seal task of each kind per slice (newest-version-wins, design decision 5) --------------------


def test_a_slice_holds_a_queued_event_seal_beside_a_queued_comparison_seal(
    add_task: Insert, add_run: Insert, new_partition: Callable[[Context], UUID], tenant: Context
):
    partition_id = new_partition(tenant)
    add_task(kind="seal", partition_id=partition_id)

    add_task(kind="seal", partition_id=partition_id, is_hosted=True, run_id=add_run(scheduled_at=LATER))


def test_a_slice_holds_one_queued_event_seal_at_a_time(
    add_task: Insert, add_run: Insert, new_partition: Callable[[Context], UUID], tenant: Context
):
    partition_id = new_partition(tenant)
    add_task(kind="seal", partition_id=partition_id, is_hosted=True)

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_task(kind="seal", partition_id=partition_id, is_hosted=True, run_id=add_run(scheduled_at=LATER))


# -- a comparison beside the poll (several-triggers, design decision 2; ADR 0061 point 3) --------------


def test_a_comparison_scheduled_at_a_polls_time_gets_a_run_of_its_own(add_run: Insert):
    add_run()

    add_run(is_comparison=True)


def test_a_comparison_scheduled_twice_at_one_time_is_refused(add_run: Insert):
    add_run(is_comparison=True)

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_run(is_comparison=True)


def test_a_slice_holds_a_queued_comparison_seal_beside_a_queued_poll_seal(
    add_task: Insert, add_run: Insert, new_partition: Callable[[Context], UUID], tenant: Context
):
    partition_id = new_partition(tenant)
    add_task(kind="seal", partition_id=partition_id)

    add_task(kind="seal", partition_id=partition_id, trigger="comparison", run_id=add_run(scheduled_at=LATER))


def test_a_slice_holds_one_queued_comparison_seal_at_a_time(
    add_task: Insert, add_run: Insert, new_partition: Callable[[Context], UUID], tenant: Context
):
    partition_id = new_partition(tenant)
    add_task(kind="seal", partition_id=partition_id, trigger="comparison")

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_task(kind="seal", partition_id=partition_id, trigger="comparison", run_id=add_run(scheduled_at=LATER))
