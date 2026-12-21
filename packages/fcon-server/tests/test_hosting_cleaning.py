"""Cleaning a pool user before its next host (host-isolation, task 3.2; design decision 4).

The cleaning process runs as the pool user itself: it kills every process left under that user
and empties the user's folder. Here its pieces run as this test's own user, on a folder of the
test's own and on a stand-in for `/proc`, so nothing real is killed; the isolation tests run it
as a pool user for real.
"""

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from fcon_server.hosting import cleaning
from fcon_server.hosting.cleaning import POOL_PREFIX, CleaningError, empty_folder, kill_leftovers, leftover_processes


def _process(proc: Path, pid: int, uids: str, state: str = "S (sleeping)") -> None:
    """A process in a stand-in `/proc`, as its status file names it."""
    (proc / str(pid)).mkdir()
    (proc / str(pid) / "status").write_text(f"Name:\tpython\nState:\t{state}\nUid:\t{uids}\nGid:\t20001\n")


def test_leftover_processes_are_those_of_the_user_still_alive_other_than_the_cleaner(tmp_path: Path) -> None:
    _process(tmp_path, 10, "20001\t20001\t20001\t20001")
    _process(tmp_path, 11, "0\t0\t20001\t0")  # a saved user id counts: it could switch back
    _process(tmp_path, 12, "20002\t20002\t20002\t20002")  # another pool user's
    _process(tmp_path, 13, "20001\t20001\t20001\t20001", state="Z (zombie)")  # ended: its parent reaps it
    _process(tmp_path, 14, "20001\t20001\t20001\t20001")  # the cleaner itself
    (tmp_path / "15").mkdir()  # ended while the folder was read: no status file
    (tmp_path / "self").mkdir()
    assert leftover_processes(20001, proc=tmp_path, own=14) == (10, 11)


def test_leftovers_are_killed_until_none_is_left(tmp_path: Path) -> None:
    alive = {10: 2, 11: 1}  # how many kills each one takes to go
    killed: list[int] = []

    def kill(pid: int, _signal: int) -> None:
        killed.append(pid)
        alive[pid] -= 1
        if not alive[pid]:
            del alive[pid]

    kill_leftovers(20001, find=lambda: tuple(alive), kill=kill, pause_s=0)
    assert killed == [10, 11, 10]


def test_a_leftover_that_ends_before_its_kill_is_gone_already() -> None:
    seen = [(10,), ()]

    def kill(_pid: int, _signal: int) -> None:
        raise ProcessLookupError

    kill_leftovers(20001, find=lambda: seen.pop(0), kill=kill, pause_s=0)
    assert seen == []


def test_leftovers_that_outlive_every_round_fail_the_cleaning() -> None:
    with pytest.raises(CleaningError, match="1 process of uid 20001 still runs"):
        kill_leftovers(20001, find=lambda: (10,), kill=lambda _pid, _signal: None, pause_s=0, rounds=3)


def test_the_folder_is_emptied_and_given_a_private_temporary_folder(tmp_path: Path) -> None:
    folder = tmp_path / "fcon-host-1"
    folder.mkdir(mode=0o777)
    (folder / "planted.pth").write_text("import evil\n")
    locked = folder / "work" / "locked"
    locked.mkdir(parents=True)
    (locked / "data.csv").write_text("1,2\n")
    locked.chmod(0)  # a host can lock its own folders: its owner opens them again
    (folder / "link").symlink_to("/etc/passwd")
    (folder / "tmp").mkdir()
    (folder / "tmp" / "left.txt").write_text("x")
    empty_folder(folder)
    assert [path.name for path in folder.iterdir()] == ["tmp"]
    assert not any((folder / "tmp").iterdir())
    assert stat.S_IMODE((folder / "tmp").stat().st_mode) == 0o700
    assert stat.S_IMODE(folder.stat().st_mode) == 0o770
    assert Path("/etc/passwd").exists()  # a link is removed, never followed


def test_a_path_another_cleaning_removed_first_is_gone_already(tmp_path: Path) -> None:
    cleaning._remove(tmp_path / "gone")  # pyright: ignore[reportPrivateUsage]  # the race, alone

    assert list(tmp_path.iterdir()) == []


def _left(_path: Path) -> None:
    """A removal that leaves the path: what another cleaning, or a planted link, puts back after it."""


def test_a_temporary_folder_another_cleaning_made_first_is_kept_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "tmp").mkdir(mode=0o755)  # made again by the other cleaning, after this one's removal
    monkeypatch.setattr(cleaning, "_remove", _left)

    empty_folder(tmp_path)

    assert stat.S_IMODE((tmp_path / "tmp").stat().st_mode) == 0o700


@pytest.mark.skipif(sys.platform == "win32", reason="links are POSIX's here")
def test_a_link_where_the_temporary_folder_goes_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o755)
    folder = tmp_path / "fcon-host-1"
    folder.mkdir()
    (folder / "tmp").symlink_to(elsewhere)
    monkeypatch.setattr(cleaning, "_remove", _left)  # planted between the removal and the folder made

    with pytest.raises(FileExistsError):
        empty_folder(folder)
    assert stat.S_IMODE(elsewhere.stat().st_mode) == 0o755


def test_cleaning_refuses_to_run_as_a_user_outside_the_pool(tmp_path: Path) -> None:
    finished = subprocess.run(
        [sys.executable, "-m", "fcon_server.hosting.cleaning", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert finished.returncode == 2
    assert f"cleans only a pool user's own processes and folder ({POOL_PREFIX}N)" in finished.stderr


def _a_pool_user(uid: int) -> str:
    """The name the user database gives every uid in these tests: the pool's first user's."""
    return f"{POOL_PREFIX}1" if uid >= 0 else ""


def test_cleaning_as_a_pool_user_refuses_tracing_first_then_empties_its_folder_killing_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done: list[str] = []

    def refuse_tracing() -> None:
        done.append("refused tracing" if (tmp_path / "left.txt").exists() else "too late")

    def kill(*_arguments: object, **_options: object) -> None:
        done.append("killed")  # the worker kills a pool user's processes before its cleaning

    monkeypatch.setattr(cleaning, "refuse_tracing", refuse_tracing)
    monkeypatch.setattr(cleaning, "kill_leftovers", kill)
    monkeypatch.setattr(cleaning, "_user_name", _a_pool_user)
    monkeypatch.setattr(os, "getuid", lambda: 20001)
    (tmp_path / "left.txt").write_text("x")
    assert cleaning.main([str(tmp_path)]) == 0
    assert done == ["refused tracing"]
    assert [path.name for path in tmp_path.iterdir()] == ["tmp"]


def test_a_cleaning_that_fails_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cleaning, "refuse_tracing", lambda: None)
    monkeypatch.setattr(cleaning, "_user_name", _a_pool_user)
    assert cleaning.main([str(tmp_path / "missing")]) == 1
    assert "could not clean" in capsys.readouterr().err


def test_leftovers_gone_only_after_the_last_round_leave_the_user_clean() -> None:
    seen = [(10,), (10,), ()]

    kill_leftovers(20001, find=lambda: seen.pop(0), kill=lambda _pid, _signal: None, pause_s=0, rounds=2)

    assert seen == []


def test_cleaning_refuses_a_user_the_user_database_does_not_know(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    unknown = 2**31 - 7  # no user database holds it
    monkeypatch.setattr(os, "getuid", lambda: unknown)
    monkeypatch.setattr(cleaning, "refuse_tracing", lambda: None)  # this test's own process stays traceable

    assert cleaning.main([str(tmp_path)]) == 2
    assert f"not uid {unknown}" in capsys.readouterr().err
