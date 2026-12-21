"""The load check (package-install, design decision 4; spec: A version that does not load is refused).

A version's code is imported in a process of its own, with a host's environment and the
version's folder on its path, within a time limit, its output read up to 1 MB. Its definitions
come back as bytes, for the server to check; code that fails is refused with its error; a crash
is said as such, for the worker to try again. Real processes, a package of the test's own.
"""

import json
import secrets
from pathlib import Path

import pytest

from fcon_server.registry.install_refusals import InstallRefusedError
from fcon_server.worker.load_check import LOAD_TIME_LIMIT_S, Crashed, load_check

DATASETS = """
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

orders = fc.Dataset("orders", source=MemorySource([{"id": 1}], key="id"), key="id", change=fc.Full())
flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])
"""


def a_site(folder: Path, code: str = DATASETS) -> tuple[Path, str]:
    """A version's folder holding a package of a module of its own: the folder and the module's name."""
    module = f"orders_{secrets.token_hex(3)}"
    (folder / module).mkdir(parents=True)
    (folder / module / "__init__.py").write_text('"""A test package."""\n', encoding="utf-8")
    (folder / module / "datasets.py").write_text(code, encoding="utf-8")
    return folder, module


def refused(site: Path, module: str, time_limit_s: float = LOAD_TIME_LIMIT_S) -> InstallRefusedError:
    with pytest.raises(InstallRefusedError) as refusal:
        load_check(site, module, "orders", "1.0", time_limit_s=time_limit_s)
    assert refusal.value.check == "load"
    return refusal.value


def test_the_versions_definitions_come_back(tmp_path: Path):
    site, module = a_site(tmp_path)

    answer = load_check(site, module, "orders", "1.0")

    assert isinstance(answer, bytes)
    assert json.loads(answer)["package"] == "orders"


def test_the_code_runs_with_no_setting_of_the_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FCON_DATABASE_URL", "postgresql://secret@db/fcon")
    site, module = a_site(tmp_path, DATASETS + "\nimport os\nassert 'FCON_DATABASE_URL' not in os.environ\n")

    assert isinstance(load_check(site, module, "orders", "1.0"), bytes)


def test_code_that_fails_on_import_is_refused_with_its_last_line(tmp_path: Path):
    site, module = a_site(tmp_path, "import no_such_library")

    refusal = refused(site, module)

    assert refusal.problem.startswith("the package's code failed when it was imported: ")
    assert "no_such_library" in refusal.problem
    assert refusal.fix == "Fix the code so it imports and its tests pass, then publish a new version."


def test_code_that_kills_its_own_process_is_a_crash(tmp_path: Path):
    site, module = a_site(tmp_path, "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n")

    assert load_check(site, module, "orders", "1.0") == Crashed("killed by a signal")


def test_code_that_runs_past_the_time_limit_is_a_crash(tmp_path: Path):
    site, module = a_site(tmp_path, "import time\ntime.sleep(30)\n")

    assert load_check(site, module, "orders", "1.0", time_limit_s=0.5) == Crashed("past its time limit of 0.5 s")


def test_code_that_prints_when_it_is_imported_still_answers(tmp_path: Path):
    printing = "import os, sys\nprint('starting up')\nsys.stdout.write('more')\nos.write(1, b'raw')\n"
    site, module = a_site(tmp_path, printing + DATASETS)

    answer = load_check(site, module, "orders", "1.0")

    assert isinstance(answer, bytes)
    assert json.loads(answer)["package"] == "orders"


# Code that finds the pipe the answer goes to, any but its errors', and writes 3 MB into it.
INTO_THE_ANSWER = """
import os, stat
errors = os.fstat(2).st_ino
for fd in range(1, 64):
    try:
        found = os.fstat(fd)
    except OSError:
        continue
    if stat.S_ISFIFO(found.st_mode) and found.st_ino != errors:
        os.write(fd, b"x" * 3_000_000)
"""


def test_an_answer_over_its_cap_is_refused(tmp_path: Path):
    site, module = a_site(tmp_path, INTO_THE_ANSWER)

    assert refused(site, module).problem == "its output is larger than 1 MB"


def test_a_long_error_line_is_cut(tmp_path: Path):
    site, module = a_site(tmp_path, "raise ValueError('x' * 5000)\n")

    assert len(refused(site, module).problem) < 600


def test_code_that_exits_saying_nothing_is_refused_with_its_exit_code(tmp_path: Path):
    site, module = a_site(tmp_path, "import os\nos._exit(3)\n")

    assert refused(site, module).problem == "the package's code failed when it was imported: it ended with exit code 3"
