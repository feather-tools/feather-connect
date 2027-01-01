"""The scheduler's loop (scheduler design decision 7): on a thread of `fcon server`, lead or follow, every 5 seconds.

Each step holds the leadership (`fcon_server.engine.leader`): a follower tries to take over, a
leader ticks (`fcon_server.engine.scheduler`), checks readiness (`fcon_server.events.readiness`),
wakes the tasks whose budget wait has ended (`fcon_server.budgets.waits`, call-budgets decision 8)
and, every 30 seconds, runs the sweeper's jobs (#43): reclaiming expired leases, catching missed
wakes, closing ended day runs, adding the seal tasks missing for pushed slices whose events
wait (events-and-readiness, task 3.5), setting aside child records whose parent missed their route's
wait limit (#209), removing registry uploads left incomplete for a day
(package-registry, design decision 8), and finishing installs a worker answered (package-install,
design decision 3). A leader whose term has passed steps down and follows again. The tick, the readiness check, the budget wake and each job fail alone: an error is logged and the loop goes on; the tick already logs and skips an entry
that fails. A stopping loop's tick stops between entries.
"""

import logging
import threading
import time
from collections.abc import Callable

from fcon_server.budgets.waits import wake_due
from fcon_server.engine.leader import Leadership, LostLeadershipError, stalled_since
from fcon_server.engine.scheduler import tick
from fcon_server.engine.sweeper import (
    add_missing_seal_tasks,
    catch_missed_wakes,
    close_ended_day_runs,
    finish_answered_installs,
    reclaim_expired_leases,
    remove_incomplete_uploads,
    set_aside_orphaned_children,
    wake_missed_deliveries,
)
from fcon_server.events.readiness import check_readiness
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store

logger = logging.getLogger("fcon.scheduler")

TICK_EVERY_S = 5.0
SWEEP_EVERY_S = 30.0
STOP_WAIT_S = 2.0  # a tick in progress may take longer; the thread is a daemon, and its lock goes with the process
_SWEEPER_JOBS = (
    reclaim_expired_leases,
    catch_missed_wakes,
    wake_missed_deliveries,
    close_ended_day_runs,
    add_missing_seal_tasks,
    set_aside_orphaned_children,
    remove_incomplete_uploads,
    finish_answered_installs,
)


class SchedulerLoop:
    """One server's scheduler: `step` once, or `start` it on a thread and `stop` it with the server.

    `context` is the loop's own (`system:scheduler`); each start is written in it with its
    flow's tenant. `timer` tells when the sweeper last ran.
    """

    def __init__(
        self,
        store: Store,
        leadership: Leadership,
        context: Context,
        *,
        tick_every_s: float = TICK_EVERY_S,
        timer: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._leadership = leadership
        self._context = context
        self._tick_every_s = tick_every_s
        self._timer = timer
        self._swept_at: float | None = None
        self._said_stalled = False  # nothing scheduled said once while it lasts, again after it came back
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None

    def _say_if_stalled(self) -> None:
        """Logs it as an error, once while it lasts, when no server has scheduled for `STALLED_AFTER` (#257)."""
        try:
            with self._store.transaction(self._context) as tx:
                since = stalled_since(tx)
        except StoreError:
            return  # the database out of reach is said by the leadership itself
        if since is None:
            self._said_stalled = False
        elif not self._said_stalled:
            logger.error(
                "nothing has been scheduled since %s: no server holds the scheduler's turn. Check that a server"
                " runs and reaches the database (docs/runbook.md, Nothing is scheduled)",
                since.isoformat(),
            )
            self._said_stalled = True

    def step(self) -> None:
        """Leads or follows once: a leader ticks, checks readiness, wakes due budget waiters, then sweeps every 30 seconds.

        The tick, the readiness check, the budget wake and each sweeper job fail alone: each is
        logged, and the others still run.
        """
        term = self._leadership.hold()
        if term is None:
            self._say_if_stalled()
            return
        self._said_stalled = False
        for decide, named in ((tick, "the scheduler's tick"), (check_readiness, "the readiness check")):
            try:
                decide(self._store, self._context, term, should_stop=self._stopped.is_set)
            except LostLeadershipError:
                self._leadership.step_down()
                return
            except Exception:
                logger.exception("%s failed; it goes on at the next tick", named)
        try:
            wake_due(self._store)
        except Exception:
            logger.exception("the budget wake failed; it goes on at the next tick")
        if self._swept_at is None or self._timer() - self._swept_at >= SWEEP_EVERY_S:
            self._swept_at = self._timer()
            for job in _SWEEPER_JOBS:
                try:
                    job(self._store, self._context)
                except Exception:
                    logger.exception("the sweeper's job %s failed; it runs again in 30 s", job.__name__)

    def _run(self) -> None:
        """Steps every `tick_every_s` until stopped, then steps down, which frees the lock.

        A step that fails in a way no step expects (a bug while leading or following) is logged,
        and the server steps down, so the lock is never held by a thread that has stopped.
        """
        while not self._stopped.is_set():
            try:
                self.step()
            except Exception:
                logger.exception("the scheduler's step failed; stepping down, and trying again next step")
                self._leadership.step_down()
            self._stopped.wait(self._tick_every_s)
        self._leadership.step_down()

    def start(self) -> None:
        """Starts the loop on a daemon thread named scheduler."""
        self._thread = threading.Thread(target=self._run, name="scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stops the loop, waiting up to STOP_WAIT_S for a step in progress to end."""
        self._stopped.set()
        if self._thread is not None:
            self._thread.join(timeout=STOP_WAIT_S)

    def running(self) -> bool:
        """Whether the loop's thread is still going."""
        return self._thread is not None and self._thread.is_alive()
