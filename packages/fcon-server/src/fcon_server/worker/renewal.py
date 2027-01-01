"""A running task's lease renewal, on a thread of its own (engine-workers, design decision 3).

The task's lease is renewed every `renew_every` in a short transaction of its own (#42 round 3),
keeping the time of the last good renewal by `time.monotonic()`, which no change of the system's
clock moves. A renewal that fails is tried again at the next tick. Once the last good one is older
than the lease less one renewal (20 s of a 30 s lease), told by a watchdog thread of its own, or at
once when the claim is someone else's, the task is given up: `given_up` is set and `give_up` called (the supervisor stops the
host), and nothing more is written for it; the sweeper returns the task to the queue. A cancel
asked for is acted on by the renewal in each block's transaction (`fcon_server.hosting.session`).
"""

import logging
import threading
import time
from collections.abc import Callable

from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.leases import renew
from fcon_server.engine.settings import Settings
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store

log = logging.getLogger("fcon.worker")


WATCH_EVERY_S = 0.5  # how often the watchdog looks at the last good renewal, at most
LINGER_S = 2.0  # how long `finish` waits for a renewal call that may hang, before leaving its thread behind


class Renewal:
    """Renews one claimed task's lease until `finish`, or gives the task up; `given_up` says whether it did.

    A watchdog thread of its own gives the task up once the last good renewal is too old, by this
    process's clock, whether or not a renewal call has come back: a database gone silent can't keep it
    holding the task (#256, #202 group 1 A). `send_within` is what is left of that time, for the package.
    """

    def __init__(
        self, store: Store, context: Context, claimed: ClaimedTask, settings: Settings, give_up: Callable[[], None]
    ) -> None:
        self._store = store
        self._context = context
        self._claimed = claimed
        self._settings = settings
        self._give_up = give_up
        self._margin_s = (settings.lease - settings.renew_every).total_seconds()
        self._last_good = time.monotonic()
        self._lock = threading.Lock()
        self._finished = threading.Event()
        self.given_up = threading.Event()
        self._thread = threading.Thread(target=self._renew, name=f"fcon-renew-{claimed.id}", daemon=True)
        self._watchdog = threading.Thread(target=self._watch, name=f"fcon-watch-{claimed.id}", daemon=True)

    def start(self) -> None:
        """Starts renewing, and watching."""
        self._thread.start()
        self._watchdog.start()

    def finish(self) -> None:
        """Stops renewing, once the task has ended; a renewal call that hangs is left to end on its own."""
        self._finished.set()
        self._watchdog.join()
        self._thread.join(LINGER_S)

    def send_within(self) -> float:
        """The seconds left before the task is given up, by this process's clock; none once it is."""
        if self.given_up.is_set():
            return 0.0
        return max(0.0, self._margin_s - (time.monotonic() - self._last_good))

    def _renew(self) -> None:
        """The renewal thread's work: renews the lease every `renew_every` until finished or given up."""
        while not self._finished.wait(self._settings.renew_every.total_seconds()) and not self.given_up.is_set():
            try:
                with self._store.transaction(self._context) as tx:
                    renew(tx, self._claimed, self._settings)
                self._last_good = time.monotonic()
            except LeaseLostError:
                self._give_up_once("its lease is someone else's")
                return
            except StoreError as err:
                log.warning("task %s: a lease renewal failed, tried again at the next: %s", self._claimed.id, err)

    def _watch(self) -> None:
        """The watchdog's work: gives the task up once its last good renewal is older than the lease allows."""
        every_s = min(WATCH_EVERY_S, self._settings.renew_every.total_seconds() / 2)
        while not self._finished.wait(every_s):
            if time.monotonic() - self._last_good >= self._margin_s:
                self._give_up_once("no renewal came back in time")
                return

    def _give_up_once(self, why: str) -> None:
        """Gives the task up, once, whichever thread sees it first."""
        with self._lock:
            if self.given_up.is_set() or self._finished.is_set():
                return
            self.given_up.set()
        log.warning("task %s: given up, %s; the sweeper returns it", self._claimed.id, why)
        self._give_up()
