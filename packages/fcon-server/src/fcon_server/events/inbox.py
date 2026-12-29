"""Storing pushed events: the one way into the inbox (events-and-readiness, design decisions 1 and 2; ADR 0038).

`store_events` checks each event at the edge, takes each event id once per dataset (a repeat is
counted on its taken id, convention 13's `ON CONFLICT DO NOTHING`), keeps each event taken in
`fcon.inbox_event`, waiting in its key's slice (the dataset's whole slice when the key alone can't
say it, #207), and makes sure each slice that got one has its
hosted seal task, in the flow's day's run, starting `SEAL_EVERY` after the database's clock, or at
once when `SEAL_AT` events of the slice wait. All in the caller's one short transaction. The rows
are the engine's own work, written set-based without an audit record (ADR 0030). Called by issue
58's receiver, by `fcon data push`, and by a sync by id, whose events name it and whose slices'
seal tasks are manual work, started now (ADR 0060). Its log line names counts, never a key or a payload.
"""

import logging
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from fcon_sdk.boundary.columns import refuse_hub_names
from fcon_sdk.core.exact_json import exact_json
from fcon_sdk.core.keys import record_key
from fcon_sdk.core.partitions import Field, Scheme, Values, slice_of_key, values_key
from fcon_server.catalog.known_settings import Kind, setting_named
from fcon_server.connections.named import connection_of, webhook_secret, webhook_signature
from fcon_server.data.partitions import ensure_partition
from fcon_server.data.versions import AskAgainRefusedError
from fcon_server.engine import ENGINE
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_seal_task
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Transaction

logger = logging.getLogger("fcon.events")

SEAL_EVERY = timedelta(seconds=2)  # a few seconds of events seal together (#31 round 1, "fewer event versions")
SEAL_AT = 500  # this many events of a slice waiting seal at once (design decision 2)
LONGEST_ID = 200  # characters in an event id (design decision 2)
LONGEST_KEY = 200  # characters in a record's key
LARGEST_PAYLOAD = 256 * 1024  # bytes of a payload's JSON

type EventKind = Literal["full", "trigger"]


@dataclass(frozen=True)
class Event:
    """One event as a source sends it: its id, and either the record (a full event) or the key it names (a trigger).

    A full event may say the record was deleted (`is_deleted`). To a dataset whose source fetches,
    any event is kept by its key alone, its own or its record's. `sequence` is the source's own
    number, when it numbers its events; the rest is the CloudEvents-style envelope, kept apart from
    the record.
    """

    event_id: str
    record: Mapping[str, object] | None = None
    key: str | None = None
    sequence: int | None = None
    time: datetime | None = None
    source: str | None = None
    type: str | None = None
    subject: str | None = None
    correlation_id: str | None = None
    is_deleted: bool = False


@dataclass(frozen=True)
class PushedDataset:
    """A dataset fed by events, as storing its events needs it: its id, full name, key field, scheme and event kind.

    A dataset that takes webhooks also has its secret's name, its signature scheme and its source's
    connection, the secret's home; one that takes none has None for each (webhooks decision 3).
    """

    id: UUID
    name: str
    key_field: str
    scheme: Scheme
    event_kind: EventKind
    webhook_secret: str | None = None
    signature: str | None = None
    connection: str | None = None
    is_in_code: bool = True  # false once a package version without it was recorded: it takes no webhook


@dataclass(frozen=True)
class StoredCounts:
    """What one call stored: how many events were taken, and how many were repeats of an id already taken."""

    taken: int
    repeated: int


class NotPushedError(Exception):
    """The dataset is not fed by events, so it takes none."""

    def __init__(self, name: str) -> None:
        super().__init__(f"the dataset {name} is not fed by events")
        self.name = name


class EventRefusedError(ValueError):
    """An event broke a rule at the edge: `number` is its place in the call, from 1; nothing of the call is stored."""

    def __init__(self, number: int, reason: str) -> None:
        super().__init__(f"event {number}: {reason}")
        self.number = number
        self.reason = reason


@dataclass(frozen=True)
class _Definition:
    """A dataset's id, its current definition in the catalog, and whether the code still declares it."""

    id: UUID
    definition: dict[str, Any]
    is_in_code: bool


_DATASET = """
    SELECT e.id, d.definition, e.is_in_code FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.kind = 'dataset' AND e.name = %(name)s
"""


def pushed_dataset(tx: Transaction, name: str) -> PushedDataset:
    """The catalog's dataset of the full name `name`, fed by events.

    A polled dataset whose webhooks or comparison take events by key is one too (#207 decision 1):
    its webhook's secret and signature are its `pushes`'.

    Raises `LookupError` when the catalog has no such dataset, `NotPushedError` when it is not fed by events.
    """
    found = tx.fetch_one(_Definition, _DATASET, {"name": name})
    if found is None:
        raise LookupError(f"no dataset {name} in the catalog")
    definition = found.definition
    kind = definition.get("event_kind")
    if kind not in ("full", "trigger"):
        raise NotPushedError(name)
    # Any: each a Field's own attributes, as the catalog wrote them
    fields = cast(list[dict[str, Any]], definition.get("partition", []))
    scheme = Scheme(tuple(Field(**each) for each in fields), str(definition.get("time_zone", "UTC")))
    return PushedDataset(
        found.id,
        name,
        str(definition["key"]),
        scheme,
        kind,
        webhook_secret=webhook_secret(definition),
        signature=webhook_signature(definition),
        connection=connection_of(definition),
        is_in_code=found.is_in_code,
    )


# -- checked at the edge ------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Accepted:
    """An event that passed the edge's checks: its number in the call, key, payload's JSON and slice."""

    number: int
    event: Event
    key: str
    payload: str | None
    values: Values


def _key_of(dataset: PushedDataset, record: Mapping[str, object]) -> str:
    """A record's key, from the dataset's key field; raises `ValueError` for a broken rule."""
    key = record_key(record, dataset.key_field)
    if type(record[dataset.key_field]) not in (str, int):  # else the database may spell it otherwise (A14)
        raise ValueError(f"a record's {dataset.key_field}, the dataset's key, is a text or a whole number")
    return key


def _full_key(dataset: PushedDataset, event: Event) -> tuple[str, str]:
    """A full event's key, from its record's key field, and its payload's JSON; raises `ValueError` for a broken rule."""
    if event.record is None:
        raise ValueError("a full event needs its record")
    if event.key is not None:
        raise ValueError("a full event's key is its record's key field: give the record only")
    key = _key_of(dataset, event.record)
    refuse_hub_names(list(event.record))  # the crossing to the host refuses them, so the event never could seal
    try:
        payload = exact_json(event.record)  # decimals as the numbers they spell, never floats (owner, 18-Dec-2026)
    except TypeError, ValueError:
        raise ValueError("the record is not JSON") from None
    if len(payload.encode()) > LARGEST_PAYLOAD:
        raise ValueError(f"the record is larger than {LARGEST_PAYLOAD // 1024} KiB of JSON")
    return key, payload


def _trigger_key(dataset: PushedDataset, event: Event) -> str:
    """The key of an event to a dataset whose source fetches: its own, else its record's; raises `ValueError` for a broken rule.

    Whatever else came, a record or a delete, is dropped: the source is asked for the record as it
    is now (the owner, 26-Dec-2026).
    """
    record = event.record or {}
    from_record = None if record.get(dataset.key_field) is None else _key_of(dataset, record)
    if event.key is not None and from_record is not None and event.key != from_record:
        raise ValueError(f"the event's key is not its record's {dataset.key_field}: give one, or the same in both")
    key = event.key if event.key is not None else from_record
    if key is None:
        raise ValueError(
            f"an event names the record to fetch: give its key, or the record with its {dataset.key_field}"
        )
    return key


def _accepted(dataset: PushedDataset, number: int, event: Event) -> _Accepted:
    """The event once checked at the edge; raises `EventRefusedError` naming its number and the rule it broke."""
    try:
        if not 1 <= len(event.event_id) <= LONGEST_ID:
            raise ValueError(f"an event id is 1 to {LONGEST_ID} characters")
        if dataset.event_kind == "full":
            key, payload = _full_key(dataset, event)
        else:
            key, payload = _trigger_key(dataset, event), None
            event = replace(event, record=None, key=key, is_deleted=False)  # never stored nor logged
        if not 1 <= len(key) <= LONGEST_KEY:
            raise ValueError(f"a key is 1 to {LONGEST_KEY} characters")
        _refuse_unstorable(event, key, payload)
    except ValueError as err:
        raise EventRefusedError(number, str(err)) from None
    return _Accepted(number, event, key, payload, slice_of_key(dataset.scheme, key))


_NUL_IN_JSON = re.compile(r"(?<!\\)(?:\\\\)*\\u0000")  # an escaped NUL, not a backslash spelt before "u0000"


def _refuse_unstorable(event: Event, key: str, payload: str | None) -> None:
    """Raises `ValueError` for what the database cannot keep: a number beyond 64 bits, a NUL in any text (adversarial A15)."""
    if event.sequence is not None and not -(2**63) <= event.sequence < 2**63:
        raise ValueError("an event's sequence is a whole number within 64 bits")
    texts = (event.event_id, key, event.source, event.type, event.subject, event.correlation_id)
    if any("\x00" in each for each in texts if each is not None) or _NUL_IN_JSON.search(payload or ""):
        raise ValueError("an event holds a NUL character, which the hub cannot keep")


# -- storing --------------------------------------------------------------------------------------------

# The call's events, copied in with the context's tenant (ADR 0022); kept for the transaction, and
# emptied first, so a second call in the same transaction starts clean.
_ARRIVALS = """
    CREATE TEMPORARY TABLE IF NOT EXISTS inbox_arrival (
        tenant_id text NOT NULL, number integer NOT NULL, id uuid NOT NULL, event_id text COLLATE pg_c_utf8 NOT NULL,
        partition_id uuid NOT NULL, key text COLLATE pg_c_utf8 NOT NULL, sequence bigint, payload text,
        is_deleted boolean NOT NULL, source text, type text, event_time timestamptz, subject text, correlation_id text
    ) ON COMMIT DROP
"""
_ARRIVAL_COLUMNS = (
    "number",
    "id",
    "event_id",
    "partition_id",
    "key",
    "sequence",
    "payload",
    "is_deleted",
    "source",
    "type",
    "event_time",
    "subject",
    "correlation_id",
)

# Each id taken once (decision 1), in id order so two calls never wait on each other crosswise.
_TAKE_IDS = """
    INSERT INTO fcon.inbox_event_id
        (tenant_id, dataset_id, event_id, created_at, created_by, updated_at, updated_by, row_version)
    SELECT a.tenant_id, %(dataset_id)s, a.event_id, %(stamped_at)s, %(stamped_by)s, %(stamped_at)s, %(stamped_by)s, 1
    FROM pg_temp.inbox_arrival a WHERE a.tenant_id = %(tenant_id)s
    GROUP BY a.tenant_id, a.event_id
    ORDER BY a.event_id
    ON CONFLICT DO NOTHING
    RETURNING event_id
"""

_KEEP_EVENTS = """
    INSERT INTO fcon.inbox_event (
        tenant_id, id, created_at, created_by, updated_at, updated_by, row_version, dataset_id, partition_id, kind,
        key, sequence, payload, is_deleted, event_id, source, type, event_time, subject, correlation_id, state,
        sync_request_id
    )
    SELECT a.tenant_id, a.id, %(stamped_at)s, %(stamped_by)s, %(stamped_at)s, %(stamped_by)s, 1, %(dataset_id)s,
        a.partition_id, %(kind)s, a.key, a.sequence, a.payload::jsonb, a.is_deleted, a.event_id, a.source, a.type,
        a.event_time, a.subject, a.correlation_id, 'waiting', %(sync_request_id)s::uuid
    FROM pg_temp.inbox_arrival a WHERE a.tenant_id = %(tenant_id)s AND a.number = ANY(%(numbers)s)
"""

_COUNT_REPEATS = """
    UPDATE fcon.inbox_event_id AS taken
    SET repeats = taken.repeats + r.repeats, updated_at = %(stamped_at)s, updated_by = %(stamped_by)s,
        row_version = taken.row_version + 1
    FROM unnest(%(event_ids)s::text[], %(repeats)s::integer[]) AS r (event_id, repeats)
    WHERE taken.tenant_id = %(tenant_id)s AND taken.dataset_id = %(dataset_id)s AND taken.event_id = r.event_id
"""


@dataclass(frozen=True)
class _EventId:
    """An event id, as taking it gives it back."""

    event_id: str


def store_events(
    tx: Transaction, dataset: PushedDataset, events: Sequence[Event], sync_request_id: UUID | None = None
) -> StoredCounts:
    """Keeps each event not taken before, waiting in its key's slice, and makes sure each such slice has its seal task.

    Every event is checked first: one that breaks a rule raises `EventRefusedError` and nothing of
    the call is stored. An event whose id the dataset already took, in an earlier call or earlier
    in this one, is counted as a repeat on that id and stored no more. The events of a sync by id
    name it (`sync_request_id`): their slices' seal tasks are manual work, started now (ADR 0060).
    """
    accepted = [_accepted(dataset, number, event) for number, event in enumerate(events, start=1)]
    partitions = _partitions(tx, dataset, accepted)
    _copy_arrivals(tx, accepted, partitions)
    stamp = tx.stamp()
    taken_ids = {row.event_id for row in tx.fetch_all(_EventId, _TAKE_IDS, {"dataset_id": dataset.id, **stamp})}
    taken, repeats = _taken(accepted, taken_ids)
    numbers = [each.number for each in taken]
    params = {
        "dataset_id": dataset.id,
        "kind": dataset.event_kind,
        "numbers": numbers,
        "sync_request_id": sync_request_id,
    }
    tx.execute(_KEEP_EVENTS, params | stamp)
    if repeats:
        ids, counts = list(repeats), list(repeats.values())
        tx.execute(_COUNT_REPEATS, {"dataset_id": dataset.id, "event_ids": ids, "repeats": counts, **stamp})
    ensure_seal_tasks(tx, dataset, sorted({partitions[values_key(each.values)] for each in taken}))
    counts = StoredCounts(taken=len(taken), repeated=sum(repeats.values()))
    logger.info(
        "events of dataset %s of tenant %s: %d taken, %d repeated",
        dataset.id,
        tx.tenant_id,
        counts.taken,
        counts.repeated,
    )
    return counts


def _partitions(tx: Transaction, dataset: PushedDataset, accepted: Sequence[_Accepted]) -> dict[str, UUID]:
    """The slice of each of the events' values, made the first time it is seen, by the values' spelling, in that order."""
    distinct = {values_key(each.values): each.values for each in accepted}
    return {key: ensure_partition(tx, dataset.id, dataset.scheme, distinct[key]).id for key in sorted(distinct)}


def _copy_arrivals(tx: Transaction, accepted: Sequence[_Accepted], partitions: Mapping[str, UUID]) -> None:
    """Copies the call's checked events into the temporary `inbox_arrival`, each with an id of its own."""
    tx.execute(_ARRIVALS)
    tx.execute("TRUNCATE pg_temp.inbox_arrival")
    tx.copy_rows("inbox_arrival", _ARRIVAL_COLUMNS, (_arrival_row(each, partitions) for each in accepted))


def _arrival_row(each: _Accepted, partitions: Mapping[str, UUID]) -> tuple[object, ...]:
    """One checked event as a row of `inbox_arrival`, in `_ARRIVAL_COLUMNS`' order."""
    event = each.event
    return (
        each.number,
        new_id(),
        event.event_id,
        partitions[values_key(each.values)],
        each.key,
        event.sequence,
        each.payload,
        event.is_deleted,
        event.source,
        event.type,
        event.time,
        event.subject,
        event.correlation_id,
    )


def _taken(accepted: Sequence[_Accepted], taken_ids: set[str]) -> tuple[list[_Accepted], Counter[str]]:
    """The events taken now, the first of each id just taken, and how many repeats of each id the call holds.

    Uses up `taken_ids`, the ids just taken.
    """
    taken: list[_Accepted] = []
    repeats: Counter[str] = Counter()
    for each in accepted:
        event_id = each.event.event_id
        if event_id in taken_ids:
            taken.append(each)
            taken_ids.discard(event_id)  # in place: a copy per event would make a large call quadratic
        else:
            repeats[event_id] += 1
    return taken, repeats


# -- the hub's own questions ------------------------------------------------------------------------------

# A trigger event naming each record a seal was not sure of (newest-version-wins, decision 4): stored
# as any event, waiting in its slice, even when one of the key waits already; it locks no event.
_ASK_AGAIN = """
    INSERT INTO fcon.inbox_event (
        tenant_id, id, created_at, created_by, updated_at, updated_by, row_version, dataset_id, partition_id, kind,
        key, event_id, state
    )
    SELECT asked.tenant_id, asked.id, %(stamped_at)s, %(stamped_by)s, %(stamped_at)s, %(stamped_by)s, 1,
        %(dataset_id)s, asked.partition_id, 'trigger', asked.key, 'fcon-asked-' || asked.id, 'waiting'
    FROM (
        SELECT %(tenant_id)s::text AS tenant_id, id, partition_id, key
        FROM unnest(%(ids)s::uuid[], %(partition_ids)s::uuid[], %(keys)s::text[]) AS each (id, partition_id, key)
    ) AS asked
    WHERE asked.tenant_id = %(tenant_id)s
"""


def ask_again(tx: Transaction, dataset_name: str, unsure: Sequence[str]) -> tuple[PushedDataset, list[UUID]] | None:
    """Stores a trigger event for each key a seal was not sure of, in the seal's transaction; gives the slices they wait in.

    Each waits in its key's slice, or the dataset's whole slice when the key alone can't say it,
    wherever its record was held: the inbox's one rule (#207 decision 4). Only a dataset whose
    definition in force fetches by key asks again: gives it then, with those slices, for their seal
    tasks to be added in the next transaction (an event seal locks its run before its slice, so
    adding them here, under the slice's lock, could lock both out). None, storing nothing, for any
    other pushed dataset, or when nothing was unsure: the copies are left out, as its events carry
    their records. Raises `AskAgainRefusedError` for a polled dataset, whose position the seal
    would move past them: a deployment took its webhooks and comparison away meanwhile.
    """
    found = tx.fetch_one(_Definition, _DATASET, {"name": dataset_name})
    if not unsure or found is None:
        return None
    if found.definition.get("event_kind") != "trigger":
        change = cast(dict[str, Any] | None, found.definition.get("change")) or {}
        if change.get("kind") != "events":
            raise AskAgainRefusedError(dataset_name)
        return None
    dataset = pushed_dataset(tx, dataset_name)
    distinct = {values_key(values): values for values in (slice_of_key(dataset.scheme, key) for key in unsure)}
    slices = {spelt: ensure_partition(tx, dataset.id, dataset.scheme, distinct[spelt]).id for spelt in sorted(distinct)}
    partition_ids = [slices[values_key(slice_of_key(dataset.scheme, key))] for key in unsure]
    params = {"ids": [new_id() for _ in unsure], "partition_ids": partition_ids, "keys": list(unsure)}
    tx.execute(_ASK_AGAIN, {"dataset_id": found.id, **params, **tx.stamp()})
    logger.info("dataset %s of tenant %s: %d records asked for again", found.id, tx.tenant_id, len(unsure))
    return dataset, sorted(set(partition_ids))


# -- the seal tasks ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Flow:
    """A flow reading the dataset: its id, its package version, and its settings chosen, the operator's over the code's."""

    id: UUID
    package_version: str
    chosen: dict[str, str]

    def setting(self, name: str) -> str:
        """The value in force of the flow's setting `name`."""
        return self.chosen.get(name, setting_named(Kind.FLOW, name).default)


# The flows in the code reading the dataset, by name, with their chosen settings.
_FLOWS = """
    SELECT flow.id, version.version AS package_version,
        coalesce(code.definition -> 'settings', '{}'::jsonb) || coalesce(operator.chosen, '{}'::jsonb) AS chosen
    FROM fcon.catalog_entry AS flow
    JOIN fcon.package_version AS version
        ON version.tenant_id = flow.tenant_id AND version.id = flow.package_version_id
    JOIN fcon.catalog_definition AS code
        ON code.tenant_id = flow.tenant_id AND code.package_version_id = flow.package_version_id
            AND code.entry_id = flow.id
    LEFT JOIN LATERAL (
        SELECT jsonb_object_agg(setting.setting, setting.value) AS chosen
        FROM fcon.operator_setting AS setting
        WHERE setting.tenant_id = %(tenant_id)s AND setting.entry_id = flow.id AND setting.value IS NOT NULL
    ) AS operator ON true
    WHERE flow.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s AND code.tenant_id = %(tenant_id)s
        AND flow.kind = 'flow' AND flow.is_in_code AND code.definition ->> 'dataset' = %(dataset)s
    ORDER BY flow.name
"""

_DAYS_RUN = """
    SELECT id FROM fcon.run
    WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s AND started_by = 'day' AND day = %(day)s
"""

# The slice's queued seal task starts no later than `delay` from now, as new events came; and now
# once `SEAL_AT` events of the slice wait that a seal may claim (design decision 2): events waiting
# out a failed fetch, held by a seal, or behind an earlier-stored one of their key waiting a try where
# the dataset can't fetch (the claim's rule, adversarial I2), do not count. A task with an attempt already ended waits
# out the engine's retry wait, which new events never shorten (adversarial G1).
_START_SOONER = """
    UPDATE fcon.task
    SET not_before = statement_timestamp() + %(delay)s, updated_at = %(now)s,
        updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'queued'
        AND not_before > statement_timestamp() + %(delay)s
        AND NOT EXISTS (
            SELECT FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s
        )
"""
_START_NOW = """
    UPDATE fcon.task
    SET not_before = statement_timestamp(), updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'queued' AND not_before > statement_timestamp()
        AND (
            SELECT count(*) FROM (
                SELECT FROM fcon.inbox_event AS event
                WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'waiting'
                    AND (not_before IS NULL OR not_before <= statement_timestamp())
                    AND (event_claim_token IS NULL OR claim_expires_at < statement_timestamp())
                    AND NOT EXISTS (
                        SELECT FROM fcon.inbox_event AS earlier
                        WHERE earlier.tenant_id = %(tenant_id)s AND earlier.partition_id = %(partition_id)s
                            AND earlier.state = 'waiting' AND earlier.key = event.key AND NOT %(fetches)s
                            AND earlier.not_before > statement_timestamp()
                            AND (earlier.created_at, earlier.id) < (event.created_at, event.id)
                    )
                LIMIT %(seal_at)s
            ) AS waiting
        ) >= %(seal_at)s
        AND NOT EXISTS (
            SELECT FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s
        )
"""


# A sync's slice (ADR 0060): its queued seal task becomes manual work, started now. A task with an
# attempt already ended keeps waiting out the engine's retry wait (adversarial G1), raised all the same.
_RAISE_TO_MANUAL = """
    UPDATE fcon.task
    SET trigger = 'manual', updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1,
        not_before = CASE WHEN EXISTS (
            SELECT FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s
        ) THEN not_before ELSE least(not_before, statement_timestamp()) END
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'queued'
"""

# The slices of these with an event of a sync waiting that a seal may claim now.
_SYNCED_SLICES = """
    SELECT DISTINCT partition_id AS id FROM fcon.inbox_event
    WHERE tenant_id = %(tenant_id)s AND partition_id = ANY(%(partition_ids)s) AND state = 'waiting'
        AND sync_request_id IS NOT NULL AND (not_before IS NULL OR not_before <= statement_timestamp())
        AND (event_claim_token IS NULL OR claim_expires_at < statement_timestamp())
"""


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


def _flow_on(tx: Transaction, dataset_name: str) -> _Flow | None:
    """The first flow by name reading the dataset that is switched on; None when none is."""
    flows = tx.fetch_all(_Flow, _FLOWS, {"dataset": dataset_name})
    return next((each for each in flows if each.setting("on") == "on"), None)


def is_flow_on(tx: Transaction, dataset_name: str) -> bool:
    """Whether a flow reading the dataset is switched on: a switched-off flow's events wait (issue 42 round 3)."""
    return _flow_on(tx, dataset_name) is not None


def ensure_seal_tasks(
    tx: Transaction, dataset: PushedDataset, partition_ids: Sequence[UUID], delay: timedelta = SEAL_EVERY
) -> None:
    """Makes sure each slice has its hosted seal task, of the first flow by name switched on; none when no flow is on.

    A task added starts `delay` after the database's clock; one already queued to start later is
    brought forward to then. A slice with an event of a sync by id ready to claim gets manual work
    started now, and its queued task is raised to it (sync-by-id, design decision 2). Called when
    events are stored, by an event seal leaving events waiting, and by the sweeper. A switched-off
    flow's events wait: the sweeper adds their tasks once it is on again (issue 42 round 3).
    """
    flow = _flow_on(tx, dataset.name)
    if flow is None or not partition_ids:
        return
    run_id = _days_run(tx, flow)
    synced = {row.id for row in tx.fetch_all(_Id, _SYNCED_SLICES, {"partition_ids": list(partition_ids)})}
    for partition_id in partition_ids:
        is_manual = partition_id in synced
        task = NewTask(
            "seal",
            flow.id,
            flow.package_version,
            run_id=run_id,
            partition_id=partition_id,
            is_hosted=True,
            delay=timedelta(0) if is_manual else delay,
            trigger="manual" if is_manual else "event",
        )
        task_id = add_seal_task(tx, task)
        params = {"id": task_id, "partition_id": partition_id, "seal_at": SEAL_AT, "now": tx.now(), "engine": ENGINE}
        params["fetches"] = dataset.event_kind == "trigger"
        if is_manual:
            tx.execute(_RAISE_TO_MANUAL, params)
            continue
        tx.execute(_START_SOONER, params | {"delay": delay})
        tx.execute(_START_NOW, params)


def _days_run(tx: Transaction, flow: _Flow) -> UUID:
    """The flow's day's run of today in its time zone, by the application's clock, added the first time it is needed."""
    time_zone = flow.setting("time-zone")
    day: date = tx.now().astimezone(ZoneInfo(time_zone)).date()
    added = add_run(tx, NewRun(flow.id, "day", day=day, time_zone=time_zone))
    if added is not None:
        return added
    found = tx.fetch_one(_Id, _DAYS_RUN, {"flow_id": flow.id, "day": day})
    if found is None:  # pragma: no cover - the run's key found it there when it was added
        raise LookupError(f"no day's run of flow {flow.id} on {day}")
    return found.id
