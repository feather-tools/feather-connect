"""A package host ends as soon as its worker does (`fcon_sdk.boundary.parent_watch`, #255)."""

import os
import threading

import pytest

from fcon_sdk.boundary import parent_watch


class Ended(Exception):
    """What the test's `os._exit` raises instead of ending the test's process."""


def test_a_host_whose_parent_changes_ends_at_once(monkeypatch: pytest.MonkeyPatch):
    parents = iter([41, 41, 1])  # the worker, still; then gone, so the host belongs to another
    monkeypatch.setattr(os, "getppid", lambda: next(parents))
    monkeypatch.setattr(parent_watch, "LOOK_EVERY_S", 0)

    def exit_(code: int) -> None:
        raise Ended(code)

    monkeypatch.setattr(os, "_exit", exit_)

    with pytest.raises(Ended, match=str(parent_watch.ORPHANED)):
        parent_watch._looked_at(41)  # pyright: ignore[reportPrivateUsage]


def test_watching_starts_a_thread_of_its_own(monkeypatch: pytest.MonkeyPatch):
    watched: list[int] = []
    done = threading.Event()

    def watch(parent: int) -> None:
        watched.append(parent)
        done.set()

    monkeypatch.setattr(parent_watch, "_looked_at", watch)
    monkeypatch.setattr(parent_watch, "_WATCHES", {"win32": watch})
    monkeypatch.setattr(os, "getppid", lambda: 41)

    parent_watch.watch_parent()

    assert done.wait(5)
    assert watched == [41]


def test_the_worker_named_in_the_environment_is_taken_out_of_it(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FCON_WORKER_PID", "41")
    watched: list[int] = []
    monkeypatch.setattr(parent_watch, "_looked_at", watched.append)
    monkeypatch.setattr(parent_watch, "_WATCHES", {})

    parent_watch.watch_parent()

    assert "FCON_WORKER_PID" not in os.environ
