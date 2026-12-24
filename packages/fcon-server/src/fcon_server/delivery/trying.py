"""What a route's rules and mass-delete limits would have held of its last 7 days, a value typed included (dashboard-pages, decision 13).

An operator sees what a rule would do before saving it (spec: approvals). The changes the route sent
are read back from the ledger, the newest `MOST_CHANGES` at most, and judged by the gate's own
functions (`fcon_sdk.core.gate_judging`), each delivery as it would have been: every change beside
what the destination had just before it (`sent_before`), a mass delete out of the records the slice
had then. Each rule is judged alone, whatever the route's mode. A change held and never approved was
not sent, so it is not among them.

The flow's own precondition runs only in its package's code: its number is the count each delivery
kept as it was judged. For an operator or above. Writes nothing, and what it gives holds counts,
never a record's key or value.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from fcon_sdk.changes import Op, Record
from fcon_sdk.core.gate import Changes, FlowCode, MassDelete, Moves, NoRecord, Piece, Rule, read_rule, why_held
from fcon_sdk.core.gate_judging import Holdings, Tally, asks, judge
from fcon_sdk.core.gate_policy import LIMITS, RULE, NamedRule, Policy, Required, limit_lines, read_limits
from fcon_server.catalog.approval_settings import RouteApproval, refuse_what_cannot_apply
from fcon_server.catalog.known_settings import Kind, UnknownSettingError, check
from fcon_server.catalog.operator_settings import read_version_of
from fcon_server.data.blocks import decode_records
from fcon_server.delivery.browsing import route_in_code
from fcon_server.delivery.holdings import referenced_by_slice
from fcon_server.delivery.last_sent import TAKEN, UNDONE, known_record
from fcon_server.delivery.routes import Route, route
from fcon_server.delivery.sent_before import Held, SentAt, records_before, slice_before
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

DAYS = 7
MOST_CHANGES = 20_000  # changes one look reads, the newest


@dataclass(frozen=True)
class Typed:
    """A value typed for a setting, not saved."""

    setting: str
    value: str


@dataclass(frozen=True)
class WouldHold:
    """How many of the changes a rule, or the limits, would have held; None when it is not known.

    `not_compared` counts those it could not be told of: what the destination had is no longer kept.
    """

    changes: int | None
    not_compared: int = 0


@dataclass(frozen=True)
class Tried:
    """A value typed: in its canonical spelling, what it would have held, and the version to save it at."""

    setting: str
    value: str
    would_hold: WouldHold
    read_version: int


@dataclass(frozen=True)
class LastWeek:
    """The changes a route sent in its last 7 days, as its rules would have judged them.

    The newest `read` of the `sent` changes were judged. `rules` gives each rule in force by its setting,
    `limits` the mass-delete limits in force together, `tried` the value typed.
    """

    read: int
    sent: int
    rules: Mapping[str, WouldHold]
    limits: WouldHold
    tried: Tried | None = None


def last_week(store: Store, caller: Caller, name: str, typed: Typed | None) -> LastWeek:
    """What the rules and limits of the route `name` would have held of its last 7 days, and the value `typed`, if any.

    For an operator or above. Raises `NotFoundError` when the code declares no such route, and for a
    value that could not be saved what saving it would raise: a `SettingRefusedError`.
    """
    require(store, caller, Action.SEE_DELIVERIES)
    with store.transaction(caller.context) as tx:
        found = route(tx, route_in_code(tx, name).id)
        value = None if typed is None else _checked(found, typed)
        since = tx.now() - timedelta(days=DAYS)
        read, sent, deliveries = _read(tx, found.id, since)
        past = _replaced(tx, found.id, deliveries) if found.replaces_slices else _changed(tx, found, deliveries)
        looked = _Look(found.policy, past, _matched(tx, found.id, since))
        tried = None
        if typed is not None and value is not None:
            version = read_version_of(tx, found.id, typed.setting)
            tried = Tried(typed.setting, value, looked.of_value(typed.setting, value), version)
    return LastWeek(
        read,
        sent,
        {RULE + name: looked.of_rule(name, each.rule) for name, each in found.policy.rules.items()},
        looked.of_limits(found.policy.limits),
        tried,
    )


def _checked(found: Route, typed: Typed) -> str:
    """The value typed in its canonical spelling, once it is one that could be saved; only a rule or a limit is tried."""
    if typed.setting not in LIMITS and not typed.setting.startswith(RULE):
        raise UnknownSettingError(Kind.ROUTE, typed.setting)
    value = check(Kind.ROUTE, typed.setting, typed.value)
    approval = RouteApproval(found.code, found.operator, Required.from_json(found.approval_required))
    refuse_what_cannot_apply(approval, typed.setting, value)
    return value


# -- the changes sent --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Block:
    """A block of answers, without its data: `upto` counts the changes from the newest on, this block's included."""

    id: UUID
    delivery_id: UUID
    partition_id: UUID
    is_state: bool
    at: datetime
    blocks: int
    upto: int
    sent: int


# The newest block is always given, so that how many were sent is known when it alone is too big to read.
_BLOCKS = """
    SELECT id, delivery_id, partition_id, is_state, at, blocks, upto, sent FROM (
        SELECT a.id, a.delivery_id, d.partition_id, d.content = 'state' AS is_state, a.created_at AS at, a.row_count,
            count(*) OVER (PARTITION BY a.delivery_id) AS blocks,
            (sum(a.row_count) OVER (ORDER BY a.created_at DESC, a.id DESC))::bigint AS upto,
            (sum(a.row_count) OVER ())::bigint AS sent
        FROM fcon.delivery d
        JOIN fcon.delivery_answer a ON a.tenant_id = %(tenant_id)s AND a.delivery_id = d.id
        WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.state <> ALL(%(undone)s)
            AND a.created_at >= %(since)s
    ) found
    WHERE upto <= %(most)s OR upto = row_count ORDER BY at, id
"""


@dataclass(frozen=True)
class _Data:
    """A block's bytes."""

    data: bytes


_DATA = "SELECT data FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class _Sent:
    """A change as it was sent, and whether the destination took it."""

    change_id: str
    key: str
    op: Op
    record: Record | None = field(repr=False)
    is_taken: bool

    def beside(self, current: Record | NoRecord) -> tuple[str, Piece]:
        """The change's key and the change as the gate judges it, `current` being what was there."""
        return self.key, Piece(self.op, self.record, current)


@dataclass
class _Delivery:
    """A delivery as far as it was read: its slice, whether it replaces it, from when, how many blocks it has, and its changes."""

    place: SentAt
    is_state: bool
    blocks: int
    read: int = 0
    changes: list[_Sent] = field(default_factory=list[_Sent], repr=False)

    @property
    def taken(self) -> Iterable[_Sent]:
        """The changes the destination took."""
        return (each for each in self.changes if each.is_taken)


def _read(tx: Transaction, route_id: UUID, since: datetime) -> tuple[int, int, list[_Delivery]]:
    """How many changes were read, how many the route sent since then, and its deliveries read, oldest first."""
    params = {"route_id": route_id, "undone": sorted(UNDONE), "since": since, "most": MOST_CHANGES}
    deliveries: dict[UUID, _Delivery] = {}
    read = sent = 0
    for block in tx.fetch_all(_Block, _BLOCKS, params):
        sent = block.sent
        kept = tx.fetch_one(_Data, _DATA, {"id": block.id}) if block.upto <= MOST_CHANGES else None
        if kept is None:
            continue
        place = SentAt(block.delivery_id, block.partition_id, block.at)
        delivery = deliveries.setdefault(block.delivery_id, _Delivery(place, block.is_state, block.blocks))
        delivery.read += 1
        read = max(read, block.upto)
        delivery.changes += _sent_in(kept.data)
    return read, sent, list(deliveries.values())


def _sent_in(data: bytes) -> list[_Sent]:
    """The changes a block of answers holds, but for the deletes the destination skips, which are never sent."""
    return [
        _Sent(
            str(answer["change_id"]),
            str(answer["key"]),
            answer["op"],
            known_record(str(answer["payload"])) if answer["op"] == "upsert" else None,
            answer["outcome"] in TAKEN,
        )
        for answer in (each.fields for each in decode_records(data))
        if answer["outcome"] != "skipped"
    ]


# -- each delivery as it met the destination ---------------------------------------------------


@dataclass(frozen=True)
class _Past:
    """A delivery as the gate would judge it: its pieces by their records' keys, and what the slice had."""

    pieces: Sequence[tuple[str, Piece]] = field(repr=False)
    held: Holdings
    replaces: bool = False


def _changed(tx: Transaction, found: Route, deliveries: Sequence[_Delivery]) -> list[_Past]:
    """The deliveries of a route that sends changes, each change beside what was there then."""
    first: dict[str, SentAt] = {}
    for delivery in deliveries:
        for each in delivery.changes:
            first.setdefault(each.change_id, delivery.place)
    there = records_before(tx, found.id, first)
    pieces: list[list[tuple[str, Piece]]] = []
    added: list[int] = []
    for delivery in deliveries:
        pieces.append([each.beside(there[each.change_id]) for each in delivery.changes])
        new = {each.key for each in delivery.taken if each.record is not None and _is_new(there[each.change_id])}
        gone = {each.key for each in delivery.taken if each.record is None and not _is_new(there[each.change_id])}
        added.append(len(new) - len(gone))
        there.update({each.change_id: each.record or NoRecord.NOT_THERE for each in delivery.taken})
    counts = referenced_by_slice(tx, found.id, {each.place.partition_id for each in deliveries})
    past: list[_Past] = []
    for delivery, judged, more in zip(reversed(deliveries), reversed(pieces), reversed(added), strict=True):
        counts[delivery.place.partition_id] -= more  # back from what is there now to what was there then
        past.append(_Past(judged, Holdings(max(counts[delivery.place.partition_id], 0))))
    return past[::-1]


def _is_new(current: Record | NoRecord) -> bool:
    """Whether the destination had no such record."""
    return current is NoRecord.NOT_THERE


def _replaced(tx: Transaction, route_id: UUID, deliveries: Sequence[_Delivery]) -> list[_Past]:
    """The deliveries of a route that replaces whole slices, each beside the slice as it was then."""
    slices: dict[UUID, dict[str, Held] | None] = {}
    past: list[_Past] = []
    for delivery in deliveries:
        partition_id = delivery.place.partition_id
        if partition_id not in slices:
            slices[partition_id] = slice_before(tx, route_id, partition_id, delivery.place.at)
        was, is_part = slices[partition_id], delivery.read < delivery.blocks
        past.append(
            _Past(
                [each.beside(_in_slice(was, each.change_id)) for each in delivery.changes],
                Holdings(None) if was is None or is_part else _held(was.values()),
                replaces=delivery.is_state,
            )
        )
        slices[partition_id] = None if is_part else _slice_after(was, delivery)
    return past


def _in_slice(was: Mapping[str, Held] | None, change_id: str) -> Record | NoRecord:
    """What the slice had of the change's record."""
    if was is None:
        return NoRecord.NOT_KNOWN
    return was[change_id].record if change_id in was else NoRecord.NOT_THERE


def _held(records: Collection[Held]) -> Holdings:
    """The slice as a mass delete is counted out of it: its source records."""
    keys = frozenset(each.key for each in records)
    return Holdings(len(keys), keys)


def _slice_after(was: Mapping[str, Held] | None, delivery: _Delivery) -> dict[str, Held] | None:
    """What the slice had once the delivery was applied: what it sent, over what was there when it replaces nothing."""
    if was is None and not delivery.is_state:
        return None
    after = {} if was is None or delivery.is_state else dict(was)
    for each in delivery.taken:
        if each.record is None:
            after.pop(each.change_id, None)
        else:
            after[each.change_id] = Held(each.key, each.record)
    return after


# -- what is held of them ----------------------------------------------------------------------


@dataclass(frozen=True)
class _Matched:
    """How many changes a rule matched as the deliveries were judged, by the rule's name."""

    rule: str
    changes: int


_MATCHED = """
    SELECT m.key AS rule, sum(m.value::bigint)::bigint AS changes
    FROM fcon.delivery d CROSS JOIN LATERAL jsonb_each_text(d.matched_by_rule) m
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.created_at >= %(since)s
    GROUP BY m.key
"""


def _matched(tx: Transaction, route_id: UUID, since: datetime) -> dict[str, int]:
    """How many changes each rule matched as the route's deliveries since then were judged."""
    found = tx.fetch_all(_Matched, _MATCHED, {"route_id": route_id, "since": since})
    return {each.rule: each.changes for each in found}


NO_LIMITS = MassDelete(number=None, percent=None)


@dataclass(frozen=True)
class _Look:
    """The deliveries looked back at, the route's policy now, and what each rule matched as they were judged."""

    policy: Policy
    past: Sequence[_Past]
    matched: Mapping[str, int]

    def of_value(self, setting: str, value: str) -> WouldHold:
        """What a rule's or a limit's value would have held, the other limits as they are in force."""
        if setting.startswith(RULE):
            return self.of_rule(setting.removeprefix(RULE), read_rule(value))
        return self.of_limits(read_limits({**limit_lines(self.policy.limits), setting: value}))

    def of_rule(self, name: str, rule: Rule) -> WouldHold:
        """What the rule alone would have held; for the flow's own code, what it matched as the deliveries were judged."""
        if isinstance(rule, FlowCode):
            is_asked = name in asks(self.policy)
            return WouldHold(self.matched.get(name, 0 if is_asked else None))
        return self._held_by(NO_LIMITS, {name: NamedRule(rule, is_required=False)})

    def of_limits(self, limits: MassDelete) -> WouldHold:
        """What the mass-delete limits alone would have held."""
        return self._held_by(limits, {})

    def _held_by(self, limits: MassDelete, rules: Mapping[str, NamedRule]) -> WouldHold:
        """What a policy of only these limits and rules would have held."""
        policy = Policy("exceptions", self.policy.group, limits, limits_required=False, rules=rules)
        held = not_compared = 0
        for delivery in self.past:
            if limits.ways() and delivery.held.count is None:
                not_compared += len(delivery.pieces)
                continue
            told = [(key, piece) for key, piece in delivery.pieces if not _is_untold(policy, piece)]
            not_compared += len(delivery.pieces) - len(told)
            held += _held_of(policy, delivery, told)
        return WouldHold(held, not_compared)


def _is_untold(policy: Policy, piece: Piece) -> bool:
    """Whether a rule would hold the piece only because what the destination had is no longer known."""
    return piece.current is NoRecord.NOT_KNOWN and any(
        isinstance(each.rule, Moves | Changes) and why_held(name, each.rule, piece) is not None
        for name, each in policy.rules.items()
    )


def _held_of(policy: Policy, delivery: _Past, pieces: Sequence[tuple[str, Piece]]) -> int:
    """How many changes of the delivery the policy holds, those a replacement leaves out counted when it waits whole."""
    tally = Tally(policy, replaces_slices=delivery.replaces)
    for key, piece in pieces:
        tally.add(key, piece)
    verdict = tally.verdict(delivery.held)
    if verdict.is_whole:
        return len(pieces) + len(tally.removed(delivery.held))
    return sum(judge(policy, verdict, piece, clears_absent=delivery.replaces).waits for _, piece in pieces)
