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
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from uuid import UUID

from fcon_sdk.changes import Op, Record
from fcon_sdk.core.gate import (
    AnyOf,
    FlowCode,
    MassDelete,
    Moves,
    NoRecord,
    Off,
    OutOfBounds,
    Piece,
    Rule,
    Sent,
    read_rule,
)
from fcon_sdk.core.gate_judging import Apart, Holdings, Tally, asks
from fcon_sdk.core.gate_policy import BY_SLICE, LIMITS, RULE, Policy, Required, limit_lines, read_limits
from fcon_server.catalog.approval_settings import RouteApproval, refuse_what_cannot_apply
from fcon_server.catalog.known_settings import Kind, UnknownSettingError, check
from fcon_server.catalog.operator_settings import read_version_of, rule_versions_of
from fcon_server.data.blocks import decode_records
from fcon_server.data.masking import personal_of
from fcon_server.delivery.browsing import route_in_code
from fcon_server.delivery.holdings import referenced_by_slice
from fcon_server.delivery.last_sent import TAKEN, UNDONE, known_record
from fcon_server.delivery.routes import Route, dataset_of, route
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
    """How many of the changes a rule, or the limits, would have held; None when it is not known, or not said.

    `not_compared` counts those it could not be told of: what the destination had is no longer kept.
    `is_withheld` marks a count this caller may not have: one limit after another, it would tell a value
    that may be personal. `is_unseen` marks a rule about a field that no change read sends.
    """

    changes: int | None
    not_compared: int = 0
    is_withheld: bool = False
    is_unseen: bool = False

    def plus(self, changes: int, not_compared: int) -> WouldHold:
        """These with a delivery's more."""
        return replace(self, changes=(self.changes or 0) + changes, not_compared=self.not_compared + not_compared)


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
    `limits` the mass-delete limits in force together, `tried` the value typed. `any_of` gives what
    `any new`, `any update` and `any delete` would each have held, in force or not, and `flow_code`
    what each of the flow's own preconditions matched, by its rule's name, switched off or not.
    `fields` are the names of the fields the changes read send; None when this caller may not be told
    them apart, on a dataset with personal fields. `rule_versions` gives the version of the operator's
    value of each rule, cleared ones too, for a form that may set them to send back.
    """

    read: int
    sent: int
    rules: Mapping[str, WouldHold]
    limits: WouldHold
    tried: Tried | None = None
    any_of: Mapping[Sent, WouldHold] = field(default_factory=dict[Sent, WouldHold])
    flow_code: Mapping[str, WouldHold] = field(default_factory=dict[str, WouldHold])
    fields: frozenset[str] | None = frozenset()
    rule_versions: Mapping[str, int] = field(default_factory=dict[str, int])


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
        look = _Look(found.policy, past, _matched(tx, found.id, since), _may_count_values(tx, caller, found))
        version = 0 if typed is None else read_version_of(tx, found.id, typed.setting)
        rule_versions = rule_versions_of(tx, found.id)
    rules, limits, would_hold = look.of("" if typed is None else typed.setting, value or "")
    tried = None if typed is None or value is None else Tried(typed.setting, value, would_hold, version)
    any_of: dict[Sent, WouldHold] = {what: rules.pop(_ANY + what) for what in _SENT}
    flow_code = {
        name.removeprefix(RULE): look.flow_code(name.removeprefix(RULE))
        for name, line in found.code.items()
        if name.startswith(RULE) and isinstance(read_rule(str(line)), FlowCode)
    }
    fields = look.fields_sent() if look.may_count_values else None
    return LastWeek(read, sent, rules, limits, tried, any_of, flow_code, fields, rule_versions)


def _may_count_values(tx: Transaction, caller: Caller, found: Route) -> bool:
    """Whether the caller may be told how many changes are past a limit of a rule.

    Someone who may not see personal data could find a value with limits close to each other. What a
    transform calls a field is not known here, so on a dataset with personal fields no field is told apart.
    """
    if caller.may_see_personal_data or found.dataset_id is None:
        return True
    personal = personal_of(tx, found.dataset_id, dataset_of(tx, found.dataset_id).key_field)
    return not personal.fields and not personal.is_unreadable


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


_IN_FORCE, _TYPED = "in force", "typed"  # name the limits, and the value typed, while they are counted
_ANY = "any "  # names `any new`, `any update` and `any delete` while they are counted, in force or not
_SENT: tuple[Sent, ...] = ("new", "update", "delete")
# Counts a delivery's deletes for any limits, and judges nothing by itself.
NOTHING_WAITS = Policy("exceptions", BY_SLICE, MassDelete(number=None, percent=None), limits_required=False, rules={})


@dataclass(frozen=True)
class _Look:
    """The deliveries looked back at, the route's policy now, what each rule matched as they were judged, and the caller's right."""

    policy: Policy
    past: Sequence[_Past]
    matched: Mapping[str, int]
    may_count_values: bool

    def of(self, setting: str, value: str) -> tuple[dict[str, WouldHold], WouldHold, WouldHold]:
        """What each rule in force would have held, by its setting; the limits in force; and `value` typed for `setting`."""
        rules: dict[str, Rule] = {RULE + name: each.rule for name, each in self.policy.rules.items()}
        rules |= {_ANY + what: AnyOf(what) for what in _SENT}
        limits = {_IN_FORCE: self.policy.limits}
        if setting.startswith(RULE):
            rules[_TYPED] = read_rule(value)
        elif setting:
            limits[_TYPED] = read_limits({**limit_lines(self.policy.limits), setting: value})
        by_rule, by_limits = _counted(self.past, self._judged(rules), limits, self.policy.group)
        fields = self.fields_sent()
        told = {
            key: self._told(setting if key == _TYPED else key, rule, by_rule.get(key), fields)
            for key, rule in rules.items()
        }
        typed = told.pop(_TYPED, None) or by_limits.get(_TYPED, WouldHold(None))
        return told, by_limits[_IN_FORCE], typed

    def _judged(self, rules: Mapping[str, Rule]) -> dict[str, Rule]:
        """The rules to count: not the flow's own code, which can't be asked, nor one whose count the caller may not have."""
        return {
            key: rule
            for key, rule in rules.items()
            if not isinstance(rule, FlowCode) and (self.may_count_values or not isinstance(rule, Moves | OutOfBounds))
        }

    def _told(self, setting: str, rule: Rule, counted: WouldHold | None, fields: Collection[str]) -> WouldHold:
        """What is said of a rule: its count; for the flow's own code, what it matched as the deliveries were judged."""
        if isinstance(rule, FlowCode):
            return self.flow_code(setting.removeprefix(RULE))
        is_unseen = not isinstance(rule, AnyOf | Off) and bool(fields) and rule.field not in fields
        return replace(counted or WouldHold(None, is_withheld=True), is_unseen=is_unseen)

    def flow_code(self, name: str) -> WouldHold:
        """What the flow's own precondition `name` matched as the deliveries were judged; not known when it wasn't asked."""
        return WouldHold(self.matched.get(name, 0 if name in asks(self.policy) else None))

    def fields_sent(self) -> frozenset[str]:
        """The names of the fields the changes read send."""
        pieces = (piece for delivery in self.past for _, piece in delivery.pieces)
        return frozenset(name for piece in pieces for name in piece.record or {})


def _counted(
    past: Sequence[_Past], rules: Mapping[str, Rule], limits: Mapping[str, MassDelete], group: str
) -> tuple[dict[str, WouldHold], dict[str, WouldHold]]:
    """What each of the rules, and each of the limits, would have held of the deliveries, looked at once; by their names here."""
    by_rule = dict.fromkeys(rules, WouldHold(0))
    by_limits = dict.fromkeys(limits, WouldHold(0))
    for delivery in past:
        apart = Apart(rules, group, replaces_slices=delivery.replaces)
        tally = Tally(NOTHING_WAITS, replaces_slices=delivery.replaces)
        for key, piece in delivery.pieces:
            apart.add(key, piece)
            tally.add(key, piece)
        for name, held in apart.held(delivery.held).items():
            by_rule[name] = by_rule[name].plus(held.changes, held.not_compared)
        for name, each in limits.items():
            by_limits[name] = by_limits[name].plus(*_held_of(each, delivery, tally))
    return by_rule, by_limits


def _held_of(limits: MassDelete, delivery: _Past, tally: Tally) -> tuple[int, int]:
    """How many changes of the delivery the limits alone would have held, and how many they can't be told of."""
    if limits.ways() and delivery.held.count is None:
        return 0, len(delivery.pieces)
    if tally.why_mass_delete(limits, delivery.held) is None:
        return 0, 0
    if delivery.replaces:  # it waits whole, with the records it leaves out
        return len(delivery.pieces) + len(tally.removed(delivery.held)), 0
    return sum(piece.op == "delete" for _, piece in delivery.pieces), 0
