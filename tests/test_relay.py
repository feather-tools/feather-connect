"""The relay between two programs (scripts/relay.py): it passes on, slows, cuts, refuses, silences and keeps back answers."""

import contextlib
import socket
import threading
import time
from collections.abc import Iterator

import pytest
from relay import Relay


@pytest.fixture
def echo() -> Iterator[tuple[str, int]]:
    """A program that answers each message with itself, in capitals, until its asker ends."""
    listener = socket.create_server(("127.0.0.1", 0))

    def answer(connection: socket.socket) -> None:
        with connection:
            try:
                while data := connection.recv(1024):
                    connection.sendall(data.upper())
            except OSError:
                return

    def serve() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=answer, args=(connection,), daemon=True).start()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield listener.getsockname()
    # The shutdown wakes the accept on Linux; Windows refuses it on a listener, and the close wakes it there.
    with contextlib.suppress(OSError):
        listener.shutdown(socket.SHUT_RDWR)
    listener.close()
    thread.join()


@pytest.fixture
def relay(echo: tuple[str, int]) -> Iterator[Relay]:
    with Relay(echo).running() as running:
        yield running


def connected(relay: Relay) -> socket.socket:
    return socket.create_connection(("127.0.0.1", relay.port), timeout=5)


def says(asker: socket.socket, text: bytes) -> bytes:
    asker.sendall(text)
    return asker.recv(1024)


def is_ended(asker: socket.socket) -> bool:
    try:
        return asker.recv(1024) == b""
    except ConnectionResetError:
        return True


def test_it_passes_on_both_ways_until_the_asker_ends(relay: Relay):
    with connected(relay) as asker:
        assert says(asker, b"hello") == b"HELLO"


def test_a_slow_relay_delays_each_answer(relay: Relay):
    relay.slow(0.1)
    with connected(relay) as asker:
        started = time.monotonic()

        assert says(asker, b"hello") == b"HELLO"

        assert time.monotonic() - started >= 0.1


def test_a_cut_breaks_the_connections_open_and_takes_new_ones(relay: Relay):
    with connected(relay) as asker, connected(relay) as after:
        says(asker, b"hello")
        says(after, b"hello")

        relay.cut()

        assert is_ended(asker)
        with connected(relay) as new:
            assert says(new, b"again") == b"AGAIN"


def test_a_relay_that_refuses_closes_each_new_connection_until_restored(relay: Relay):
    relay.refuse()
    with connected(relay) as refused:
        assert is_ended(refused)

    relay.restore()

    with connected(relay) as asker:
        assert says(asker, b"hello") == b"HELLO"


def test_a_silent_relay_passes_nothing_on_and_closes_nothing(relay: Relay):
    with connected(relay) as asker:
        says(asker, b"hello")
        relay.silence()
        asker.settimeout(0.2)

        with pytest.raises(TimeoutError):
            says(asker, b"anyone")

        asker.settimeout(5)
        relay.restore()
        assert asker.recv(1024) == b"ANYONE"


def test_what_a_silent_relay_holds_ends_when_it_is_cut(relay: Relay):
    with connected(relay) as asker:
        says(asker, b"hello")
        relay.silence()
        asker.sendall(b"anyone")

        relay.cut()

        assert is_ended(asker)


def test_a_connection_on_its_way_as_the_relay_begins_to_refuse_is_refused_too(
    relay: Relay, echo: tuple[str, int], monkeypatch: pytest.MonkeyPatch
):
    connect = socket.create_connection

    def refused_meanwhile(address: tuple[str, int], timeout: float) -> socket.socket:
        if address == echo:
            relay.refuse()
        return connect(address, timeout)

    monkeypatch.setattr(socket, "create_connection", refused_meanwhile)

    with connected(relay) as asker:
        assert is_ended(asker)


def test_an_answer_kept_back_arrives_once_restored(relay: Relay):
    relay.keep_back_answers()
    with connected(relay) as asker:
        asker.sendall(b"hello")
        relay.wait_kept_back()

        relay.restore()

        assert asker.recv(1024) == b"HELLO"


def test_an_answer_kept_back_never_arrives_once_cut(relay: Relay):
    for _ in range(20):  # the race this guards against was lost every other time
        relay.keep_back_answers()
        with connected(relay) as asker:
            asker.sendall(b"hello")
            relay.wait_kept_back()

            relay.cut()

            assert is_ended(asker)
        relay.restore()


def test_a_wait_for_an_answer_that_never_comes_says_so(relay: Relay):
    with pytest.raises(AssertionError, match="no answer came to keep back within 0 s"):
        relay.wait_kept_back(timeout_s=0.01)


def test_a_connection_to_a_target_that_is_down_is_closed(free_port: int):
    with Relay(("127.0.0.1", free_port)).running() as relay, connected(relay) as asker:
        assert is_ended(asker)
