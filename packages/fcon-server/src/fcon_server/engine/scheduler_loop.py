"""The scheduler's loop (scheduler design decision 7): on a thread of `fcon server`, lead or follow, every 5 seconds.

Each step holds the leadership (`fcon_server.engine.leader`): a follower tries to take over, a
leader ticks (`fcon_server.engine.scheduler`), checks readiness (`fcon_server.events.readiness`)
and, every 30 seconds, runs the sweeper's jobs (#43): reclaiming expired leases, catching missed
wakes, closing ended day runs, and adding the seal tasks missing for pushed slices whose events
wait (events-and-readiness, task 3.5). A leader whose term has passed steps down and follows again. The tick, the readiness check and each job fail alone: an error is logged and the loop goes on; the tick already logs and skips an entry
that fails. A stopping loop's tick stops between entries.
"""

import logging
import threading
import time
from collections.abc import Callable

from fcon_server.engine.leader import Leadership, LostLeadershipError
from fcon_server.engine.scheduler import tick
from fcon_server.engine.sweeper import (
    add_missing_seal_tasks,
    catch_missed_wakes,
    close_ended_day_runs,
    reclaim_expired_leases,
)
from fcon_server.events.readiness import check_readiness
from fcon_server.events.retention import run_retention
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

logger = logging.getLogger("fcon.scheduler")

TICK_EVERY_S = 5.0
SWEEP_EVERY_S = 30.0
RETAIN_EVERY_S = 3600.0  # retention empties whole days: at most once an hour (events-and-readiness, decision 9)
STOP_WAIT_S = 2.0  # a tick in progress may take longer; the thread is a daemon, and its lock goes with the process
_SWEEPER_JOBS = (reclaim_expired_leases, catch_missed_wakes, close_ended_day_runs, add_missing_seal_tasks)


class SchedulerLoop:
    """One server's scheduler: `step` once, or `start` it on a thread and `stop` it with the server.

    `context` is the loop's own (`system:scheduler`); each start is written in it with its
    flow's tenant. `timer` tells when the sweeper and the retention job last ran.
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
        self._retained_at: float | None = None
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None

    def step(self) -> None:
        """Leads or follows once: a leader ticks, checks readiness, sweeps every 30 s and runs retention every hour.

        The tick, the readiness check, each sweeper job and retention fail alone: each is logged, and the others
        still run.
        """
        term = self._leadership.hold()
        if term is None:
            return
        for decide, named in ((tick, "the scheduler's tick"), (check_readiness, "the readiness check")):
            try:
                decide(self._store, self._context, term, should_stop=self._stopped.is_set)
            except LostLeadershipError:
                self._leadership.step_down()
                return
            except Exception:
                logger.exception("%s failed; it goes on at the next tick", named)
        if self._swept_at is None or self._timer() - self._swept_at >= SWEEP_EVERY_S:
            self._swept_at = self._timer()
            for job in _SWEEPER_JOBS:
                try:
                    job(self._store, self._context)
                except Exception:
                    logger.exception("the sweeper's job %s failed; it runs again in 30 s", job.__name__)
        self._retain()

    def _retain(self) -> None:
        """Runs the retention job when an hour has passed since it last did (or at the first step); a failure is logged."""
        if self._retained_at is not None and self._timer() - self._retained_at < RETAIN_EVERY_S:
            return
        self._retained_at = self._timer()
        try:
            run_retention(self._store)
        except Exception:
            logger.exception("the retention job failed; it runs again in an hour")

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
