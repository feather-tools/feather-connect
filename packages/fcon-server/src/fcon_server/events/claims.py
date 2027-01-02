"""A slice's events as an event seal takes them (events-and-readiness, design decision 4): claimed, chosen, then marked.

`claim_events` claims up to `SEAL_AT` waiting events of a slice row by row (`FOR UPDATE SKIP
LOCKED`), with the seal task's claim token and an expiry by the database's clock, keeping those
that one `read` frame can carry (`fitting`) and letting the rest go; none of a key while an
earlier-stored event of it waits a try, so a key's events seal in the order stored.
`release_events` gives a seal's events back when it ends without sealing them, and
`release_earlier_claims` those an earlier attempt left claimed, counting a lost seal on each: an
event whose seals were lost three times is set aside (#258). `chosen` is the
plain rule of what goes to the host: for full events, each key's newest event unless it is older
than the one kept for the key (`fcon.inbox_key`, the owner's choice A, 17-Dec-2026); for trigger
events, each key once. In the seal's transaction, `still_held` checks the claim, `mark_sealed`
marks the answered events done with their answer and version (none for one older than the one kept, or than its key's one sealed, or whose record did not change) and
the unanswered ones back to waiting for the wait of `RETRY_WAITS` their try has come to, or set
aside: after a temporary failure once the dataset's `retry-for` has passed since they were stored,
after a host's crash once they reach the dataset's fetch tries, and at once after a permanent
failure (of the seal, or of their fetch batch); and those whose record was set aside set aside with its reason; `keep_newest` moves each sealed key's mark, never back. `refused_by_other_way` counts a try against a slice's events whose seal a read of another way held back. The engine's own
moves: no audit record (ADR 0030); called by `fcon_server.worker.event_seals`.
"""

import json
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID

from fcon_sdk.boundary.event_reads import EventRecord, spelled_event
from fcon_sdk.boundary.frames import BLOCK_CAP, HEADER_CAP
from fcon_sdk.core.exact_json import read_exact_json
from fcon_server.catalog.known_settings import length_of
from fcon_server.engine import ENGINE
from fcon_server.events.inbox import SEAL_AT
from fcon_server.events.ordering import EventMark, is_older, newest
from fcon_server.store.tables import SET_ASIDE_RECORD
from fcon_server.store.transaction import Transaction

# The waits after a seal's 1st, 2nd... failure for now (the owner, 18-Dec-2026): every try past the
# last waits the last, 1 hour, until the dataset's `retry-for` has passed (a crash: its `fetch-tries`).
RETRY_WAITS = (timedelta(seconds=30), timedelta(minutes=2), timedelta(minutes=10), timedelta(hours=1))
FETCH_FAILED = "fetch_failed"  # the set-aside record's reason kind for a fetch failed
INVALID = "invalid"  # and for a record the transforms or the shape check set aside
KEPT_CHANGING = "it kept changing while it was read: send its event again"  # a record no seal was sure of


@dataclass(frozen=True)
class ClaimedEvent:
    """An event claimed for a seal: its row, kind, key, marks, record, tries so far, and whether a sync by id stored it."""

    id: UUID
    created_at: datetime
    kind: str
    key: str
    sequence: int | None
    event_time: datetime | None
    payload_text: str | None  # the record's JSON as Postgres keeps it, read by `payload` with no float on the way
    is_deleted: bool
    tries: int
    is_manual: bool = False  # an event of a sync by id, claimed first in its slice (sync-by-id, decision 2)

    @property
    def payload(self) -> dict[str, object] | None:
        """The event's record, its numbers exact decimals (owner, 18-Dec-2026): never read through a float."""
        return None if self.payload_text is None else cast(dict[str, object], read_exact_json(self.payload_text))

    @property
    def mark(self) -> EventMark:
        """What orders the event among its key's."""
        return EventMark(self.sequence, self.event_time)


# Waiting events of the slice whose "not before" has passed and that no live claim holds, the
# earliest stored first, locked row by row so two seals never take the same event. A claim cut short
# (by a budget's window) so takes no key before one stored earlier, which by key first could wait
# for ever (adversarial round 6), and leaves of each key only later-stored events (review F3);
# and none is taken while an earlier-stored one of its key waits a try, whose record would else be
# sealed over it when its wait ends (adversarial H1). Where the dataset's definition in force
# `fetches`, none holds back any: every event is fetched, and tickets order the answers
# (newest-version-wins, decision 4). A sync's events go first (sync-by-id, decision 2), then the
# earliest stored. Only a dataset that fetches has them, so the rules above about a key's order hold
# as they were for every other dataset; where it fetches, a webhook's event of a key left for the
# next claim is fetched then, and its later question's ticket orders its answer. At most 100 ids a
# sync, so the others wait at most a seal or two.
_CLAIM = """
    WITH chosen AS (
        SELECT tenant_id, id, created_at FROM fcon.inbox_event AS event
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
        ORDER BY sync_request_id IS NULL, created_at, id
        LIMIT CASE WHEN EXISTS (  -- one at a time while an event whose seal was lost waits, so it is found alone
            SELECT FROM fcon.inbox_event AS lost
            WHERE lost.tenant_id = %(tenant_id)s AND lost.partition_id = %(partition_id)s
                AND lost.state = 'waiting' AND lost.worker_crashes > 0
        ) THEN 1 ELSE %(seal_at)s END
        FOR UPDATE SKIP LOCKED
    )
    UPDATE fcon.inbox_event AS event
    SET event_claim_token = %(token)s, claim_expires_at = statement_timestamp() + %(expiry)s,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = event.row_version + 1
    FROM chosen
    WHERE event.tenant_id = %(tenant_id)s AND event.id = chosen.id AND event.created_at = chosen.created_at
    RETURNING event.id, event.created_at, event.kind, event.key, event.sequence, event.event_time,
        event.payload::text AS payload_text,
        event.is_deleted, event.tries, event.sync_request_id IS NOT NULL AS is_manual
"""


def claim_events(  # noqa: PLR0913  # the slice, the claim's token and expiry, how many, and whether they are fetched
    tx: Transaction,
    partition_id: UUID,
    token: UUID,
    expiry: timedelta,
    most: int = SEAL_AT,
    *,
    fetches: bool = False,
) -> list[ClaimedEvent]:
    """Claims the slice's events ready to seal, up to `SEAL_AT` or `most`, with `token` until `expiry` from the database's clock.

    Gives them in the claim's order: by key, then the order stored. `most` is smaller for a seal
    whose fetch a budget limits (call-budgets, design decision 9); the slice's next seal takes the rest.
    While an event of the slice whose seal was lost waits, one event is claimed at a time (#258).
    Where the dataset's definition in force `fetches`, an event waiting a try holds back none of its key's.
    """
    params = {"partition_id": partition_id, "token": token, "expiry": expiry, "seal_at": min(SEAL_AT, most)}
    params["fetches"] = fetches
    kept, let_go = cut_to_fit(tx.fetch_all(ClaimedEvent, _CLAIM, params | {"now": tx.now(), "engine": ENGINE}))
    if let_go:
        ids = [each.id for each in let_go]
        tx.execute(_LET_GO, {"ids": ids, "token": token, "now": tx.now(), "engine": ENGINE})
    return kept


@dataclass(frozen=True)
class _Left:
    """Whether the slice has events ready to claim that no claim holds."""

    is_left: bool


_LEFT = """
    SELECT EXISTS (
        SELECT FROM fcon.inbox_event
        WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'waiting'
            AND (not_before IS NULL OR not_before <= statement_timestamp())
            AND (event_claim_token IS NULL OR claim_expires_at < statement_timestamp())
    ) AS is_left
"""


def has_events_left(tx: Transaction, partition_id: UUID) -> bool:
    """Whether the slice has events ready to claim that no claim holds: what a claim cut short left for the next seal."""
    found = tx.fetch_one(_Left, _LEFT, {"partition_id": partition_id})
    return found is not None and found.is_left


def cut_to_fit(claimed: Sequence[ClaimedEvent]) -> tuple[list[ClaimedEvent], list[ClaimedEvent]]:
    """The events one `read` frame can hand the host, in the claim's order, and the rest to let go.

    The cut keeps a sync's events first, then the earliest stored, whatever their keys: cut in key
    order, a key sorting late could be let go by every claim, for ever (adversarial round 7). Where
    no sync is, a key's events stay in the order stored, so the cut still leaves a key only events
    stored after those taken (review F3); a sync's are only of a dataset that fetches, as `_CLAIM` says.
    """
    stored = sorted(claimed, key=lambda each: (not each.is_manual, each.created_at, each.id))
    count = fitting(stored)
    return in_claim_order(stored[:count]), stored[count:]


_LET_GO = """
    UPDATE fcon.inbox_event
    SET event_claim_token = NULL, claim_expires_at = NULL,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = ANY(%(ids)s) AND event_claim_token = %(token)s
"""


def in_claim_order(claimed: Sequence[ClaimedEvent]) -> list[ClaimedEvent]:
    """The events in the claim's order: by key, the time stored, then the id; never by the source's number.

    Events stored by one call share their time; their ids, ordered by time, keep the order stored.
    So a claim or frame cut short leaves a key only events stored after those taken: the next
    claim compares them with the mark this one kept, as one claim of them all would (review F3).
    """
    return sorted(claimed, key=lambda each: (each.key, each.created_at, each.id))


HEADER_SHARE = HEADER_CAP // 2  # bytes of a `read` frame's header its events or keys may take; the rest is the task's
BODY_SHARE = (
    BLOCK_CAP // 2
)  # bytes of records' JSON its body may take: the crossing block holds them with room to spare


def fitting(claimed: Sequence[ClaimedEvent]) -> int:
    """How many of the events, in order, one `read` frame can hand the host: within its header's and body's caps.

    Always at least one, so a large event is still sealed; the inbox caps an event's size.
    """
    header = body = 0
    for count, each in enumerate(claimed):
        header += _header_bytes(each)
        body += len((each.payload_text or "").encode())
        if count and (header > HEADER_SHARE or body > BODY_SHARE):
            return count
    return len(claimed)


REPLY_FIELDS = 4_096  # bytes of a fetch's answer header besides its keys: its type, counts, failure, closure
# Bytes of the keys a fetch may name: within a `read` frame's share, and twice within its answer's
# header, which names a key gone both as deleted and as answered.
KEYS_SHARE = min(HEADER_SHARE, (HEADER_CAP - REPLY_FIELDS) // 2)


def keys_fitting(keys: Sequence[str]) -> int:
    """How many of the keys, in order, one fetch can name: within `KEYS_SHARE`, as `fitting`; at least one."""
    header = 0
    for count, key in enumerate(keys):
        header += len(json.dumps(key)) + 2
        if count and header > KEYS_SHARE:
            return count
    return len(keys)


def _header_bytes(event: ClaimedEvent) -> int:
    """The bytes a `read` frame's header takes to spell the event, its fields sent as null among them."""
    may_have_nulls = event.payload_text is not None and "null" in event.payload_text  # else not worth reading
    record = event.payload if may_have_nulls else {}
    return len(json.dumps(spelled_event(EventRecord(event.key, None if event.is_deleted else record)))) + 2


@dataclass(frozen=True)
class Chosen:
    """What an event seal hands its host: the full events to seal, or the keys to fetch; and what it leaves.

    `sent` are the full events sealed, one per key; `older` the ids of events older than the one
    kept for their key, done without being sealed; `superseded` the ids of the key's others not
    sent, older than the one sent, done without a version too (adversarial A9).
    """

    events: tuple[EventRecord, ...] | None = None
    fetch: tuple[str, ...] | None = None
    sent: tuple[ClaimedEvent, ...] = ()
    older: frozenset[UUID] = field(default_factory=frozenset[UUID])
    superseded: frozenset[UUID] = field(default_factory=frozenset[UUID])


def chosen(claimed: Sequence[ClaimedEvent], kept: Mapping[str, EventMark], *, fetches: bool = False) -> Chosen:
    """What goes to the host for the claimed events, given the mark kept for each key.

    Where the dataset's definition in force `fetches` by key, or any event only names its record,
    each key is fetched once: an event's own copy is never used then (newest-version-wins, design
    decision 6). Else a full event older than the one kept for its key is left out first, so it
    never hides a newer one; of the key's others, the newest is sealed, and every other is older
    than it.
    """
    if fetches or any(each.kind == "trigger" for each in claimed):
        return Chosen(fetch=tuple(dict.fromkeys(each.key for each in claimed)))
    older = {each.id for each in claimed if each.key in kept and is_older(each.mark, kept[each.key])}
    by_key: dict[str, list[ClaimedEvent]] = defaultdict(list)
    for each in claimed:
        if each.id not in older:
            by_key[each.key].append(each)
    sent: list[ClaimedEvent] = []
    for claim_ordered in by_key.values():
        events = sorted(claim_ordered, key=lambda each: (each.created_at, each.id))  # `newest` takes the order stored
        sent.append(events[newest([each.mark for each in events])])
    records = tuple(EventRecord(each.key, None if each.is_deleted else each.payload) for each in sent)
    superseded = {each.id for each in claimed} - older - {each.id for each in sent}
    return Chosen(events=records, sent=tuple(sent), older=frozenset(older), superseded=frozenset(superseded))


_RELEASE = """
    UPDATE fcon.inbox_event
    SET event_claim_token = NULL, claim_expires_at = NULL,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'waiting'
        AND event_claim_token = %(token)s AND NOT key = ANY(%(keeping)s)
"""


def release_events(tx: Transaction, partition_id: UUID, token: UUID | None, keeping: Collection[str] = ()) -> None:
    """Gives the slice's events claimed with `token` back to waiting, for the next seal to take at once; none for no token.

    The events of the keys in `keeping` stay claimed.
    """
    params = {"partition_id": partition_id, "token": token, "keeping": sorted(keeping)}
    tx.execute(_RELEASE, params | {"now": tx.now(), "engine": ENGINE})


# Every claim of the slice's events but the seal's own: only the seal holding the slice's read lock
# claims, so any other claim is left by an attempt that no longer runs.
# A seal that ends lets its events go; one left claimed was lost (its worker died, was stopped, or its database
# kept failing), so taking it back counts a crash on each, and the one at `LOST_SEALS` is set aside.
_RELEASE_OTHERS = """
    UPDATE fcon.inbox_event
    SET event_claim_token = NULL, claim_expires_at = NULL, worker_crashes = worker_crashes + 1,
        state = CASE WHEN worker_crashes + 1 >= %(most)s THEN 'set_aside' ELSE 'waiting' END,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'waiting'
        AND event_claim_token <> %(token)s
    RETURNING dataset_id, key, state
"""
LOST_SEALS = 3  # an event's seals lost before it is set aside (#202 group 2 A)
SEAL_LOST = (
    "its seal was lost 3 times: the worker died or was stopped while it ran (a crash, a memory limit, a database"
    " that kept failing). Look at the worker's log for the seal task, fix the cause, then sync the record again"
)


def release_earlier_claims(tx: Transaction, partition_id: UUID, token: UUID) -> int:
    """Takes back the slice's events claimed by an attempt before the seal claiming with `token`, which holds its lock; gives how many were set aside.

    An attempt that died leaves its events claimed until their claim expires; were they left so,
    newer events of their keys would be sealed first, and theirs over them after. Each counts one
    lost seal: the slice then seals one event at a time (`claim_events`), and an event whose seal
    was lost `LOST_SEALS` times is set aside, saying so, so one that kills its worker every time ends
    (#258, convention 19).
    """
    params = {"partition_id": partition_id, "token": token, "most": LOST_SEALS, "now": tx.now(), "engine": ENGINE}
    taken = tx.fetch_all(_Tried, _RELEASE_OTHERS, params)
    ended = sorted({(row.dataset_id, row.key) for row in taken if row.state == "set_aside"})
    for dataset_id, key in ended:
        set_aside(tx, dataset_id, key, (FETCH_FAILED, SEAL_LOST))
    return len(ended)


@dataclass(frozen=True)
class _Kept:
    """The mark kept for a key: its newest sealed event's number and own time."""

    key: str
    newest_sequence: int | None
    newest_event_time: datetime | None


_KEPT = """
    SELECT key, newest_sequence, newest_event_time FROM fcon.inbox_key
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s AND key = ANY(%(keys)s)
"""


def kept_marks(tx: Transaction, dataset_id: UUID, keys: Sequence[str]) -> dict[str, EventMark]:
    """The mark kept for each of `keys` that has one: its newest sealed event's."""
    rows = tx.fetch_all(_Kept, _KEPT, {"dataset_id": dataset_id, "keys": list(set(keys))})
    return {row.key: EventMark(row.newest_sequence, row.newest_event_time) for row in rows}


@dataclass(frozen=True)
class _Held:
    """A claimed event, still held."""

    id: UUID


_HELD = """
    SELECT id FROM fcon.inbox_event
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'waiting'
        AND event_claim_token = %(token)s
    FOR UPDATE
"""


def still_held(tx: Transaction, partition_id: UUID, token: UUID, count: int) -> bool:
    """Whether the `count` events the seal claimed with `token` are all still waiting under its claim, locked."""
    found = tx.fetch_all(_Held, _HELD, {"partition_id": partition_id, "token": token})
    return len(found) == count


@dataclass(frozen=True)
class Marked:
    """What a seal did to its claimed events: done, done as older than the one kept, waiting again, set aside.

    `synced_unchanged` holds each event of a sync answered unchanged, as its sync and key: a force
    push sends those records again (sync-by-id, decision 4).
    """

    done: int
    older: int
    waiting: int
    set_aside: int
    synced_unchanged: tuple[tuple[UUID, str], ...] = ()


# An event gets the version only when its key's record changed in it: one skipped or unchanged
# is done without (adversarial B2). Each gets its answer from its record's state, just settled
# (sync-by-id, decision 3): changed in this version, present or gone; else held unchanged, or a
# newer copy held won; else no present copy, as for a key the source never had, noted "not there".
_DONE = """
    UPDATE fcon.inbox_event AS e
    SET state = 'done', is_older_than_kept = id = ANY(%(older)s),
        version_id = CASE WHEN id = ANY(%(older)s) OR id = ANY(%(superseded)s) THEN NULL ELSE (
            SELECT s.changed_version_id FROM fcon.record_state s
            WHERE s.tenant_id = %(tenant_id)s AND s.dataset_id = %(dataset_id)s
                AND s.key = e.key AND s.changed_version_id = ANY(%(version_ids)s::uuid[])
        ) END,
        outcome = coalesce((
            SELECT CASE
                WHEN s.changed_version_id = ANY(%(version_ids)s::uuid[])
                    AND NOT (id = ANY(%(older)s) OR id = ANY(%(superseded)s))
                    THEN CASE WHEN s.is_present THEN 'changed' ELSE 'deleted' END
                WHEN s.is_present THEN 'unchanged'
            END
            FROM fcon.record_state s WHERE s.tenant_id = %(tenant_id)s AND s.dataset_id = %(dataset_id)s
                AND s.key = e.key
        ), 'not_found'),
        event_claim_token = NULL, claim_expires_at = NULL,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'waiting'
        AND event_claim_token = %(token)s AND NOT key = ANY(%(unanswered)s)
        AND (id = ANY(%(older)s) OR NOT key = ANY(%(invalid)s))
    RETURNING is_older_than_kept AS is_older, key, outcome, sync_request_id
"""

# An answered key whose record the transforms or the shape check set aside: its events set aside,
# but those older than the one kept, which are done as such.
_INVALID = """
    UPDATE fcon.inbox_event
    SET state = 'set_aside', event_claim_token = NULL, claim_expires_at = NULL,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'waiting'
        AND event_claim_token = %(token)s AND key = ANY(%(invalid)s) AND NOT key = ANY(%(unanswered)s)
        AND NOT id = ANY(%(older)s)
    RETURNING key, state
"""

# An unanswered key's events: tried once more, back to waiting for the schedule's wait of the try
# (`RETRY_WAITS`, its last past its end) or the source's own when longer, the seal's or the key's
# fetch batch's; set aside once the dataset's `retry-for` has passed since they were stored, or,
# after a host's crash, once their tries reach the dataset's fetch tries; set aside at once after
# a permanent failure, the seal's or the key's fetch batch's.
_UNANSWERED = """
    UPDATE fcon.inbox_event
    SET tries = tries + 1, event_claim_token = NULL, claim_expires_at = NULL,
        state = CASE WHEN %(at_once)s OR key = ANY(%(for_good)s)
                OR (%(is_crash)s AND tries + 1 >= %(fetch_tries)s)
                OR (NOT %(is_crash)s AND created_at <= %(now)s - %(retry_for)s::interval)
            THEN 'set_aside' ELSE 'waiting' END,
        not_before = statement_timestamp()
            + greatest((%(waits)s::interval[])[least(tries + 1, cardinality(%(waits)s::interval[]))],
                %(retry_after)s::interval, (
                    SELECT asked.wait FROM unnest(%(asked_keys)s::text[], %(asked_waits)s::interval[])
                        AS asked (key, wait)
                    WHERE asked.key = inbox_event.key
                )),
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'waiting'
        AND event_claim_token = %(token)s AND key = ANY(%(unanswered)s)
    RETURNING key, state
"""


@dataclass(frozen=True)
class _Done:
    """An event marked done: whether it was older than the one kept, its key, its answer and its sync, if one."""

    is_older: bool
    key: str
    outcome: str
    sync_request_id: UUID | None


@dataclass(frozen=True)
class _Moved:
    """An unanswered event's key and its new state."""

    key: str
    state: str


@dataclass(frozen=True)
class Sealed:
    """A seal's outcome for its claimed events: the dataset and slice, the claim, the versions, what went unanswered.

    `version_ids` are every version the seal stored: a whole slice's seal stores one in each slice
    its records went to, and each event is matched to the version that changed its record (ADR 0061).

    `invalid` are the answered keys whose record was set aside, each with its reason. `failure` is
    the reason of a seal that failed, whose events are all unanswered (adversarial G2); `retry_after`
    the wait its source asked for, which they wait when longer than the schedule's; `is_permanent`
    says the failure is never tried again (the owner, 18-Dec-2026): its events are set aside at once;
    `is_crash` that the package host crashed, its events bounded by the dataset's fetch tries.
    `failed_for_good` are the unanswered keys whose fetch batch failed for good, each with its
    reason, set aside at once too; `failed_for_now` those whose batch failed for now, with its
    reason; `fetch_waits` those whose batch asked for a wait, which they wait when longer than the
    schedule's. `changing` are the unanswered keys whose answer the seal was not sure of: another
    read sealed other content meanwhile (newest-version-wins, decision 4).
    """

    dataset_id: UUID
    partition_id: UUID
    token: UUID
    version_ids: tuple[UUID, ...]
    unanswered: frozenset[str]
    older: frozenset[UUID]
    invalid: Mapping[str, str] = field(default_factory=dict[str, str])
    superseded: frozenset[UUID] = field(default_factory=frozenset[UUID])
    failure: str | None = None
    retry_after: timedelta | None = None
    is_permanent: bool = False
    is_crash: bool = False
    failed_for_good: Mapping[str, str] = field(default_factory=dict[str, str])
    failed_for_now: Mapping[str, str] = field(default_factory=dict[str, str])
    fetch_waits: Mapping[str, timedelta] = field(default_factory=dict[str, timedelta])
    changing: frozenset[str] = field(default_factory=frozenset[str])


def mark_sealed(tx: Transaction, sealed: Sealed, fetch_tries: int, retry_for: str) -> Marked:
    """Marks the seal's claimed events, in its transaction: answered ones done, unanswered ones tried again or set aside.

    A key set aside gets one open set-aside record for every route of the dataset: `fetch_failed`
    (saying so when its fetch batch failed for good), or `invalid` with the seal's failure when it failed for good, or `invalid` with its reason for an
    answered key whose record was set aside, whose events are set aside at once.
    """
    params = {
        "dataset_id": sealed.dataset_id,
        "partition_id": sealed.partition_id,
        "token": sealed.token,
        "unanswered": sorted(sealed.unanswered),
        "older": list(sealed.older),
        "superseded": list(sealed.superseded),
        "invalid": sorted(sealed.invalid),
        "now": tx.now(),
        "engine": ENGINE,
    }
    done = tx.fetch_all(_Done, _DONE, params | {"version_ids": list(sealed.version_ids)})
    invalid = tx.fetch_all(_Moved, _INVALID, params)
    moved = tx.fetch_all(
        _Moved,
        _UNANSWERED,
        params
        | {
            "fetch_tries": fetch_tries,
            "retry_for": length_of(retry_for),
            "is_crash": sealed.is_crash,
            "waits": list(RETRY_WAITS),
            "retry_after": sealed.retry_after,
            "at_once": sealed.is_permanent,
            "for_good": sorted(sealed.failed_for_good),
            "asked_keys": list(sealed.fetch_waits),
            "asked_waits": list(sealed.fetch_waits.values()),
        },
    )
    for key in sorted({each.key for each in invalid}):
        set_aside(tx, sealed.dataset_id, key, (INVALID, sealed.invalid[key]))
    for key in sorted({each.key for each in moved if each.state == "set_aside"}):
        set_aside(tx, sealed.dataset_id, key, _reason_set_aside(sealed, key, fetch_tries, retry_for))
    return Marked(
        done=sum(not each.is_older for each in done),
        older=sum(each.is_older for each in done),
        waiting=sum(each.state == "waiting" for each in moved),
        set_aside=len(invalid) + sum(each.state == "set_aside" for each in moved),
        synced_unchanged=tuple(
            (each.sync_request_id, each.key)
            for each in done
            if each.sync_request_id is not None and each.outcome == "unchanged"
        ),
    )


def _reason_set_aside(sealed: Sealed, key: str, fetch_tries: int, retry_for: str) -> tuple[str, str]:
    """Why an unanswered key's events are set aside: kind and reason, for a fetch or a seal, failed for good or for now.

    The reason is the last failure's: its fetch batch's, or the seal's.
    """
    if key in sealed.changing:
        return FETCH_FAILED, KEPT_CHANGING
    if key in sealed.failed_for_good:
        return FETCH_FAILED, f"the record could not be fetched, it failed for good: {sealed.failed_for_good[key]}"
    if sealed.failure is None:
        last = sealed.failed_for_now.get(key)
        return FETCH_FAILED, f"the record could not be fetched for {retry_for}" + ("" if last is None else f": {last}")
    if sealed.is_permanent:
        return INVALID, sealed.failure
    if sealed.is_crash:
        return INVALID, f"the seal failed in {fetch_tries} tries: {sealed.failure}"
    return INVALID, f"the seal failed for {retry_for}: {sealed.failure}"


NO_LONGER_PUSHED = (
    "the dataset no longer takes events by key: sync the record again once its code takes them,"
    " or its next poll brings the change"
)
# The slice's events waiting with no live claim: set aside, for a dataset that no longer takes events.
_SET_ASIDE_WAITING = """
    UPDATE fcon.inbox_event
    SET state = 'set_aside', event_claim_token = NULL, claim_expires_at = NULL,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'waiting'
        AND (event_claim_token IS NULL OR claim_expires_at < statement_timestamp())
    RETURNING dataset_id, key
"""


@dataclass(frozen=True)
class _WaitingKey:
    """An event's dataset and key."""

    dataset_id: UUID
    key: str


NO_LONGER_IN_CODE = (
    "this dataset is no longer in the code: install a version that declares it and sync the record again, or leave it"
)


def set_aside_no_longer_pushed(tx: Transaction, partition_id: UUID, reason: str = NO_LONGER_PUSHED) -> int:
    """Sets aside the slice's waiting events, the dataset in force no longer taking events by key; gives how many.

    Nothing would ever fetch them, so they end with a lasting answer the sync's page and the
    set-aside records show, rather than wait forever (convention 19). A deployment took the
    dataset's `pushes=` and `compare=` away since they were stored (#207), or the dataset itself
    (`NO_LONGER_IN_CODE`, #202 group 2 C): `reason` says which.
    """
    found = tx.fetch_all(
        _WaitingKey, _SET_ASIDE_WAITING, {"partition_id": partition_id, "now": tx.now(), "engine": ENGINE}
    )
    for each in {(row.dataset_id, row.key) for row in found}:
        set_aside(tx, each[0], each[1], (FETCH_FAILED, reason))
    return len(found)


@dataclass(frozen=True)
class _Tried:
    """An event tried once more: its dataset, key and new state."""

    dataset_id: UUID
    key: str
    state: str


OTHER_WAY_HELD = "a read of another way held its slice: sync the record again once that read ends"
# The slice's events a seal would claim now, its read refused by a read of another way: tried once
# more, back to waiting for the wait of `RETRY_WAITS` their try has come to; set aside once the
# dataset's `retry-for` has passed since they were stored.
_REFUSED = """
    UPDATE fcon.inbox_event
    SET tries = tries + 1, event_claim_token = NULL, claim_expires_at = NULL,
        state = CASE WHEN created_at <= %(now)s - %(retry_for)s::interval THEN 'set_aside' ELSE 'waiting' END,
        not_before = statement_timestamp()
            + (%(waits)s::interval[])[least(tries + 1, cardinality(%(waits)s::interval[]))],
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'waiting'
        AND (event_claim_token IS NULL OR claim_expires_at < statement_timestamp())
        AND (not_before IS NULL OR not_before <= statement_timestamp())
    RETURNING dataset_id, key, state
"""


def refused_by_other_way(tx: Transaction, partition_id: UUID, retry_for: str) -> int:
    """Counts a try against the slice's events a seal would claim, its read refused by a read of another way; gives how many were set aside.

    The bound is the events' own, as for a failed seal: a task the sweeper adds again finds their
    tries and their wait, never fresh ones, so a read that never ends sets them aside once the
    dataset's `retry-for` has passed, with a reason that says what to do (convention 19; #207 round 7).
    """
    params = {"partition_id": partition_id, "now": tx.now(), "engine": ENGINE}
    tried = tx.fetch_all(_Tried, _REFUSED, params | {"retry_for": length_of(retry_for), "waits": list(RETRY_WAITS)})
    ended = {(row.dataset_id, row.key) for row in tried if row.state == "set_aside"}
    for dataset_id, key in sorted(ended):
        set_aside(
            tx, dataset_id, key, (FETCH_FAILED, f"the record could not be fetched for {retry_for}: {OTHER_WAY_HELD}")
        )
    return len(ended)


def set_aside(tx: Transaction, dataset_id: UUID, key: str, why: tuple[str, str]) -> None:
    """Sets the key's record aside for every route of the dataset, for `why`'s kind and reason; kept as it is when one is open."""
    tx.insert_if_absent(
        SET_ASIDE_RECORD,
        {
            "dataset_id": dataset_id,
            "route_id": None,
            "version_id": None,
            "block_number": 0,
            "row_index": 0,
            "key": key,
            "reason_kind": why[0],
            "reason": why[1],
            "state": "open",
        },
    )


# A key's mark only moves forward: an event older than the one kept (`ordering.is_older`) leaves it.
_KEEP_NEWEST = """
    INSERT INTO fcon.inbox_key AS kept (tenant_id, dataset_id, key, newest_sequence, newest_event_time,
        created_at, created_by, updated_at, updated_by, row_version)
    SELECT %(tenant_id)s, %(dataset_id)s, newest.key, newest.sequence, newest.event_time,
        %(stamped_at)s, %(stamped_by)s, %(stamped_at)s, %(stamped_by)s, 1
    FROM unnest(%(keys)s::text[], %(sequences)s::bigint[], %(times)s::timestamptz[]) AS newest (key, sequence, event_time)
    ON CONFLICT (tenant_id, dataset_id, key) DO UPDATE SET newest_sequence = EXCLUDED.newest_sequence,
        newest_event_time = EXCLUDED.newest_event_time, updated_at = EXCLUDED.updated_at,
        updated_by = EXCLUDED.updated_by, row_version = kept.row_version + 1
    WHERE kept.tenant_id = %(tenant_id)s AND NOT CASE
        WHEN EXCLUDED.newest_sequence IS NOT NULL AND kept.newest_sequence IS NOT NULL
            THEN EXCLUDED.newest_sequence <= kept.newest_sequence
        WHEN EXCLUDED.newest_event_time IS NOT NULL AND kept.newest_event_time IS NOT NULL
            THEN EXCLUDED.newest_event_time <= kept.newest_event_time
        ELSE false
    END
"""


def keep_newest(tx: Transaction, dataset_id: UUID, sent: Sequence[ClaimedEvent]) -> None:
    """Moves each sealed key's mark to its sealed event's, whether or not the record's content changed; never back."""
    if not sent:
        return
    params = {
        "dataset_id": dataset_id,
        "keys": [each.key for each in sent],
        "sequences": [each.sequence for each in sent],
        "times": [each.event_time for each in sent],
    }
    tx.execute(_KEEP_NEWEST, params | tx.stamp())


@dataclass(frozen=True)
class _Wait:
    """How long until a slice's first waiting event may be claimed; None when none waits."""

    wait: timedelta | None


# The time each waiting event may be claimed again: its live claim's expiry, its own "not before",
# and, unless the dataset's definition in force fetches, the latest of its key's events stored
# before it, as the claim waits for those (H1).
_NEXT_WAIT = """
    SELECT greatest(min(greatest(
            coalesce(key_not_before, '-infinity'::timestamptz),
            CASE WHEN event_claim_token IS NULL THEN '-infinity'::timestamptz ELSE claim_expires_at END
        )) - statement_timestamp(), interval '0') AS wait
    FROM (
        SELECT event_claim_token, claim_expires_at,
            greatest(not_before, max(CASE WHEN NOT %(fetches)s THEN not_before END)
                OVER (PARTITION BY key ORDER BY created_at, id)) AS key_not_before
        FROM fcon.inbox_event
        WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'waiting'
    ) AS waiting
    HAVING count(*) > 0
"""


def next_wait(tx: Transaction, partition_id: UUID, *, fetches: bool) -> timedelta | None:
    """How long until the slice's first waiting event may be claimed, by the database's clock; None when none waits.

    As the claim (`claim_events`): where the dataset's definition in force `fetches`, no event waits for an earlier one.
    """
    found = tx.fetch_one(_Wait, _NEXT_WAIT, {"partition_id": partition_id, "fetches": fetches})
    return None if found is None else found.wait
