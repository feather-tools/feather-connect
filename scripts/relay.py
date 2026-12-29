"""A relay between two programs that a test can slow, cut or silence (fault-tests, design decision 3).

It listens on a port of 127.0.0.1 and passes each connection on to a target, both ways. While it runs, the
test can make what it carries arrive late (`slow`), break every connection (`cut`), and refuse new ones too
until `restore`, stop passing anything on while the connections stay open, as a network that lost its way
does (`silence`), or pass on what is asked and keep back what is answered (`keep_back_answers`).

It uses the standard library alone, as `outside_systems.py` does.
"""

import contextlib
import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from typing import Literal

type Mode = Literal["passing", "silent", "keeping back answers", "refusing"]
type Side = Literal["asked", "answered"]

CHUNK = 65_536  # bytes read at once
CONNECT_TIMEOUT_S = 5.0


class Relay:
    """Passes connections on to `target` (a host and a port) while `running`, as the test tells it to."""

    def __init__(self, target: tuple[str, int], port: int = 0) -> None:
        self._target = target
        self._listener = socket.create_server(("127.0.0.1", port), backlog=128)
        self._changed = threading.Condition()  # guards everything below
        self._mode: Mode = "passing"
        self._delay_s = 0.0
        self._open: set[socket.socket] = set()
        self._kept_back: set[socket.socket] = set()  # those whose answers wait, kept back

    @property
    def port(self) -> int:
        """The port it listens on."""
        return int(self._listener.getsockname()[1])

    @contextmanager
    def running(self) -> Generator[Relay]:
        """Passes connections on while the block runs; every one is closed at its end."""
        accepting = threading.Thread(target=self._accept, name="relay", daemon=True)
        accepting.start()
        try:
            yield self
        finally:
            with contextlib.suppress(OSError):
                self._listener.shutdown(socket.SHUT_RDWR)  # wakes the thread that accepts
            self._listener.close()
            accepting.join()
            self.cut()

    def slow(self, delay_s: float) -> None:
        """Every answer arrives this much later from now on; 0 for none."""
        with self._changed:
            self._delay_s = delay_s

    def silence(self) -> None:
        """Passes nothing on from now on, either way, on any connection, until `restore`: none is closed."""
        self._set("silent")

    def keep_back_answers(self) -> None:
        """Passes on what is asked and keeps back what is answered, from now on, until `restore`."""
        self._set("keeping back answers")

    def wait_kept_back(self, timeout_s: float = 30.0) -> None:
        """Waits until an answer is kept back."""
        with self._changed:
            if not self._changed.wait_for(lambda: bool(self._kept_back), timeout_s):
                raise AssertionError(f"no answer came to keep back within {timeout_s:.0f} s")

    def refuse(self) -> None:
        """Breaks every connection and closes each new one at once, until `restore`."""
        self._cut("refusing")

    def restore(self) -> None:
        """Passes everything on again, what was kept back first."""
        self._set("passing")

    def cut(self) -> None:
        """Breaks every connection open now; a new one is passed on as before."""
        self._cut(None)

    def _cut(self, mode: Mode | None) -> None:
        """Breaks every open connection, in one move with the new mode when there is one: nothing kept back slips out."""
        with self._changed:
            self._mode = mode or self._mode
            cut, self._open = self._open, set()
            self._kept_back.clear()
            self._changed.notify_all()
        for each in cut:
            _close(each)

    def _set(self, mode: Mode) -> None:
        with self._changed:
            self._mode = mode
            self._changed.notify_all()

    def _accept(self) -> None:
        """Takes each connection and passes it on, on two threads of its own, until the listener is closed."""
        while True:
            try:
                asker, _ = self._listener.accept()
            except OSError:
                return
            with self._changed:
                is_refusing = self._mode == "refusing"
            if is_refusing:
                _close(asker)
                continue
            threading.Thread(target=self._carry, args=(asker,), name="relay-connection", daemon=True).start()

    def _carry(self, asker: socket.socket) -> None:
        """Passes one connection on, both ways, until either side ends it."""
        try:
            answerer = socket.create_connection(self._target, CONNECT_TIMEOUT_S)
        except OSError:  # the target is down: so is the connection
            _close(asker)
            return
        answerer.settimeout(None)
        for each in (asker, answerer):
            each.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with self._changed:
            is_refused = self._mode == "refusing"  # told so while this one was on its way
            self._open |= set() if is_refused else {asker, answerer}
        if is_refused:
            _close(asker)
            _close(answerer)
            return
        back = threading.Thread(target=self._pass_on, args=(answerer, asker, "answered"), daemon=True)
        back.start()
        self._pass_on(asker, answerer, "asked")
        back.join()
        with self._changed:
            self._open -= {asker, answerer}

    def _pass_on(self, source: socket.socket, target: socket.socket, side: Side) -> None:
        """Passes what `source` sends on to `target` until it ends, then ends both."""
        with contextlib.suppress(OSError):  # either end broken: the same as ended
            while data := source.recv(CHUNK):
                if not self._wait_to_pass(target, side):
                    break  # cut while it waited: what it carried never arrives
                target.sendall(data)
        self._wait_to_pass(target, side)  # its end is news too: a silent network does not carry it
        _close(source)
        _close(target)

    def _wait_to_pass(self, target: socket.socket, side: Side) -> bool:
        """Waits as the test told the relay to: the delay of an answer, or until what is kept may go; whether it may, not cut."""
        with self._changed:
            delay_s = self._delay_s if side == "answered" else 0.0
            blocked: set[Mode] = {"silent", "keeping back answers"} if side == "answered" else {"silent"}
            if self._mode in blocked:
                if side == "answered" and target in self._open:
                    self._kept_back.add(target)
                self._changed.notify_all()
                self._changed.wait_for(lambda: self._mode not in blocked or target not in self._open)
                self._kept_back.discard(target)
        if delay_s:
            time.sleep(delay_s)
        with self._changed:
            return target in self._open


def _close(each: socket.socket) -> None:
    """Ends a connection both ways, whatever state it is in."""
    with contextlib.suppress(OSError):
        each.shutdown(socket.SHUT_RDWR)
    each.close()
