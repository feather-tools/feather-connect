"""Sending in the background (design decision 8.3 of erp-simulator, issue 132).

A system's `Background` runs plain functions (a webhook's push, say) one at a time, in the order
given, on one thread of its own, so a slow receiver never holds up a call, the page or automatic
mode. Whatever thread or event loop hands a job in, the job runs on that thread. The thread is
started when a job comes and ends when none waits. A job's error is one line in the log
(`fcon_simulator.background`) and the next job runs. Each reset starts a new generation: the jobs
waiting are dropped, and the job running then is from before the reset (`from_before_reset`), so
what it records is not kept. Called through `SystemState.in_background`.
"""

import logging
import threading
from collections import deque
from collections.abc import Callable

logger = logging.getLogger("fcon_simulator.background")

MAX_WAITING = 1000  # jobs that may wait per system (design.md, Threats: exhausting memory)

type Job = Callable[[], object]


class Background:
    """The jobs waiting to run for the system called `name`, and the one thread that runs them."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._waiting: deque[tuple[int, Job]] = deque()
        self._lock = threading.Lock()
        self._running = False
        self._generation = 0  # one more at each reset
        self._job_generation = threading.local()  # on the background thread: the running job's generation

    def run(self, job: Job) -> bool:
        """Have `job` run after those waiting; False, and it never runs, when MAX_WAITING already wait."""
        with self._lock:
            if len(self._waiting) >= MAX_WAITING:
                return False
            self._waiting.append((self._generation, job))
            if not self._running:
                self._running = True
                threading.Thread(target=self._work, name=f"simulator-{self.name}-background", daemon=True).start()
        return True

    def drop_waiting(self) -> None:
        """Forget the jobs not yet started and start a new generation (a reset).

        The job running, if any, ends as it would, but it is from before the reset from now on.
        """
        with self._lock:
            self._waiting.clear()
            self._generation += 1

    def from_before_reset(self) -> bool:
        """Whether the caller is a job of this background handed in before the last reset."""
        generation: int | None = getattr(self._job_generation, "value", None)
        with self._lock:
            return generation is not None and generation != self._generation

    def _work(self) -> None:
        """Run the waiting jobs, oldest first, until none waits; a job that fails is logged."""
        while True:
            with self._lock:
                if not self._waiting:
                    self._running = False
                    return
                self._job_generation.value, job = self._waiting.popleft()
            try:
                job()
            except Exception as error:  # noqa: BLE001 - a plug-in's job must not stop the jobs after it
                logger.warning("simulator %s: a job in the background failed: %s", self.name, error)
