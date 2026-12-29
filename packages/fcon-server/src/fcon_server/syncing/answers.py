"""The answers of a sync by id, for its page, the API and the command line (sync-by-id, design decision 3; ADR 0060).

`sync_answers` gives a sync as it was asked (when, by whom, its force push, routes and reason) and
one answer per id, in the order given: what its event's seal found (changed, unchanged, deleted,
not found), or that it waits, and why, or was set aside, with the reason. Each answer names the
routes it went to and how far it got there: for a record changed or deleted, the live deliveries of
the event's version; for a force push, the forced deliveries of its key. Once a delivery is applied,
its own recorded answers say whether the id was sent, left out by the route's check, or refused. `recent_syncs` lists a
dataset's latest syncs, each with how many ids came to each answer.

Both need the right to sync records, which a viewer lacks. The tenant is the caller's context's;
a sync of another dataset is not found.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fcon_server.catalog.known_settings import NONE
from fcon_server.data.blocks import decode_records
from fcon_server.delivery.routes import Route, routes_of
from fcon_server.events.inbox import is_flow_on
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.names import names_of
from fcon_server.users.rights import Action, Caller, require

type AnswerKind = Literal["changed", "unchanged", "deleted", "not_found", "waiting", "set_aside"]
type RouteState = Literal["sent", "left_out", "waiting", "paused", "held", "failed"]

ANSWER_KINDS: tuple[AnswerKind, ...] = ("changed", "unchanged", "deleted", "not_found", "waiting", "set_aside")
FLOW_OFF = "the flow reading it is switched off"
BEING_ASKED = "the source is being asked"
SOURCE_FAILED = "the source failed"

# What a delivery's state says of a record it carries; one held, or a record of it waiting for approval, is held.
_ROUTE_STATES: Mapping[str, RouteState] = {
    "applied": "sent",
    "left_out": "left_out",  # an applied delivery with no answer for the id: the route's check left it out
    "refused": "failed",  # the destination refused it
    "waiting": "waiting",
    "applying": "waiting",
    "reversing": "waiting",
    "superseded": "waiting",  # a later delivery of the slice carries it
    "held": "held",
    "failed": "failed",
    "skipped": "failed",
    "reversed": "failed",
    "lost": "failed",
}


@dataclass(frozen=True)
class RouteAnswer:
    """How far an id got on a route: its local name, its state, and when a paused route starts again."""

    route: str
    state: RouteState
    until: datetime | None = None


@dataclass(frozen=True)
class IdAnswer:
    """One id's answer: what its seal found, its version's number, why it waits or was set aside, and its routes.

    `why` is the set-aside reason, or for one waiting: the flow switched off, the source failed (its
    next try at `next_try_at`), else the source being asked. `is_forced` says a force push sent it again.
    """

    id: str
    answer: AnswerKind
    version: int | None
    why: str | None
    is_forced: bool
    routes: tuple[RouteAnswer, ...]
    next_try_at: datetime | None = None


@dataclass(frozen=True)
class SyncAnswers:
    """A sync as it was asked, and an answer per id in the order given; `routes` are those a force push ticked."""

    id: UUID
    dataset: str
    asked_at: datetime
    asked_by: str
    is_force: bool
    routes: tuple[str, ...]
    reason: str | None
    answers: tuple[IdAnswer, ...]

    @property
    def answered(self) -> int:
        """How many ids have an answer: all but those waiting."""
        return sum(each.answer != "waiting" for each in self.answers)

    @property
    def is_waiting(self) -> bool:
        """Whether an id still waits for its answer."""
        return self.answered < len(self.answers)


@dataclass(frozen=True)
class RecentSync:
    """A dataset's sync as "Recent syncs" lists it: when, by whom, its ids, its force push, and its answers counted."""

    id: UUID
    asked_at: datetime
    asked_by: str
    ids: tuple[str, ...]
    is_force: bool
    routes: tuple[str, ...]
    counts: tuple[tuple[AnswerKind, int], ...]  # each answer some id came to, with how many, in `ANSWER_KINDS` order


@dataclass(frozen=True)
class _Dataset:
    """A dataset's catalog entry."""

    id: UUID
    name: str


_DATASET = """
    SELECT id, name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND kind = 'dataset' AND name = %(name)s
"""


@dataclass(frozen=True)
class _Request:
    """A sync stored, with the routes it ticked."""

    id: UUID
    created_at: datetime
    created_by: str
    keys: list[str]
    is_force: bool
    reason: str | None
    route_ids: list[UUID]


_REQUESTS = """
    SELECT r.id, r.created_at, r.created_by, r.keys, r.is_force, r.reason,
        coalesce(array_agg(s.route_id ORDER BY s.created_at, s.id) FILTER (WHERE s.id IS NOT NULL), '{}') AS route_ids
    FROM fcon.sync_request r
    LEFT JOIN fcon.sync_route s ON s.tenant_id = %(tenant_id)s AND s.sync_request_id = r.id
    WHERE r.tenant_id = %(tenant_id)s AND r.dataset_id = %(dataset_id)s AND (%(id)s::uuid IS NULL OR r.id = %(id)s)
    GROUP BY r.tenant_id, r.id
    ORDER BY r.created_at DESC, r.id DESC
    LIMIT %(limit)s
"""


@dataclass(frozen=True)
class _Event:
    """A sync's event: its key, state, answer, version, tries, next try and set-aside reason."""

    key: str
    state: str
    outcome: AnswerKind | None
    version_id: UUID | None
    version: int | None
    tries: int
    not_before: datetime | None
    set_aside_reason: str | None


_EVENTS = """
    SELECT e.key, e.state, e.outcome, e.version_id, v.number AS version, e.tries, e.not_before, (
        SELECT a.reason FROM fcon.set_aside_record a
        WHERE a.tenant_id = %(tenant_id)s AND a.dataset_id = e.dataset_id AND a.key = e.key AND a.route_id IS NULL
        ORDER BY a.created_at DESC, a.id DESC LIMIT 1
    ) AS set_aside_reason
    FROM fcon.inbox_event e
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = e.version_id
    WHERE e.tenant_id = %(tenant_id)s AND e.sync_request_id = %(id)s
"""


@dataclass(frozen=True)
class _Sent:
    """A delivery carrying an id to a route: the id, the route, the delivery's state, and whether the id waits for approval."""

    key: str
    route_id: UUID
    state: str
    is_held: bool
    is_forced: bool
    delivery_id: UUID


# A delivery carrying an id holds it for approval when it is held, when the id waits in a record of it,
# or when it waits behind a delivery of its route and slice held for approval (the UI verifier, point 7).
_SENT = """
    WITH carried AS (
        SELECT e.key, d.id AS delivery_id, false AS is_forced
        FROM fcon.inbox_event e
        JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.version_id = e.version_id AND d.kind = 'live'
        WHERE e.tenant_id = %(tenant_id)s AND e.sync_request_id = %(id)s AND e.outcome IN ('changed', 'deleted')
        UNION ALL
        SELECT f.key, f.delivery_id, true
        FROM fcon.forced_record f
        WHERE f.tenant_id = %(tenant_id)s AND f.sync_request_id = %(id)s
    )
    SELECT c.key, d.route_id, d.state, EXISTS (
            SELECT FROM fcon.waiting_record w
            WHERE w.tenant_id = %(tenant_id)s AND w.route_id = d.route_id AND w.key = c.key
                AND w.waits_for = 'approval' AND w.state = 'waiting'
                AND (w.delivery_id = d.id OR w.origin_delivery_id = d.id)
        ) OR (d.state = 'waiting' AND EXISTS (
            SELECT FROM fcon.delivery before
            WHERE before.tenant_id = %(tenant_id)s AND before.route_id = d.route_id
                AND before.partition_id = d.partition_id AND before.state = 'held'
                AND (before.commit_number, before.id) < (d.commit_number, d.id)
        )) AS is_held, c.is_forced, c.delivery_id
    FROM carried c
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = c.delivery_id
"""


def sync_answers(store: Store, caller: Caller, dataset_name: str, request_id: UUID) -> SyncAnswers:
    """The sync `request_id` of the dataset and its answers, for a caller who may sync records.

    Raises `NotAllowedError` (audited) for a caller below an operator, and `LookupError` when the
    tenant has no such dataset, or no such sync of it.
    """
    require(store, caller, Action.SYNC_RECORDS)
    with store.transaction(caller.context) as tx:
        dataset = _dataset(tx, dataset_name)
        found = _requests(tx, dataset, request_id, 1)
        if not found:
            raise LookupError(f"no sync {request_id} of {dataset_name}")
        request = found[0]
        routes = {each.id: each for each in routes_of(tx, dataset.id)}
        events = {each.key: each for each in tx.fetch_all(_Event, _EVENTS, {"id": request.id})}
        sent = _as_answered(tx, tx.fetch_all(_Sent, _SENT, {"id": request.id}))
        flow_on = is_flow_on(tx, dataset.name)
        now = tx.now()
        asked_by = names_of(tx, [request.created_by])[request.created_by]
    answers = tuple(
        _answer(key, events.get(key), [each for each in sent if each.key == key], routes, now, flow_on=flow_on)
        for key in request.keys
    )
    ticked = tuple(sorted(_local(routes[each]) for each in request.route_ids if each in routes))
    return SyncAnswers(
        request.id, dataset.name, request.created_at, asked_by, request.is_force, ticked, request.reason, answers
    )


def recent_syncs(store: Store, caller: Caller, dataset_name: str, limit: int = 20) -> list[RecentSync]:
    """The dataset's latest `limit` syncs, newest first, each with its answers counted, for a caller who may sync records.

    Raises `NotAllowedError` (audited) for a caller below an operator, and `LookupError` when the
    tenant has no such dataset.
    """
    require(store, caller, Action.SYNC_RECORDS)
    with store.transaction(caller.context) as tx:
        dataset = _dataset(tx, dataset_name)
        found = _requests(tx, dataset, None, limit)
        routes = {each.id: each for each in routes_of(tx, dataset.id)}
        counts = {each.id: _counts(tx, each.id) for each in found}
        names = names_of(tx, [each.created_by for each in found])
    return [
        RecentSync(
            each.id,
            each.created_at,
            names[each.created_by],
            tuple(each.keys),
            each.is_force,
            tuple(sorted(_local(routes[route_id]) for route_id in each.route_ids if route_id in routes)),
            counts[each.id],
        )
        for each in found
    ]


def _dataset(tx: Transaction, name: str) -> _Dataset:
    """The tenant's dataset of this name; raises `LookupError` when there is none."""
    found = tx.fetch_one(_Dataset, _DATASET, {"name": name})
    if found is None:
        raise LookupError(f"no dataset {name}")
    return found


def _requests(tx: Transaction, dataset: _Dataset, request_id: UUID | None, limit: int) -> list[_Request]:
    """The dataset's syncs, newest first: the one `request_id`, or the latest `limit`."""
    return tx.fetch_all(_Request, _REQUESTS, {"dataset_id": dataset.id, "id": request_id, "limit": limit})


@dataclass(frozen=True)
class _Count:
    """How many of a sync's events came to an answer."""

    answer: AnswerKind
    count: int


_COUNTS = """
    SELECT CASE WHEN state = 'done' THEN outcome ELSE state END AS answer, count(*) AS count
    FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s AND sync_request_id = %(id)s
    GROUP BY 1
"""


@dataclass(frozen=True)
class _Block:
    """A block of a delivery's recorded answers."""

    delivery_id: UUID
    data: bytes


_ANSWER_BLOCKS = """
    SELECT delivery_id, data FROM fcon.delivery_answer
    WHERE tenant_id = %(tenant_id)s AND delivery_id = ANY(%(ids)s::uuid[])
"""


def _as_answered(tx: Transaction, sent: Sequence[_Sent]) -> list[_Sent]:
    """Each applied delivery's id as its own recorded answers tell it, never as the delivery's state alone.

    An id with no answer in the delivery was left out (the route held it newer, or sent nothing of
    it); one the destination refused failed (#207). A sync's deliveries carry few ids: an event
    seal's version, or a force push's keys.
    """
    applied = [each.delivery_id for each in sent if each.state == "applied"]
    if not applied:
        return list(sent)
    outcomes: dict[tuple[UUID, str], set[str]] = {}
    for block in tx.fetch_all(_Block, _ANSWER_BLOCKS, {"ids": applied}):
        for answer in decode_records(block.data):
            outcomes.setdefault((block.delivery_id, str(answer.fields["key"])), set()).add(
                str(answer.fields["outcome"])
            )
    return [
        replace(each, state=_answered_state(outcomes.get((each.delivery_id, each.key))))
        if each.state == "applied"
        else each
        for each in sent
    ]


def _answered_state(outcomes: set[str] | None) -> str:
    """What an applied delivery's answers say of an id: sent, left out, or refused."""
    if not outcomes:
        return "left_out"
    return "refused" if outcomes == {"refused"} else "applied"


def _counts(tx: Transaction, request_id: UUID) -> tuple[tuple[AnswerKind, int], ...]:
    """How many of the sync's ids came to each answer, those none came to left out, in `ANSWER_KINDS` order."""
    found = Counter({each.answer: each.count for each in tx.fetch_all(_Count, _COUNTS, {"id": request_id})})
    return tuple((kind, found[kind]) for kind in ANSWER_KINDS if found[kind])


def _answer(  # noqa: PLR0913  # the id, what was found of it, and what its routes and flow say now
    key: str,
    event: _Event | None,
    sent: Sequence[_Sent],
    routes: Mapping[UUID, Route],
    now: datetime,
    *,
    flow_on: bool,
) -> IdAnswer:
    """The id's answer from its event and the deliveries carrying it."""
    on_routes = tuple(
        sorted(
            (_route_answer(routes[each.route_id], each, now) for each in sent if each.route_id in routes), key=_by_name
        )
    )
    is_forced = any(each.is_forced for each in sent)
    if event is None or event.state == "waiting":
        why, next_try = _why_waiting(event, flow_on=flow_on)
        return IdAnswer(key, "waiting", None, why, is_forced, on_routes, next_try)
    if event.state == "set_aside":
        return IdAnswer(key, "set_aside", None, event.set_aside_reason, is_forced, on_routes)
    answer: AnswerKind = event.outcome or "not_found"
    return IdAnswer(key, answer, event.version, None, is_forced, on_routes)


def _by_name(answer: RouteAnswer) -> str:
    """A route's answer sorts by the route's name."""
    return answer.route


def _why_waiting(event: _Event | None, *, flow_on: bool) -> tuple[str, datetime | None]:
    """Why an id waits, and its next try after a failed one: its flow off, its source failed, or being asked."""
    if not flow_on:
        return FLOW_OFF, None
    if event is not None and event.tries > 0 and event.not_before is not None:
        at = event.not_before.astimezone(UTC)
        return f"{SOURCE_FAILED}, tried again at {at:%Y-%m-%d %H:%M} UTC", at
    return BEING_ASKED, None


def _route_answer(route: Route, sent: _Sent, now: datetime) -> RouteAnswer:
    """How far the id got on the route: held for approval, paused while its delivery waits, else as its delivery is."""
    state: RouteState = "held" if sent.is_held else _ROUTE_STATES[sent.state]
    paused_until = route.setting("paused-until")
    if state == "waiting" and paused_until != NONE and datetime.fromisoformat(paused_until) > now:
        return RouteAnswer(_local(route), "paused", datetime.fromisoformat(paused_until))
    return RouteAnswer(_local(route), state)


def _local(route: Route) -> str:
    """The route's name within its package, as an operator ticks it."""
    return route.name.split(".", 1)[-1]
