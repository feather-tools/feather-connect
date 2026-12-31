"""Fixtures of the command line's tests.

`fcon`: runs the command line in this process and gives its exit code and what it printed.
`project`: a new project `shop-flows` with the flow `orders-sync`, made by `fcon new` in the
test's own folder, which becomes the current folder.
`serve`: a starter of the whole server, on this machine and the session's database, for the server
commands' tests; each is stopped when the test ends.
"""

import logging
import socket
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import uvicorn

from fcon_server.app import create_app
from fcon_server.signing import SecretKeys

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
STARTS_WITHIN_S = 10


@pytest.fixture(autouse=True)
def restore_root_logger() -> Iterator[None]:
    """configure_logging() replaces the root logger's handler: each test gets it back."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


type Fcon = Callable[..., tuple[int, str]]


@pytest.fixture
def fcon(capsys: pytest.CaptureFixture[str]) -> Fcon:
    """Runs `fcon <arguments>` in this process: its exit code, and its stdout and stderr together."""
    from fcon_cli.main import main

    def run(*arguments: str) -> tuple[int, str]:
        code = main(list(arguments))
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return run


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fcon: Fcon) -> Path:
    """The folder of a new project `shop-flows` with the flow `orders-sync`, the current folder."""
    folder = tmp_path / "shop-flows"
    folder.mkdir()
    monkeypatch.chdir(folder)
    code, output = fcon("new", "flow", "orders-sync")
    assert code == 0, output
    return folder


type Serve = Callable[..., str]


@pytest.fixture
def serve(database_url: str) -> Iterator[Serve]:
    """A starter of the whole server on 127.0.0.1, on the session's database, that gives its address."""
    running: list[tuple[uvicorn.Server, threading.Thread, socket.socket]] = []

    def start(environment: str = "staging", *, protected: bool = False) -> str:
        """Starts the server as `environment`, waits until it listens, and gives its address."""
        app = create_app(database_url, keys=KEYS, environment=environment, protected=protected, pool_size=1)
        listening = socket.create_server(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_config=None))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listening]}, daemon=True)
        thread.start()
        running.append((server, thread, listening))
        deadline = time.monotonic() + STARTS_WITHIN_S
        while not server.started:  # waits for the condition, never a fixed time
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.01)
        return f"http://127.0.0.1:{listening.getsockname()[1]}"

    yield start
    for server, thread, listening in running:
        server.should_exit = True
        thread.join()
        listening.close()
