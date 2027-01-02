"""A deliver task's effect, run by a worker (engine-tasks, decisions 6 and 7): its delivery sent through a host.

The ledger counts a delivery's tries; the task follows it, its end written in the transaction
that records the delivery's (decision 6's table):

| The ledger says | The task |
|---|---|
| applied (or reversed) | done |
| failed (lasting error, or the route's last try) | failed, with the delivery's reason |
| tried again (a passing error) | queued, spending no try, after a wait that grows with the delivery's tries |
| waiting behind an earlier delivery, paused, being delivered | queued, no try spent: a minute, the pause, a lease |
| it cannot start (held, skipped, superseded, lost) | cancelled; done if applied or reversed |
| its route left the code | cancelled, the delivery skipped, saying why (`delivery.left_behind`) |

A failed delivery whose task an operator retried (`fcon retry`) is moved to waiting first, with
fresh tries. What waits for a person is judged before anything is sent (`fcon_server.delivery.gate`,
reaching the host through `judging`): a delivery held whole ends its task done. Where nothing is
judged, each block not done is marked started, its changes read (children split out, unless
reversing), sent in one `deliver` frame (`session.run_deliver`), the route's transforms' lookups
answered as the delivery pinned them (route-transforms, decision 4), while a timer keeps the attempt's
lease alive, and its answers recorded. A host crash ends the attempt with a passing error and is
counted on the task, the third failing both; a host over its time limit is a passing error; a
slice or records that can no longer be read fail both as lasting. A lost task lease writes
nothing more; a lost attempt lease queues the task again, and the delivery's next start ends the
attempt. An error of the hub's own leaves the task to the sweeper. A route whose connection signs
in with OAuth2 gets its side's token before the delivery starts: a failed sign-in fails the
delivery and the task, lasting; one to wait for queues the task again, no delivery attempt made
and no try spent (oauth2-tokens, design decisions 5, 6 and 8). A token the system turned down
ends the attempt kept but spending no try, and runs the task again at once; turned down again
after a newer token, it fails the delivery and the task, and the side pauses (design decision 8;
C5). A route that names a budget asks for its calls through the session: a block that reaches a
limit ends the attempt kept but spending no try, moves the delivery from applying back to waiting
and parks the task waiting for the budget, in one transaction; its next start sends the block
again, its changes' idempotency keys making that harmless (call-budgets, design decision 6); a scheduled
task with an event's delivery behind it takes that urgency and is queued at once, to try the urgent
share (ADR 0056). One line is logged per ending, naming
the tenant, task, delivery and route, never the claim's token or a record.
"""

import logging
import random
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from uuid import UUID

from fcon_sdk.boundary.delivering import SentPiece
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.changes import Outcomes
from fcon_server import budgets
from fcon_server.connections.for_tasks import TaskValues
from fcon_server.connections.tokens import PAUSED, HandedToken, SignInFailed, WaitForSignIn
from fcon_server.data import lookups, snapshot
from fcon_server.data.lookups import PinnedLookups
from fcon_server.data.snapshot import SnapshotError
from fcon_server.delivery import gate, ledger, operating, order, outgoing, parents, recording, sending
from fcon_server.delivery.deliver_tasks import borrow_urgency
from fcon_server.delivery.gate import CannotKeepError, ShapedOtherwiseError
from fcon_server.delivery.gate_host import CannotReadError
from fcon_server.delivery.ledger import StateMoveError
from fcon_server.delivery.left_behind import end_without_route
from fcon_server.delivery.order import BeingDelivered, Paused, Started, WaitingBehind
from fcon_server.delivery.recording import ErrorKind
from fcon_server.delivery.routes import RouteNotInCodeError
from fcon_server.delivery.routes import route as route_in_code
from fcon_server.engine import leases, waits
from fcon_server.engine.attempts import (
    LastingError,
    PassingError,
    end_crashed,
    fail,
    finish,
    finish_cancelled,
    put_off,
    retry,
    retry_database_error,
    retry_wait,
)
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.triggers import URGENT
from fcon_server.engine.waits import wake_budget_waiters
from fcon_server.hosting import session
from fcon_server.hosting.calls import Calls
from fcon_server.hosting.session import DeliverEnding, DeliverRequest, PackageLog
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.worker.handing import connection_values
from fcon_server.worker.hosts import Host, HostedCode, stopped_past
from fcon_server.worker.judging import HostAsked, UnansweredError
from fcon_server.worker.log_lines import TaskLogLines
from fcon_server.worker.reads import (
    CRASHED,
    OVER_TIME,
    TOKEN_REJECTED,
    WAITING_FOR_SIGN_IN,
    RunningTask,
    calls_of,
    end_rejected,
    rejection_of,
)

log = logging.getLogger("fcon.worker")

type Jitter = Callable[[], float]
_ENDED_BY_ITS_SENDER = frozenset({"applied", "reversed"})  # a delivery that cannot start, ended meanwhile
GIVEN_UP = "given up"
ATTEMPT_LEASE_LOST = "the delivery's attempt lease was lost"
BLOCK_TIME_LIMIT_S = 900.0  # a block's, past which its host is stopped: the worker's setting overrides it


@dataclass(frozen=True)
class _Route:
    """A route's full name, its package, and its definition at the task's package version."""

    name: str
    package: str
    definition: dict[str, object]


_ROUTE = """
    SELECT route.name, route.package, definition.definition
    FROM fcon.catalog_entry AS route
    JOIN fcon.package_version AS version
        ON version.tenant_id = route.tenant_id AND version.package = route.package AND version.version = %(version)s
    JOIN fcon.catalog_definition AS definition
        ON definition.tenant_id = version.tenant_id AND definition.package_version_id = version.id
            AND definition.entry_id = route.id
    WHERE route.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s
        AND definition.tenant_id = %(tenant_id)s AND route.id = %(id)s
"""


@dataclass(frozen=True)
class _Timing:
    """How a deliver task is timed: the jitter of its waits, and each block's time limit."""

    jitter: Jitter
    block_time_limit_s: float


@dataclass(frozen=True)
class _Sending:
    """A deliver task under way: where it runs, its claim, its host, what the host is handed, its started attempt and its lookups."""

    store: Store
    context: Context
    task: RunningTask
    host: Host
    request: DeliverRequest
    attempt: Started
    timing: _Timing
    package_log: PackageLog  # one per task, so the cap on its package's lines counts across its blocks
    lookups: PinnedLookups  # one per attempt, so each looked-up dataset is read once
    handed: HandedToken | None  # the token the host was handed, None when its connection signs in no way
    calls: Calls | None  # one per task, keeping its block of calls across its blocks; None without a budget
    split: budgets.BatchLimit | None  # why this start cut the delivery's blocks to fit its budget; None when it did not

    @property
    def claimed(self) -> ClaimedTask:
        """The task's claim."""
        return self.task.claimed

    @property
    def jitter(self) -> Jitter:
        """The jitter of the task's waits."""
        return self.timing.jitter

    def mask(self, text: str) -> str:
        """The text with the task's secrets masked."""
        return Redactor(self.request.hidden_values()).text(text)


def _delivery_of(claimed: ClaimedTask) -> UUID:
    """The deliver task's delivery: every deliver task names one."""
    assert claimed.delivery_id is not None  # noqa: S101 - a deliver task is added with its delivery (decision 5)
    return claimed.delivery_id


@dataclass(frozen=True)
class _Request:
    """What the host is handed for each block, and the token among it, None when its connection signs in no way."""

    request: DeliverRequest
    handed: HandedToken | None


def _request(
    store: Store, context: Context, task: RunningTask, code: HostedCode
) -> _Request | SignInFailed | WaitForSignIn:
    """What the host is handed for each block: the package, the route by its name in the package, and its values.

    The values are its destination's connection's settings and secrets (`handing.connection_values`),
    or why its connection gave it no token. Whether to reverse is set once the delivery has
    started, from the state it started in. Raises `RouteNotInCodeError` for a route that left the
    code: nothing of its old connection is asked for.
    """
    with store.transaction(context) as tx:
        route_id = ledger.read(tx, _delivery_of(task.claimed)).route_id
        route_in_code(tx, route_id)
        found = tx.fetch_one(_Route, _ROUTE, {"id": route_id, "version": task.claimed.package_version})
    assert found is not None  # noqa: S101 - a delivery's route is in its tenant's catalog at the task's version
    local = found.name.removeprefix(f"{found.package}.")
    values = connection_values(store, context, found.definition, task.sign_in_kit)
    if not isinstance(values, TaskValues):
        return values
    request = DeliverRequest(
        code.hosted.package,
        code.contract,
        (code.module,),
        local,
        settings=values.settings,
        secrets=values.secrets,
        sign_in=values.sign_in,
        send_within=partial(_send_within, store, context, task),
    )
    return _Request(request, values.handed)


def _send_within(store: Store, context: Context, task: RunningTask) -> float:
    """The seconds the task has left to send a block: its lease's, by the database's clock and fenced by its claim, and its renewal's.

    Asked just before each block goes to its package, which sends nothing once it has passed (#255).
    """
    with store.transaction(context) as tx:
        left = leases.time_left(tx, task.claimed)
    return left if task.send_within is None else min(left, task.send_within())


@dataclass(frozen=True)
class _LastAttempt:
    """How a task's last attempt ended."""

    outcome: str


@dataclass(frozen=True)
class _LastSaid:
    """What a delivery's last attempt said."""

    error_message: str | None


_LAST_SAID = """
    SELECT error_message FROM fcon.delivery_attempt WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s
    ORDER BY number DESC LIMIT 1
"""


_LAST_ATTEMPT = """
    SELECT outcome FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(task_id)s
    ORDER BY attempt DESC LIMIT 1
"""


def _was_retried(tx: Transaction, claimed: ClaimedTask) -> bool:
    """Whether the task failed and an operator queued it again (`fcon retry`): its last attempt failed.

    A task the sweeper failed, its worker dead three times, wrote no attempt; its delivery's last
    attempt says so instead (`recording.WORKER_DIED`).
    """
    last = tx.fetch_one(_LastAttempt, _LAST_ATTEMPT, {"task_id": claimed.id})
    if last is not None and last.outcome == "failed":
        return True
    said = tx.fetch_one(_LastSaid, _LAST_SAID, {"delivery_id": claimed.delivery_id})
    return said is not None and said.error_message == recording.WORKER_DIED


def _start(
    tx: Transaction, claimed: ClaimedTask, limit: budgets.BatchLimit | None
) -> Started | WaitingBehind | Paused | BeingDelivered:
    """Starts the task's delivery; a failed one goes back to waiting first (fresh tries) only when the task was retried.

    A delivery failed by another sender while this task waited is not sent again: the ledger
    refuses to start it, and the task ends cancelled. The route and slice's lock is taken before
    the delivery's row, as every path takes them (#36). A first start through a limited budget
    cuts its blocks to `limit`'s calls, one call a change, so each block can finish in one window
    (call-budgets, design decision 9).
    """
    _back_to_waiting_if_retried(tx, claimed)
    return order.start(tx, _delivery_of(claimed), most_block_size=None if limit is None else limit.calls)


def _back_to_waiting_if_retried(tx: Transaction, claimed: ClaimedTask) -> None:
    """Moves the task's failed delivery back to waiting, its tries afresh, when an operator queued the task again."""
    delivery = ledger.read(tx, _delivery_of(claimed))
    if delivery.state == "failed" and _was_retried(tx, claimed):
        order.lock_slices(tx, [(delivery.route_id, delivery.partition_id)])
        ledger.move(tx, ledger.read(tx, delivery.id, held=True), "waiting")


def run_deliver(  # noqa: PLR0913  # what one deliver task needs, its blocks' time limit, its waits' jitter
    store: Store,
    context: Context,
    task: RunningTask,
    host: Host,
    code: HostedCode,
    jitter: Jitter = random.random,
    block_time_limit_s: float = BLOCK_TIME_LIMIT_S,
) -> None:
    """Runs the claimed deliver task with the host of its route's package version's `code`, and ends it.

    Each block is held to `block_time_limit_s`: past it the host is stopped and the block's
    attempt ends with a passing error (engine-tasks, decision 8), so a long delivery that moves
    on block by block is never cut short.

    A database error (busy, out of reach) ends a running attempt with a passing error and queues
    the task again, spending no try. Raises the engine's `LeaseLostError` when the claim's token
    is no longer the task's: its end, and what the ledger would have recorded with it, are not
    written.
    """
    claimed = task.claimed
    delivery_id = _delivery_of(claimed)
    host.process.lines_logged = 0  # the host's output is capped per task, as a read's is
    route = "(not read)"
    try:
        request = _request(store, context, task, code)
        if isinstance(request, _Request):
            route = request.request.route
            ended = _delivered(store, context, task, host, request, _Timing(jitter, block_time_limit_s))
        else:
            ended = _without_sign_in(store, context, task, request, jitter)
    except LeaseLostError:
        raise
    except RouteNotInCodeError as err:  # found before its connection is asked for a token, or as the delivery starts
        host.is_spent = True  # it may be waiting for an answer that never comes
        ended = _without_route(store, context, task, err.route_id, jitter)
    except StoreError as err:  # busy, or out of reach: tried again, as a seal is, up to a limit in time
        ended = _after_store_error(store, context, task, err, jitter)
    except Exception as err:  # noqa: BLE001  # an error of the hub's own: the task is left to the sweeper
        host.is_spent = True  # it may be waiting for an answer that never comes
        ended = _given_up(claimed, f"an unexpected {type(err).__name__}")
    _log_ended(claimed, delivery_id, route, ended)


def _delivered(  # noqa: PLR0913  # the task, where it runs, its host, what the host is handed, its timing
    store: Store, context: Context, task: RunningTask, host: Host, handed: _Request, timing: _Timing
) -> str:
    """Starts the task's delivery and sends it, or ends the task as the ledger's answer says; gives its state after.

    A slice that can no longer be read fails the delivery and the task as lasting, as `fcon data
    deliver` fails it; a version found lost is then marked again, so the delivery ends lost (#267).
    """
    try:
        with store.transaction(context) as tx:
            limit = budgets.batch_limit(tx, task.claimed.id)
            answer = _start(tx, task.claimed, limit)
            started_state = ledger.read(tx, _delivery_of(task.claimed)).state
    except StateMoveError:
        return _not_startable(store, context, task, timing.jitter)
    except SnapshotError as err:  # the delivery fails too, so its route and slice do not wait behind it
        ended = _failed_unstarted(store, context, task, timing.jitter, str(err))
        snapshot.mark_again(store, context, err)  # the start's transaction rolled back the mark
        return ended
    if isinstance(answer, Started):
        package_log = PackageLog(
            task.claimed, Redactor(handed.request.hidden_values()), TaskLogLines(store, context, task.claimed)
        )
        request = replace(handed.request, reverse=started_state == "reversing")  # as it started, not as first read
        pinned = PinnedLookups(store, context, request.package, lookups.of_delivery(answer.delivery_id))
        calls = calls_of(store, context, task.claimed)
        split = limit if answer.is_cut_to_fit else None
        sending_ = _Sending(
            store, context, task, host, request, answer, timing, package_log, pinned, handed.handed, calls, split
        )
        try:
            return _send(sending_)
        finally:  # the package's log lines are kept however the task ends
            package_log.flush()
    return _wait(store, context, task, answer, timing.jitter)


def _after_store_error(store: Store, context: Context, task: RunningTask, err: StoreError, jitter: Jitter) -> str:
    """Ends the task on a database error before its delivery's attempt: queued again spending no try, or failed.

    Once its database errors have lasted the limit (`retry_database_error`) the task fails, and its
    delivery with it, if it is still to go, so its route and slice do not wait behind it for ever. A
    delivery that moved meanwhile is left for its next start, and the task queued again.
    """
    delivery_id = _delivery_of(task.claimed)

    def delivery_fails(tx: Transaction, reason: str) -> None:
        if ledger.read(tx, delivery_id).state in _TO_GO:
            recording.fail_unstarted(tx, delivery_id, reason)

    reason = _database_failed(err)
    try:
        with store.transaction(context) as tx:
            return retry_database_error(tx, task.claimed, task.settings, reason, jitter, partial(delivery_fails, tx))
    except StateMoveError:  # the delivery moved meanwhile: its next start decides
        return _requeued(store, context, task, jitter, reason)


def _failed_unstarted(store: Store, context: Context, task: RunningTask, jitter: Jitter, reason: str) -> str:
    """Fails the task, lasting, and its delivery not ended, so its route and slice do not wait behind it; "failed".

    A delivery still waiting, or one applying or reversing again after its token was turned down
    (Codex review), fails too; a retried one is failed already. A delivery that moved meanwhile is
    left for its next start, and the task queued again, spending no try.
    """
    try:
        with store.transaction(context) as tx:
            if ledger.read(tx, _delivery_of(task.claimed)).state in _TO_GO:
                recording.fail_unstarted(tx, _delivery_of(task.claimed), reason)
            fail(tx, task.claimed, LastingError(reason))
    except StateMoveError:  # the delivery moved meanwhile: its next start decides
        return _requeued(store, context, task, jitter, reason)
    return "failed"


def _without_sign_in(
    store: Store, context: Context, task: RunningTask, outcome: SignInFailed | WaitForSignIn, jitter: Jitter
) -> str:
    """Ends the task of a route whose connection gave it no token, before its delivery starts; gives its state after.

    A failed sign-in fails the delivery and the task, lasting; one to wait for queues the task
    again after the wait, spending no try, with no delivery attempt made; a delivery an operator
    retried goes back to waiting first, so the task's next attempt, no longer the failed one,
    still sends it (Codex review round 2).
    """
    if isinstance(outcome, SignInFailed):
        return _failed_unstarted(store, context, task, jitter, outcome.message)
    with store.transaction(context) as tx:
        _back_to_waiting_if_retried(tx, task.claimed)
        put_off(tx, task.claimed, WAITING_FOR_SIGN_IN, outcome.wait)
        return "queued"


_TO_GO = frozenset({"waiting", "applying", "reversing"})  # a delivery a sender may start


def _not_startable(store: Store, context: Context, task: RunningTask, jitter: Jitter) -> str:
    """Ends the task of a delivery the ledger would not start: done when it was applied or reversed, else cancelled.

    One that may start again by now (held when asked, approved since, its task still open so none
    was added) is tried again, spending no try.
    """
    with store.transaction(context) as tx:
        state = ledger.read(tx, _delivery_of(task.claimed), held=True).state  # a move racing this one waits for it
        if state in _ENDED_BY_ITS_SENDER:
            finish(tx, task.claimed)
            return "done"
        if state in _TO_GO:
            error = PassingError(f"the delivery became {state} as it was started", spends_try=False)
            return retry(tx, task.claimed, task.settings, error, jitter)
        finish_cancelled(tx, task.claimed)
        return "cancelled"


def _without_route(store: Store, context: Context, task: RunningTask, gone: UUID, jitter: Jitter) -> str:
    """Ends the delivery whose route, `gone`, left the code, saying why, and cancels the task; gives the task's state after.

    While another sender is sending it, or when the route is back in the code by now, the task is
    queued again instead, spending no try, and settled or sent then.
    Another route gone is an error of the hub's own, not this delivery's end: the task is left to the sweeper.
    """
    with store.transaction(context) as tx:
        if ledger.read(tx, _delivery_of(task.claimed)).route_id != gone:
            return _given_up(task.claimed, f"another route, {gone}, is not in the code")
        if end_without_route(tx, _delivery_of(task.claimed)):
            finish_cancelled(tx, task.claimed)
            return "cancelled"
        error = PassingError("its route left the code, or is sent by another", order.LEASE, spends_try=False)
        return retry(tx, task.claimed, task.settings, error, jitter)


def _wait(
    store: Store, context: Context, task: RunningTask, answer: WaitingBehind | Paused | BeingDelivered, jitter: Jitter
) -> str:
    """Queues the task again, spending no try, after the pause or a lease; behind an earlier delivery, parks it.

    Parked, it waits for its predecessor, taking no worker's place, until the delivery in front ends and
    wakes it (`deliver_tasks.wake_next`), or the sweeper finds it first in line (#254).
    """
    with store.transaction(context) as tx:
        if isinstance(answer, WaitingBehind):
            waits.wait(tx, task.claimed, "predecessor")
            log.info("delivery %s waits behind %s, %s", _delivery_of(task.claimed), answer.delivery_id, answer.state)
            return "waiting"
        if isinstance(answer, Paused):
            until = answer.until - tx.now()
            error = PassingError(f"the route is paused until {answer.until}", until, spends_try=False)
        else:
            error = PassingError("another sender is delivering it", order.LEASE, spends_try=False)
        return retry(tx, task.claimed, task.settings, error, jitter)


def _send(sending_: _Sending) -> str:
    """Sends the started delivery's blocks not done and ends it with the task; gives the task's state after.

    One held whole for approval has ended already, its task done. Records that can no longer be read,
    and a slice's replacement that needs approval but can't be kept, fail the attempt and the task as lasting. A lost attempt
    lease records nothing more of the attempt, whose next start ends it crashed; the task is
    queued again, spending no try.
    """
    store, context, attempt = sending_.store, sending_.context, sending_.attempt
    try:
        ending = _send_blocks(sending_)
        if ending == "held":
            return "done"
        if ending is not None:
            return _ended_early(sending_, ending)
        with store.transaction(context) as tx:
            if sending_.request.reverse:
                operating.end_reverse(tx, attempt)
            else:
                recording.finish(tx, attempt)
            finish(tx, sending_.claimed)
    except sending.LeaseLostError:
        with store.transaction(context) as tx:
            error = PassingError(ATTEMPT_LEASE_LOST, spends_try=False)
            return retry(tx, sending_.claimed, sending_.task.settings, error, sending_.jitter)
    except (sending.RecordsGoneError, SnapshotError, CannotKeepError, ShapedOtherwiseError) as err:
        try:
            with store.transaction(context) as tx:
                ended = _failed(tx, sending_, "lasting", str(err), None)
        except sending.LeaseLostError, StateMoveError:  # the attempt is gone meanwhile: its next start ends it
            return _requeued(store, context, sending_.task, sending_.jitter, str(err))
        if isinstance(err, SnapshotError):
            snapshot.mark_again(store, context, err)  # the block's transaction rolled back the mark
        return ended
    except LeaseLostError:
        raise
    except StoreError as err:
        return _after_database_error(sending_, err)
    return "done"


def _send_blocks(sending_: _Sending) -> DeliverEnding | gate.Held | None:
    """Sends each block not done through the route's approval gate, or in one go where it judges nothing.

    Gives "held" when the whole delivery waits, how the first block that did not go ended, else None.
    A destination that could not be read before its changes are judged is a passing error. Raises
    what sending a block raises otherwise.
    """
    host = HostAsked(
        sending_.host,
        sending_.claimed,
        sending_.request,
        sending_.package_log,
        sending_.lookups,
        sending_.timing.block_time_limit_s,
        sending_.calls,
    )
    try:
        judged = gate.judged(
            sending_.store, sending_.context, sending_.attempt, host, lambda tx: finish(tx, sending_.claimed)
        )
        return "held" if judged == "held" else _send_each(sending_, judged)
    except UnansweredError as err:
        return err.ending
    except CannotReadError as err:
        return DeliverEnding("passing", reason=err.reason, retry_after=err.retry_after)


def _send_each(sending_: _Sending, judged: gate.Sender | None) -> DeliverEnding | None:
    """Sends the started delivery's blocks not done, in order, each as `judged` where the gate judges; gives how the first that did not go ended.

    A budgeted delivery says in its task's log why its blocks were cut to fit, and each block's
    progress (call-budgets, design decision 9). Raises what sending a block raises.
    """
    with sending_.store.transaction(sending_.context) as tx:
        blocks = sending.blocks_to_send(tx, sending_.attempt)
        total = 0 if sending_.calls is None else sending.block_count(tx, sending_.attempt)
    if sending_.split is not None and total > 1:  # cut to blocks it would not have had
        sending_.package_log.note(budgets.LOGGER, f"{sending_.split.reason}; {total} blocks")
    for block in blocks:
        if judged is not None:
            judged.send(block)
        elif (ending := _send_block(sending_, block)) is not None:
            return ending
        if total > 1:
            sending_.package_log.note(budgets.LOGGER, f"block {block.number + 1} of {total} sent")
    return None


def _after_database_error(sending_: _Sending, err: StoreError) -> str:
    """Ends the attempt with the database's error as a passing one, then the task as the ledger says.

    An attempt whose lease ran out meanwhile is left for the delivery's next start; the task is
    queued again all the same, spending no try.
    """
    reason = _database_failed(err)
    with sending_.store.transaction(sending_.context) as tx:
        try:
            return _failed(tx, sending_, "passing", reason, None)
        except sending.LeaseLostError:
            error = PassingError(reason, spends_try=False)
            return retry(tx, sending_.claimed, sending_.task.settings, error, sending_.jitter)


def _requeued(store: Store, context: Context, task: RunningTask, jitter: Jitter, reason: str) -> str:
    """Queues the task again, spending no try, when its attempt's end could not be recorded."""
    with store.transaction(context) as tx:
        return retry(tx, task.claimed, task.settings, PassingError(reason, spends_try=False), jitter)


def _database_failed(err: StoreError) -> str:
    """What a database error says, as an attempt's or a task's reason: the store's own text, never an address."""
    return f"the database failed: {err}"


def _send_block(sending_: _Sending, block: sending.BlockToSend) -> DeliverEnding | None:
    """Sends one block: started, children split out, shaped and sent by the host, each piece's answer recorded.

    The host runs the route's transforms, then finds or writes the pieces (or reverses them). Gives the host's ending when the block was not answered, else None.
    """
    store, context, attempt, reversing = sending_.store, sending_.context, sending_.attempt, sending_.request.reverse
    with store.transaction(context) as tx:
        delivery = ledger.read(tx, attempt.delivery_id)
        sending.mark_block_started(tx, attempt, block.number)
        of = sending.block_changes(tx, attempt, block.number)
        changes = of.changes if reversing else parents.split_children(tx, attempt, of.changes)
        to_send = outgoing.change_block(tx, delivery, block.number, block.maybe_sent, changes)
        is_sent = bool(changes) or outgoing.clears_slice(tx, delivery, of)
    outcomes: Outcomes = Outcomes()
    pieces: tuple[SentPiece, ...] = ()
    undeleted: tuple[str, ...] = ()
    if is_sent:
        host = sending_.host
        with stopped_past(host, sending_.timing.block_time_limit_s), sending.KeptAlive(store, context, attempt):
            ending = session.run_deliver(
                host.process,
                sending_.claimed,
                sending_.request,
                to_send,
                sending_.package_log,
                sending_.lookups,
                sending_.calls,
            )
        if ending.crash is not None or sending_.host.process.stopped_for is not None:
            sending_.host.is_spent = True  # it ended, or the session stopped it
        if ending.outcome != "done":
            return ending
        outcomes, pieces, undeleted = ending.outcomes, ending.pieces, ending.undeleted
    if reversing:  # a reverse records no block: it is sent whole again when cut short
        return None
    answers = outgoing.answers(changes, pieces, outcomes) + outgoing.undeleted_answers(changes, undeleted)
    with store.transaction(context) as tx:
        recording.block_done(
            tx, attempt, block.number, answers, replaced_before=of.replaced, mask=sending_.mask, sent=changes
        )
    return None


def _ended_early(sending_: _Sending, ending: DeliverEnding) -> str:
    """Ends the attempt and the task as a block's unanswered ending says; gives the task's state after.

    A host stopped for a lost task lease (or the worker stopping) writes nothing: the sweeper
    returns the task. A crash is counted on the task; a host over its time limit is a passing error.
    """
    crash = ending.crash
    if sending_.task.given_up.is_set() or (crash is not None and not crash.caused_by_task):
        return _given_up(sending_.claimed, "its lease was lost")
    with sending_.store.transaction(sending_.context) as tx:
        if crash is not None and crash.kind != "time_limit":
            return _crashed(tx, sending_)
        if ending.outcome == TOKEN_REJECTED:
            return _rejected(tx, sending_, ending.reason or "")
        if ending.waited is not None:
            return _waiting(tx, sending_, ending.waited, ending.reason or "")
        kind: ErrorKind = "lasting" if ending.outcome == "lasting" else "passing"
        reason = OVER_TIME if crash is not None else ending.reason or ""
        return _failed(tx, sending_, kind, reason, ending.retry_after)


def _failed(tx: Transaction, sending_: _Sending, kind: ErrorKind, reason: str, retry_after: timedelta | None) -> str:
    """Ends the attempt with the error, then the task as the ledger says, in the caller's transaction.

    The task fails with the delivery's reason when the attempt gave the delivery up; else it is
    queued, spending no try, after the wait of the delivery's try (and the destination's wait).
    """
    attempt, claimed, settings = sending_.attempt, sending_.claimed, sending_.task.settings
    recording.fail(tx, attempt, kind, reason, mask=sending_.mask)
    if recording.gave_up(tx, attempt):
        fail(tx, claimed, LastingError(sending_.mask(reason)))
        return "failed"
    wait = retry_wait(settings, recording.chargeable_tries(tx, attempt), sending_.jitter(), retry_after)
    return retry(tx, claimed, settings, PassingError(sending_.mask(reason), wait, spends_try=False), sending_.jitter)


def _rejected(tx: Transaction, sending_: _Sending, reason: str) -> str:
    """Ends the attempt and the task after the system turned the token down; gives the task's state after.

    The first time, or with a token already known turned down, the attempt is kept, spending no
    try, and the task runs again at once (C5). Turned down again after a newer token, the delivery
    and the task fail, and the side pauses (design decision 8).
    """
    task = sending_.task
    rejection = rejection_of(tx, task, sending_.handed)
    if rejection == "paused":
        return _failed(tx, sending_, "lasting", PAUSED, None)
    recording.fail(tx, sending_.attempt, "passing", reason, mask=sending_.mask, chargeable=False)
    end_rejected(tx, task, rejection, sending_.mask(reason))
    return "queued"


def _waiting(tx: Transaction, sending_: _Sending, waited: budgets.MustWait, reason: str) -> str:
    """Ends the attempt kept but spending no try, the delivery back to waiting, and parks the task for its budget; how the park ended.

    `reason`, the session's, names the budget and the time. The delivery's next start, when the
    task is woken, sends the block again (`order.start`). In the caller's transaction.
    """
    recording.fail(tx, sending_.attempt, "passing", reason, mask=sending_.mask, chargeable=False)
    delivery = ledger.read(tx, sending_.attempt.delivery_id, held=True)
    if delivery.state == "applying":  # a reverse stays reversing: its next attempt reverses it again
        ledger.wait_for_budget(tx, delivery)
    parked = budgets.park(  # "queued" when calls were given back since the take: its delivery waits all the same
        tx,
        sending_.claimed,
        waited.budget,
        waited.until,
        window=waited.window,
        calls=waited.calls,
        priority=waited.priority,
        progressed=waited.progressed,
    )
    claimed = sending_.claimed
    if claimed.trigger not in URGENT and borrow_urgency(tx, claimed.id, delivery.id):
        wake_budget_waiters(tx, waited.budget, only=claimed.id)  # an event's delivery waits behind: try its share
        return "queued"
    return parked


def _crashed(tx: Transaction, sending_: _Sending) -> str:
    """Ends the attempt after its host crashed and counts the crash on the task; the third fails the delivery too."""
    attempt, claimed = sending_.attempt, sending_.claimed
    recording.fail(tx, attempt, "passing", CRASHED)
    if recording.gave_up(tx, attempt):  # the route's last try
        fail(tx, claimed, LastingError(CRASHED))
        return "failed"
    state = end_crashed(tx, claimed, sending_.task.settings)
    delivery = ledger.read(tx, attempt.delivery_id)
    if state == "failed" and delivery.state == "applying":
        ledger.move(tx, delivery, "failed")
    return state


def _given_up(claimed: ClaimedTask, why: str) -> str:
    """Logs that the task was given up, writing nothing more; gives `GIVEN_UP`."""
    log.warning("task %s: given up, %s; nothing more written", claimed.id, why)
    return GIVEN_UP


def _log_ended(claimed: ClaimedTask, delivery_id: UUID, route: str, ended: str) -> None:
    """Logs the task's ending: its tenant, id, delivery, route and how it ended."""
    log.info(
        "tenant %s: deliver task %s of delivery %s, route %s, %s",
        claimed.tenant_id,
        claimed.id,
        delivery_id,
        route,
        ended,
    )
