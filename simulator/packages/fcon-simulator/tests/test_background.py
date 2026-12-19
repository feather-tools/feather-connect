"""Tests of sending in the background (design decision 8.3 of erp-simulator; task 3.3).

`state.in_background(job)` runs a plain function on the system's one background thread, in the
order given, whatever thread or loop asks; a job's error is logged in one line and the next job
runs; jobs not yet started are dropped at reset, and an event the job running at a reset logs is
not kept; past MAX_WAITING waiting jobs, one more is refused.
"""

import asyncio
import logging
import threading

import pytest
from shop_system import START

from fcon_simulator import background
from fcon_simulator.kit import Event, SystemState

WAIT_S = 5.0  # how long a test waits for a job: far longer than one takes


def test_a_job_runs_on_another_thread(state: SystemState):
    ran_on: list[threading.Thread] = []
    done = threading.Event()

    state.in_background(lambda: (ran_on.append(threading.current_thread()), done.set()))

    assert done.wait(WAIT_S) and ran_on[0] is not threading.current_thread()


def test_jobs_run_in_the_order_given(state: SystemState):
    ran: list[int] = []
    done = threading.Event()

    for number in range(5):
        state.in_background(lambda number=number: ran.append(number))
    state.in_background(done.set)

    assert done.wait(WAIT_S) and ran == [0, 1, 2, 3, 4]


def test_a_job_from_the_event_loop_runs_too(state: SystemState):
    done = threading.Event()

    async def from_the_loop() -> None:
        state.in_background(done.set)

    asyncio.run(from_the_loop())

    assert done.wait(WAIT_S)


def test_a_failing_job_is_logged_and_the_next_one_runs(state: SystemState, caplog: pytest.LogCaptureFixture):
    done = threading.Event()

    def failing() -> None:
        raise RuntimeError("the hub is down")

    with caplog.at_level(logging.WARNING, logger="fcon_simulator.background"):
        state.in_background(failing)
        state.in_background(done.set)
        assert done.wait(WAIT_S)

    assert caplog.messages == ["simulator shop: a job in the background failed: the hub is down"]


def test_jobs_not_started_are_dropped_at_reset(state: SystemState):
    started, release, done = threading.Event(), threading.Event(), threading.Event()
    ran: list[str] = []
    state.in_background(lambda: (started.set(), release.wait(WAIT_S)))
    assert started.wait(WAIT_S)
    state.in_background(lambda: ran.append("waiting at the reset"))

    state.reset()
    release.set()
    state.in_background(done.set)

    assert done.wait(WAIT_S) and ran == []


def test_an_event_the_job_running_at_a_reset_logs_is_not_kept(state: SystemState):
    started, release, logged = threading.Event(), threading.Event(), threading.Event()

    def push() -> None:
        started.set()
        release.wait(WAIT_S)
        state.log_event(Event(START, "price.changed", "P-1", "202 Accepted"))
        logged.set()

    state.in_background(push)
    assert started.wait(WAIT_S)

    state.reset()
    release.set()

    assert logged.wait(WAIT_S) and state.events() == []


def test_a_job_handed_in_after_a_reset_logs_its_event(state: SystemState):
    done = threading.Event()
    state.reset()

    state.in_background(lambda: (state.log_event(Event(START, "price.changed", "P-1", "202 Accepted")), done.set()))

    assert done.wait(WAIT_S) and [event.key for event in state.events()] == ["P-1"]


def test_a_job_past_the_waiting_limit_is_refused(state: SystemState, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(background, "MAX_WAITING", 1)
    started, release = threading.Event(), threading.Event()
    state.in_background(lambda: (started.set(), release.wait(WAIT_S)))
    assert started.wait(WAIT_S)

    taken = state.in_background(lambda: None)
    refused = state.in_background(lambda: None)
    release.set()

    assert (taken, refused) == (True, False)
