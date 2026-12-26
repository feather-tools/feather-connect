"""What the tests of a delivery's approval gate share: a destination's host, `Shop`, and a route sent through it.

`Shop` stands for the package host: it shapes orders, says what the shop has, and takes what is
written. `deliver` seals orders into a route and sends them as a sender does.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from server_kit import Ledger, a_catalog, an_order

from fcon_sdk.boundary.delivering import SentPiece
from fcon_sdk.boundary.judging import ShapedBlock
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.changes import Change, ChangeBlock, Outcome, Outcomes, Record
from fcon_sdk.core.keys import idem_key
from fcon_server.delivery import deciding, gate, kept, order, outgoing, recording, resending, sending
from fcon_server.delivery.gate_host import CannotReadError, Written
from fcon_server.delivery.kept import KeptChange
from fcon_server.delivery.order import Started
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, Role

DAY = [{"day": "2026-10-18"}]
PRICE_MOVES = {"approval-rule.price-moves": "amount moves over 30%"}
NO_LIMITS = {"mass-delete-number": "none", "mass-delete-share": "none"}
OVER_TWO = {"mass-delete-number": "2", "mass-delete-share": "none", "mass-delete-least": "1"}

type Shape = Callable[[Change], list[Change]]


def as_it_is(change: Change) -> list[Change]:
    """A route without transforms: an upsert goes as it came, a delete to each piece the route sent."""
    if change.op == "upsert":
        return [change]
    return [replace(change, change_id=each) for each in change.dest_ids]


@dataclass
class Shop:
    """The host of a test's destination: what it has, how the route shapes orders, and what it was written."""

    mask: Redactor = field(default_factory=Redactor)
    shape_of: Shape = as_it_is
    has: Mapping[str, Record | None] | None = None  # by change id; None when it has no `current`
    cannot_read: bool = False
    skips_deletes: bool = False
    says_yes_to: frozenset[str] = frozenset()  # the keys the route's own preconditions say a person must approve
    refuses: set[str] = field(default_factory=set[str])  # the keys it takes no change of
    shaped: int = 0
    reads: int = 0  # how many times `current` was asked
    asked: list[frozenset[str]] = field(default_factory=list[frozenset[str]])
    written: list[ChangeBlock] = field(default_factory=list[ChangeBlock])

    def shape(self, block: ChangeBlock, preconditions: frozenset[str]) -> ShapedBlock:
        self.shaped += 1
        self.asked.append(preconditions)
        undeleted = tuple(each.key for each in block.changes if self.skips_deletes and each.op == "delete")
        made = [piece for each in block.changes if each.key not in undeleted for piece in self.shape_of(each)]
        pieces = tuple(replace(each, idem_key=idem_key(block.block_key, each.change_id)) for each in made)
        held = {each.change_id: preconditions for each in pieces if each.key in self.says_yes_to}
        return ShapedBlock(pieces, undeleted=undeleted, preconditions=held)

    def current(self, block: ChangeBlock) -> Mapping[str, Record | None] | None:
        self.reads += 1
        if self.cannot_read:
            raise CannotReadError("the shop is closed")
        if self.has is None:
            return None
        return {each.change_id: self.has[each.change_id] for each in block.changes if each.change_id in self.has}

    def write(self, block: ChangeBlock) -> Written:
        self.written.append(block)
        pieces = [SentPiece(each.change_id, each.op, each.key, each.record) for each in block.changes]
        outcomes = Outcomes.all_applied(block)
        outcomes.update({each.change_id: Outcome("refused") for each in block.changes if each.key in self.refuses})
        if self.has is not None:
            taken = [each for each in block.changes if each.change_id in self.has and each.key not in self.refuses]
            self.has = {**self.has, **{each.change_id: each.record for each in taken}}
        return Written(pieces, outcomes)

    @property
    def got(self) -> list[tuple[str, str]]:
        """Each change written, as its operation and key, in order."""
        return [(each.op, each.key) for block in self.written for each in block.changes]


type NewRoute = Callable[..., Ledger]


def new_route(store: Store, tenant: Context) -> NewRoute:
    """A maker of a route of a dataset of its own with these settings, its definition's other items as named."""

    def make(settings: Mapping[str, str], **items: object) -> Ledger:
        dataset_id, routes = a_catalog(store, tenant, {"shop": {"settings": dict(settings), **items}})
        return Ledger(store, tenant, dataset_id, routes["shop"])

    return make


def prices(**by_id: str) -> list[dict[str, object]]:
    """An order per id, named as `o1001`, with its amount."""
    return [an_order(int(name.removeprefix("o")), amount=amount) for name, amount in by_id.items()]


def judged(route: Ledger, shop: Shop, attempt: Started, on_held: Callable[[Transaction], None] | None = None) -> Any:
    """What the gate says of the attempt: "held", the gate to send its blocks with, or None."""
    return gate.judged(route.store, route.tenant, attempt, shop, on_held or (lambda _: None))


def send(route: Ledger, shop: Shop, attempt: Started) -> str:
    """Sends the attempt as a sender does, a block nothing judges in one go; gives the delivery's state after."""
    answer = judged(route, shop, attempt)
    if answer == "held":
        return "held"
    for block in route.run(lambda tx: sending.blocks_to_send(tx, attempt)):
        if answer is None:
            at_once(route, shop, attempt, block)
        else:
            answer.send(block)
    route.run(lambda tx: recording.finish(tx, attempt))
    return route.read(attempt.delivery_id).state


def at_once(route: Ledger, shop: Shop, attempt: Started, block: sending.BlockToSend) -> None:
    """Sends a block as a sender does when nothing of it is judged: shaped and written in one go."""

    def read(tx: Transaction) -> tuple[list[sending.Change], ChangeBlock]:
        changes = sending.block_changes(tx, attempt, block.number).changes
        return changes, outgoing.change_block(tx, route.read(attempt.delivery_id), block.number, False, changes)

    changes, to_send = route.run(read)
    pieces = tuple(piece for each in to_send.changes for piece in shop.shape_of(each))
    written = shop.write(replace(to_send, changes=pieces))
    answers = outgoing.answers(changes, written.pieces, written.outcomes)
    route.run(lambda tx: recording.block_done(tx, attempt, block.number, answers))


def deliver(route: Ledger, shop: Shop, *records: dict[str, object], **sealing: Any) -> UUID:
    """Seals the orders and delivers them; gives the delivery."""
    delivery_id = route.seal(*records, **sealing)
    send(route, shop, route.started(delivery_id))
    return delivery_id


@dataclass(frozen=True)
class Waiting:
    key: str
    rule: str | None


def waiting(route: Ledger) -> list[tuple[str, str | None]]:
    query = """SELECT key, rule FROM fcon.waiting_record
        WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND state = 'waiting' ORDER BY key, change_id"""
    found = route.run(lambda tx: tx.fetch_all(Waiting, query, {"route_id": route.route_id}))
    return [(each.key, each.rule) for each in found]


@dataclass(frozen=True)
class Id:
    id: UUID


def kept_changes(route: Ledger) -> list[KeptChange]:
    """Every change kept on the route, by its key and change id."""
    query = """SELECT k.id FROM fcon.kept_change_block k
        JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = k.delivery_id
        WHERE k.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s"""
    ids = [row.id for row in route.run(lambda tx: tx.fetch_all(Id, query, {"route_id": route.route_id}))]
    found = [each for changes in route.run(lambda tx: kept.read(tx, ids)).values() for each in changes]
    return sorted(found, key=lambda each: (each.key, each.change_id))


def waiting_holds(route: Ledger) -> list[UUID]:
    """The route's holds nobody has decided, oldest first."""
    query = """SELECT id FROM fcon.hold
        WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s AND state = 'waiting' ORDER BY created_at, id"""
    return [row.id for row in route.run(lambda tx: tx.fetch_all(Id, query, {"id": route.route_id}))]


def approver(route: Ledger) -> Caller:
    """A person who may decide the holds of the route's tenant."""
    return Caller(replace(route.tenant, reason="fine"), Role.OPERATOR, may_decide_holds=True)


def approve(route: Ledger) -> UUID | None:
    """An approver lets the route's one waiting hold go; gives the delivery that made, if any."""
    [hold_id] = waiting_holds(route)
    return deciding.decide(route.store, approver(route), hold_id, approve=True, reason="fine").made


def reject(route: Ledger) -> None:
    """An approver rejects the route's one waiting hold."""
    [hold_id] = waiting_holds(route)
    deciding.decide(route.store, approver(route), hold_id, approve=False, reason="mistyped")


def resend_all(route: Ledger) -> None:
    """An operator sends every record set aside on the route again."""
    query = """SELECT id FROM fcon.set_aside_record
        WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s AND state = 'open'"""
    for row in route.run(lambda tx: tx.fetch_all(Id, query, {"id": route.route_id})):
        route.run(lambda tx, each=row.id: resending.resend(tx, each))


def deliver_all(route: Ledger, shop: Shop) -> None:
    """Sends every delivery of the route that can go, oldest first, those made meanwhile too, as a sender's runs do."""
    while found := route.run(lambda tx: order.startable(tx, route.route_id)):
        for delivery_id in found:
            send(route, shop, route.started(delivery_id))


@dataclass(frozen=True)
class Matched:
    matched_by_rule: dict[str, int]


def matched(route: Ledger, delivery_id: UUID) -> dict[str, int]:
    query = "SELECT matched_by_rule FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
    found = route.run(lambda tx: tx.fetch_one(Matched, query, {"id": delivery_id}))
    assert found is not None
    return found.matched_by_rule
