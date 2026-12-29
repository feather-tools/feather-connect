"""`fcon data deliver <route>`: a developer's tool that sends a route's deliveries in its own process, without a worker.

On workers, the deliver task does this (`fcon_server.worker.deliveries`, engine-tasks decision 9);
the two never send one delivery at once, as the attempt's lease refuses the second.

It loads the project's declarations as `fcon run` does, takes the route's destination, and works
every delivery of the route that may start, oldest first (one another sender holds is waited for until
its lease passes: a sender killed part-way leaves it so), after releasing the route's children
whose parent arrived and setting aside those past the route's `parent-wait-limit`. What waits for a
person is judged first, as on a worker (`fcon_server.delivery.gate`, here through `InProcess`): a
delivery held whole is said to be held, and nothing of it is sent. Where nothing is judged, for each block
not done: it records the block as started, runs the route's transforms on its source changes as
the package host does (`fcon_sdk.core.route_pieces`), their lookups answered as the delivery
pinned them (route-transforms, decision 4), asks a "search_first" destination's `find()`
about the pieces an earlier attempt may have sent, writes the rest (or reverses them, for a
delivery being reversed) while a timer on a connection of its own renews the attempt's lease,
then records each piece's answer and the piece sent. A passing error (a `Retry`, a connection's, the database busy or unreachable, or a row changed
meanwhile) counts as a try and leaves the delivery applying for the next run;
`fc.Fail` or any other error fails it. Every stored text is cleaned of the project's secret values.
A destination whose package signs in is signed in once, in this process, before any delivery
starts, and given only what its calls send (`project.local_sign_in`); a failed sign-in
stops the command.

The database's address leaves the environment before package code is imported (convention 16).
"""

import logging
import os
import time
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Self, TextIO
from uuid import UUID

import psycopg

from fcon_cli import problems
from fcon_cli.data import ACTOR, printable
from fcon_cli.problems import ProblemError
from fcon_cli.project.declared_checks import secret_names
from fcon_cli.project.findings import Report, UsedWronglyError
from fcon_cli.project.layout import Project, importing, load, require_root, run_values, secret_values
from fcon_cli.project.local_sign_in import hidden_texts, sign_in
from fcon_cli.services import open_store
from fcon_cli.settings import DatabaseSettings, sign_in_allow_http
from fcon_sdk import Destination, FlowCodeError, import_declarations
from fcon_sdk.boundary.context import masked
from fcon_sdk.boundary.delivering import SentPiece
from fcon_sdk.boundary.judging import ShapedBlock
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.boundary.signing_in import TaskSignIn
from fcon_sdk.boundary.web import WebClient
from fcon_sdk.changes import Change, ChangeBlock, Fail, Outcomes, Record, Retry
from fcon_sdk.connectors import Lookup, implements
from fcon_sdk.core.current_values import current_values
from fcon_sdk.core.preconditions import declared, saying_yes
from fcon_sdk.core.route_pieces import RouteShaping, shaped
from fcon_sdk.core.sending import outcomes_of
from fcon_sdk.declarations import Route
from fcon_sdk.engine.context import settings_for
from fcon_sdk.settings import Settings
from fcon_server.data import lookups
from fcon_server.data.lookups import DatasetLookup, PinnedLookups
from fcon_server.data.snapshot import SnapshotError
from fcon_server.delivery import gate, ledger, listing, operating, order, outgoing, parents, recording, sending
from fcon_server.delivery.gate_host import CannotReadError, Written
from fcon_server.delivery.ledger import Delivery, DeliveryState, StateMoveError
from fcon_server.delivery.order import LEASE, Started
from fcon_server.delivery.recording import ErrorKind
from fcon_server.store.context import Context
from fcon_server.store.errors import BusyError, ChangedBySomeoneElseError
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store
from fcon_server.users.tenant import request_tenant

DATABASE_SETTINGS = "FCON_DATABASE"  # the settings that leave the environment before package code is imported
SOME_FAILED = 1  # the exit code when a delivery failed
UNSHAPED = RouteShaping((), (), "")  # a route without transforms: it sends each change as it is


class DestinationContext:
    """The `ctx` a route's transforms and destination get: settings in force, a logger by the route's name, the clock, lookups.

    Its web client, `http`, makes signed-in calls with `sign_in`, for a destination whose connection signs in.
    """

    def __init__(self, settings: Settings | None, name: str, sign_in: TaskSignIn | None = None) -> None:
        self.settings = settings
        self.log = logging.getLogger(f"fcon.flow.{name}")
        self.cancelled = False
        self.http = WebClient(sign_in)
        self._lookups: PinnedLookups | None = None

    def clock(self) -> datetime:
        """The time now, in UTC."""
        return datetime.now(UTC)

    def looking_up(self, lookups: PinnedLookups) -> Self:
        """This context, set to answer lookups as the delivery being sent pinned them."""
        self._lookups = lookups
        return self

    def lookup(self, name: str) -> Lookup:
        """The dataset `name`'s records by key, as the delivery being sent pinned it (route-transforms, decision 4).

        Raises `KeyError`, a programming error of the transform, outside a delivery.
        """
        if self._lookups is None:
            raise KeyError(f"no dataset {name} to look up outside a delivery")
        return DatasetLookup(self._lookups, name)


@dataclass(frozen=True)
class Sender:
    """What sends the route's blocks: its destination, the destination's context, the masker of secrets, how it shapes."""

    destination: Destination
    ctx: DestinationContext
    mask: Redactor
    shaping: RouteShaping = UNSHAPED
    package: str = ""  # the project's package, whose datasets its transforms look up
    route: Route | None = None  # as the flow declares it, for its own preconditions


@dataclass(frozen=True)
class Session:
    """A run of `fcon data deliver`: the store, the command's context, and the route's sender."""

    store: Store
    context: Context
    sender: Sender


def _context() -> Context:
    """The command's context: `system:fcon-data` in the request's tenant."""
    return Context(tenant_id=request_tenant(), actor=ACTOR, request_id=f"cli-{new_id()}")


def _forget_database(environ: MutableMapping[str, str]) -> None:
    """Takes the database's settings out of the environment, so package code never reads them."""
    for name in [each for each in environ if each.startswith(DATABASE_SETTINGS)]:
        del environ[name]


def load_sender(folder: Path, name: str, environ: Mapping[str, str]) -> Sender:
    """The sender of the route `name` (in full) declared by the project in `folder`, signed in if its destination signs in.

    Raises `ProblemError` when the project cannot be loaded, declares no such route, or its
    destination cannot sign in.
    """
    report = Report("deliver")
    try:
        project = load(require_root(folder), report)
    except UsedWronglyError as err:
        raise ProblemError(problems.project_not_loaded(str(folder), err.finding.message)) from None
    if not report.ok or not project.package:
        reason = "; ".join(finding.message for finding in report.findings) or "it names no package"
        raise ProblemError(problems.project_not_loaded(str(folder), reason))
    try:
        with importing(project):
            declarations = import_declarations(project.module)
    except FlowCodeError as err:
        raise ProblemError(problems.project_not_loaded(str(folder), err.message)) from None
    found = next(
        (
            (flow, route)
            for flow in declarations.flows
            for route in flow.routes
            if f"{project.package}.{route.local_name}" == name
        ),
        None,
    )
    if found is None:
        raise ProblemError(problems.route_not_in_project(name, str(folder)))
    flow, route = found
    shaping = RouteShaping.of(route, route.connector, flow.dataset.key_field)
    return replace(_sender(project, route.local_name, route.connector, environ, shaping), route=route)


def _sender(
    project: Project,
    local: str,
    destination: Destination,
    environ: Mapping[str, str],
    shaping: RouteShaping = UNSHAPED,
) -> Sender:
    """The sender of the destination, its settings resolved and its sign-in got as `fcon run` does, shaping as the route does.

    Its masker hides the run's secrets, the access token and a password as it is sent.

    Raises `ProblemError` when the destination cannot sign in.
    """
    secrets = secret_values(secret_names(destination), project, environ)
    values = run_values(project).get(local, {})
    try:
        signed = sign_in(destination, values, secrets, allow_http=sign_in_allow_http(environ))
    except FlowCodeError as err:
        raise ProblemError(problems.destination_not_signed_in(local, err.message)) from None
    context = DestinationContext(settings_for(destination, values, secrets), local, signed)
    hidden = [*secrets.values(), *hidden_texts(signed)]
    return Sender(destination, context, Redactor(hidden), shaping, project.package)


def deliver(settings: DatabaseSettings, name: str, folder: Path, out: TextIO) -> int:
    """`fcon data deliver <route> --project <folder>`: works the route's deliveries; gives the exit code.

    0 when nothing failed, 1 when a delivery failed. Raises `ProblemError` for a route the
    catalog or the project does not have.
    """
    printable(out)
    store = open_store(settings)
    context = _context()
    with store.transaction(context) as tx:
        try:
            route_id = listing.route_id(tx, name)
        except LookupError:
            raise ProblemError(problems.no_such_route(name)) from None
    _forget_database(os.environ)
    sender = load_sender(folder, name, os.environ)
    with store.transaction(context) as tx:
        parents.expire_waiting_children(tx, route_id)
        parents.release_ready_children(tx, route_id)
        found = order.startable(tx, route_id)
    failed = False
    for delivery_id in found:
        answer = _start(store, context, delivery_id, out)
        if not isinstance(answer, Started):
            continue
        delivery, state = work(Session(store, context, sender), answer)
        print(f"{delivery.kind} delivery {delivery.id}, commit {delivery.commit_number}: {state}", file=out)
        failed = failed or state == "failed"
    return SOME_FAILED if failed else 0


def _start(store: Store, context: Context, delivery_id: UUID, out: TextIO) -> object:
    """Starts the delivery; one another sender holds is waited for until its lease passes, as after a crash.

    One another runner finished since it was listed gives None; one whose slice can no longer be
    read is said on `out` and gives None: the route's other deliveries are worked all the same.
    """
    deadline = time.monotonic() + LEASE.total_seconds() * 2
    while True:
        try:
            with store.transaction(context) as tx:
                answer = order.start(tx, delivery_id)
        except StateMoveError:
            return None
        except SnapshotError as err:
            print(f"delivery {delivery_id}: {err}", file=out)
            return None
        if not isinstance(answer, order.BeingDelivered) or time.monotonic() > deadline:
            return answer
        time.sleep(LEASE.total_seconds() / 10)


@dataclass(frozen=True)
class InProcess:
    """The route's package, called in this process, as the approval gate asks it: a `fcon_server.delivery.gate_host.GateHost`."""

    sender: Sender
    pinned: PinnedLookups

    @property
    def mask(self) -> Redactor:
        """What masks the project's secret values."""
        return self.sender.mask

    def shape(self, block: ChangeBlock, preconditions: frozenset[str]) -> ShapedBlock:
        """The pieces the route's transforms make of the block, and which of its own preconditions hold each."""
        ctx = self.sender.ctx.looking_up(self.pinned)
        made = shaped(block, self.sender.shaping, ctx)
        asked = {} if self.sender.route is None else declared(self.sender.route, sorted(preconditions))
        said = {piece.change_id: saying_yes(asked, piece, ctx) for piece in made.sent}
        return ShapedBlock(made.sent, made.skipped, made.undeleted, said)

    def current(self, block: ChangeBlock) -> Mapping[str, Record | None] | None:
        """What the destination has of the block's pieces, None when it can't say; raises `CannotReadError`."""
        if not implements(self.sender.destination, "current"):
            return None
        try:
            return current_values(self.sender.destination, self.sender.ctx, block.changes)
        except Exception as err:  # noqa: BLE001 - whatever stops the read, nothing is known: the gate says what follows
            raise CannotReadError(_reason(err)) from None

    def write(self, block: ChangeBlock) -> Written:
        """Writes the block's pieces as they are."""
        outcomes = outcomes_of(self.sender.destination, self.sender.ctx, block, reversing=False)
        return Written([_masked_piece(self.mask, piece) for piece in block.changes], outcomes)


def work(session: Session, attempt: Started) -> tuple[Delivery, DeliveryState]:
    """Sends the started delivery's blocks not done and finishes it, or records why it stopped; gives its state.

    One that waits whole for approval is held instead, nothing of it sent.
    """
    store, context = session.store, session.context
    with store.transaction(context) as tx:
        delivery = ledger.read(tx, attempt.delivery_id)
    try:
        pinned = PinnedLookups(store, context, session.sender.package, lookups.of_delivery(attempt.delivery_id))
        judged = gate.judged(store, context, attempt, InProcess(session.sender, pinned), lambda _: None)
        if judged == "held":
            return delivery, "held"
        with store.transaction(context) as tx:
            blocks = sending.blocks_to_send(tx, attempt)
        for block in blocks:
            if judged is None:
                send_block(session, attempt, block, pinned)
            else:
                judged.send(block)
        with store.transaction(context) as tx:
            if delivery.state == "reversing":
                operating.end_reverse(tx, attempt)
            else:
                recording.finish(tx, attempt)
            return delivery, ledger.read(tx, delivery.id).state
    except sending.LeaseLostError:
        return delivery, "applying"
    except (Retry, CannotReadError, OSError, BusyError, ChangedBySomeoneElseError, psycopg.OperationalError) as err:
        return delivery, _fail(session, attempt, "passing", _reason(err))
    except Exception as err:  # noqa: BLE001 - any error of the destination's is a lasting one, said in the ledger
        return delivery, _fail(session, attempt, "lasting", _reason(err))


DATABASE_TROUBLE = "the database was busy or unreachable"  # never the driver's text, which names its address


def _reason(err: BaseException) -> str:
    """What an error says: a `Fail`'s or `Retry`'s reason, else its text, else its class; the database's, fixed."""
    if isinstance(err, psycopg.OperationalError):
        return DATABASE_TROUBLE
    reason = err.reason if isinstance(err, (Fail, Retry)) else str(err)
    return reason or type(err).__name__


def _fail(session: Session, attempt: Started, kind: ErrorKind, reason: str) -> DeliveryState:
    """Records the attempt's error, cleaned of secrets; gives the delivery's state after it.

    An attempt whose lease was lost meanwhile (its block ran past the route's time-limit) records
    nothing: the delivery stays applying, for the next run to find.
    """
    try:
        with session.store.transaction(session.context) as tx:
            return recording.fail(tx, attempt, kind, reason, mask=session.sender.mask.text)
    except sending.LeaseLostError:
        return "applying"


def _masked_piece(mask: Redactor, piece: Change) -> SentPiece:
    """A piece sent, as the ledger keeps it: its key and record cleaned of the project's secret values."""
    record = None if piece.record is None else masked(mask, piece.record)
    return SentPiece(piece.change_id, piece.op, mask.text(piece.key), record)


def send_block(session: Session, attempt: Started, block: sending.BlockToSend, pinned: PinnedLookups) -> None:
    """Sends one block: started, children split out, shaped by the route's transforms, sent, each piece's answer kept.

    The destination finds or writes the pieces, or reverses them for a delivery being reversed.
    The transforms look up through `pinned`, the attempt's lookups, which read each dataset once.
    """
    store, context, sender = session.store, session.context, session.sender
    with store.transaction(context) as tx:
        delivery = ledger.read(tx, attempt.delivery_id)
        sending.mark_block_started(tx, attempt, block.number)
        of = sending.block_changes(tx, attempt, block.number)
        reversing = delivery.state == "reversing"
        changes = of.changes if reversing else parents.split_children(tx, attempt, of.changes)
        to_send = outgoing.change_block(tx, delivery, block.number, block.maybe_sent, changes)
        is_sent = bool(changes) or outgoing.clears_slice(tx, delivery, of)
    outcomes = Outcomes()
    undeleted: tuple[str, ...] = ()
    if is_sent:
        with sending.KeptAlive(store, context, attempt, every=LEASE / 3):
            if not reversing:  # a reverse sends the pieces the ledger recorded, never transformed again
                made = shaped(to_send, sender.shaping, sender.ctx.looking_up(pinned))
                to_send, undeleted = replace(to_send, changes=made.sent), made.undeleted
            outcomes = outcomes_of(sender.destination, sender.ctx, to_send, reversing=reversing)
    if reversing:  # a reverse records no block: it is sent whole again when cut short
        return
    pieces = [_masked_piece(sender.mask, piece) for piece in to_send.changes]
    answers = outgoing.answers(changes, pieces, outcomes) + outgoing.undeleted_answers(changes, undeleted)
    with store.transaction(context) as tx:
        recording.block_done(
            tx, attempt, block.number, answers, replaced_before=of.replaced, mask=sender.mask.text, sent=changes
        )
