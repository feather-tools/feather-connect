"""The crash tests' own harness (`crash_kit`): a kill comes where it is asked for, and a dead process writes nothing (fault-tests, T8)."""

import re
import threading
from collections.abc import Callable
from pathlib import Path

import psycopg
import pytest
from crash_kit import (
    Kill,
    Killable,
    KnownFaultError,
    LostAnswer,
    NoConnection,
    Opens,
    WorkerKilled,
    kill_around_each_write,
    known_fault,
    must,
)

from fcon_server.store.transaction import ConnectionSource

HERE = Path(__file__).parent


def write(connections: Killable) -> None:
    with connections.connection() as connection:
        connection.execute("SELECT 1")


@pytest.mark.database
class TestAKill:
    def test_right_after_a_write_ends_the_process_there(self, store_source: ConnectionSource):
        connections = Killable(store_source, Kill(2))
        write(connections)

        with pytest.raises(WorkerKilled):
            write(connections)

        assert (connections.writes, connections.is_dead) == (2, True)
        with pytest.raises(WorkerKilled):
            write(connections)
        assert connections.writes == 2

    def test_just_before_the_next_write_lets_what_comes_between_happen(self, store_source: ConnectionSource):
        connections = Killable(store_source, Kill(1, is_before_next=True))
        write(connections)
        assert not connections.is_dead  # here a system outside is asked

        with pytest.raises(WorkerKilled):
            write(connections)

        assert connections.writes == 1

    def test_before_the_first_write_that_finds_a_condition_true(self, store_source: ConnectionSource):
        acted: list[bool] = []
        connections = Killable(store_source, lambda: bool(acted))
        write(connections)
        acted.append(True)

        with pytest.raises(WorkerKilled):
            write(connections)

    def test_ends_the_threads_that_renew_a_lease_too_without_counting_their_writes(
        self, store_source: ConnectionSource
    ):
        connections = Killable(store_source, Kill(1))
        said: list[BaseException] = []

        def renew() -> None:
            try:
                write(connections)
            except psycopg.OperationalError as err:
                said.append(err)

        in_a_thread(renew)
        assert connections.writes == 0
        with pytest.raises(WorkerKilled):
            write(connections)

        in_a_thread(renew)

        assert [str(each) for each in said] == ["the process of this thread was killed"]


def in_a_thread(step: Callable[[], None]) -> None:
    thread = threading.Thread(target=step)
    thread.start()
    thread.join()


@pytest.mark.database
def test_a_lost_answer_says_a_write_failed_that_was_made_and_the_process_lives_on(store_source: ConnectionSource):
    connections = Killable(store_source, LostAnswer(1))

    with pytest.raises(psycopg.OperationalError, match="the connection broke"):
        write(connections)

    write(connections)
    assert connections.writes == 2


@pytest.mark.database
def test_no_connection_leaves_a_write_out_once(store_source: ConnectionSource):
    connections = Killable(store_source, NoConnection(1))

    with pytest.raises(psycopg.OperationalError, match="can't be reached"):
        write(connections)

    write(connections)
    assert connections.writes == 1


@pytest.mark.database
@pytest.mark.usefixtures("empty_queue")
def test_a_kill_that_never_comes_and_a_double_are_both_said(opens: Opens):
    with opens("polled-copy") as hub:
        hub.outside.recognises("polled-out", "nothing")

        def begin() -> None:
            hub.outside.change({"id": 1})
            hub.start("polled-copy")

        with pytest.raises(
            AssertionError, match=r"killed at Kill\(write=\d+, is_before_next=True\) .*took effect twice"
        ):
            kill_around_each_write(hub, begin, lambda: hub.settled("polled-out"))


class TestAKnownFault:
    def test_names_its_issue(self):
        assert known_fault("#202", "it sticks").kwargs["reason"] == "#202: it sticks"
        assert known_fault("#47 C", "it lands late").kwargs["strict"] is True
        with pytest.raises(AssertionError, match="names its issue, not 'someday'"):
            known_fault("someday", "it sticks")

    def test_is_all_that_a_test_of_one_may_fail_with(self):
        must(True, "nothing is wrong")
        with pytest.raises(KnownFaultError, match="twice"):
            must(False, "twice")

    def test_is_the_only_mark_the_crash_tests_expect_a_failure_with(self):
        files = [each for each in HERE.glob("test_crash_*.py") if each != Path(__file__)]

        assert files
        assert [each.name for each in files if re.search(r"xfail|\bskip", each.read_text(encoding="utf-8"))] == []
