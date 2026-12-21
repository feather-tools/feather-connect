"""Cleaning a pool user before its next host: run as `python -I -m fcon_server.hosting.cleaning <folder>` (host-isolation, decision 4).

The worker starts this as the pool user itself (`fcon_server.hosting.users`), never as root: it
kills every process left under that user, so nothing of one host watches the next, and empties the
user's folder, so nothing one host planted there reaches the next, then makes its private
temporary folder. Running as the user needs no right beyond switching to it: the kernel lets a user
kill and delete only what is its own. It refuses to run as a user outside the pool, so it can
never kill a person's or the worker's own processes. Standard library only: it starts before
anything else of the product, and is short.
"""

import os
import signal
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

if (
    sys.platform != "win32"
):  # pragma: no branch  # POSIX's user database; the worker imports this module's names everywhere
    import pwd

POOL_PREFIX = "fcon-host-"  # the pool's users are fcon-host-1 to fcon-host-N (the image's Dockerfile)
TEMPORARY = "tmp"  # the host's temporary folder, inside its folder
FOLDER_MODE = 0o770  # the user's, and root's group's, so the worker can start a host in it (design decision 4)
_PRIVATE = 0o700
_ROUNDS = 100  # kills of the leftovers, `_PAUSE_S` apart, before the cleaning fails
_PAUSE_S = 0.01
_PROC = Path("/proc")


class CleaningError(Exception):
    """A pool user's leftovers could not all be killed: the user is not given to another host."""


def leftover_processes(uid: int, proc: Path = _PROC, own: int | None = None) -> tuple[int, ...]:
    """The processes still alive under `uid`, by any of their user ids, other than `own` (this one), oldest first.

    A saved user id counts, since its process could switch back to it; an ended process (a
    zombie) does not, since its parent reaps it and it runs nothing.
    """
    own = os.getpid() if own is None else own
    found: list[int] = []
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == own:
            continue
        try:
            status = (entry / "status").read_text(encoding="utf-8", errors="replace")
        except OSError:  # it ended while the folder was read
            continue
        fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
        if not fields.get("State", "").strip().startswith("Z") and str(uid) in fields.get("Uid", "").split():
            found.append(int(entry.name))
    return tuple(sorted(found))


def kill_leftovers(
    uid: int,
    *,
    find: Callable[[], tuple[int, ...]] | None = None,
    kill: Callable[[int, int], None] = os.kill,
    rounds: int = _ROUNDS,
    pause_s: float = _PAUSE_S,
) -> None:
    """Kills every process left under `uid` (as `find` finds them), round after round, until none is left.

    Raises `CleaningError` when some still run after `rounds`: a process that keeps starting
    others outruns the kills, so the user is not given out again.
    """
    find = find or (lambda: leftover_processes(uid))
    for _ in range(rounds):
        left = find()
        if not left:
            return
        for pid in left:
            try:
                kill(pid, signal.SIGKILL)
            except ProcessLookupError:  # it ended between the look and the kill: gone already
                continue
        time.sleep(pause_s)
    left = find()
    if left:
        raise CleaningError(f"{len(left)} process of uid {uid} still runs after {rounds} rounds of kills")


def _remove(path: Path) -> None:
    """Removes `path`: a link or file at once, a folder once it is opened to its owner and emptied; never follows a link."""
    if path.is_symlink() or not path.is_dir():
        path.unlink()
        return
    path.chmod(_PRIVATE)  # a host may have locked its own folder; its owner opens it again
    for child in path.iterdir():
        _remove(child)
    path.rmdir()


def empty_folder(folder: Path) -> None:
    """Empties the pool user's `folder`, sets it back to `FOLDER_MODE`, and makes its private temporary folder."""
    folder.chmod(FOLDER_MODE)
    for child in folder.iterdir():
        _remove(child)
    temporary = folder / TEMPORARY
    temporary.mkdir()
    temporary.chmod(_PRIVATE)


def _user_name(uid: int) -> str:
    """The name of the user `uid`, or "" when the user database has none."""
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return ""


def main(argv: Sequence[str]) -> int:
    """Cleans this process's own pool user and its folder `argv[0]`: 0 when clean, 1 when not, 2 outside the pool."""
    uid = os.getuid()
    if not _user_name(uid).startswith(POOL_PREFIX):
        print(
            f"cleaning: cleans only a pool user's own processes and folder ({POOL_PREFIX}N), not uid {uid}",
            file=sys.stderr,
        )
        return 2
    try:
        kill_leftovers(uid)
        empty_folder(Path(argv[0]))
    except (CleaningError, OSError) as err:
        print(f"cleaning: could not clean uid {uid}: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - run by the worker as a pool user, in a process of its own
    sys.exit(main(sys.argv[1:]))
