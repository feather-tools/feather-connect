"""Rehearse a restore to a point in time, locally with Docker, and time it (R15.5, #128).

    uv run scripts/restore_drill.py          # the report as text
    uv run scripts/restore_drill.py --json   # the same report as JSON

Needs Linux, Docker and the image postgres:18 already pulled (`docker pull postgres:18`); it pulls
nothing. It starts a Postgres 18 that archives its WAL, makes the product's database as
docs/deploy.md's one-time SQL does, upgrades it and adds users with the workspace's own `fcon`, takes
a base backup with pg_basebackup, adds more users, notes the restore point, deletes users by
mistake and adds one more. Then it restores a scratch Postgres from the base backup and the archive
to the point, runs `fcon db status` and `fcon server` on it, and checks what came back. Its
containers and volume have names of their own and the label `fcon-restore-drill`, and are removed
at the end, after a failure or Ctrl+C too. Exit code 0 when every check passes, 1 when one fails, 2
when the drill could not finish. The checks and the report are in scripts/restore_report.py; the
guide is docs/runbook.md, Backups and a restore to a point in time.
"""

import argparse
import contextlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, LiteralString

import psycopg
from psycopg import sql
from restore_report import (
    Check,
    Report,
    Step,
    Users,
    data_checks,
    format_report,
    readiness_check,
    report_json,
    status_check,
)

IMAGE = "postgres:18"
LABEL = "fcon-restore-drill"  # every container and volume of the drill carries it, to find leftovers
ARCHIVE_TIMEOUT_S = 10  # the drill's own, so it waits little; production keeps at most 300 s
WAIT_S = 120  # how long one wait lasts before the drill gives up, so it never waits forever
ARCHIVE = "/drill/archive"
BACKUP = "/drill/backup"
# Copy, then rename: the archive never holds half a segment, and a segment there is never replaced.
ARCHIVE_COMMAND = f"test ! -f {ARCHIVE}/%f && cp %p {ARCHIVE}/%f.part && mv {ARCHIVE}/%f.part {ARCHIVE}/%f"
RESTORE_COMMAND = f"cp {ARCHIVE}/%f %p"
SEGMENT_NAME_LENGTH = 24  # a WAL segment's file name; a .backup or .history file's is longer

type Run = Callable[[Sequence[str]], str]


class DrillError(Exception):
    """A step of the drill failed; the message says which and why, never a password."""


@dataclass(frozen=True)
class Names:
    """The names of one run's own Docker objects: two containers and the volume they share."""

    run: str

    @property
    def primary(self) -> str:
        """The container of the server that is backed up and then damaged."""
        return f"{self.run}-primary"

    @property
    def restored(self) -> str:
        """The container of the scratch server restored to the point."""
        return f"{self.run}-restored"

    @property
    def volume(self) -> str:
        """The volume holding the WAL archive and the base backup, which both containers mount."""
        return self.run


@dataclass(frozen=True)
class Passwords:
    """The drill's passwords: Postgres's superuser, the product's owner user and its app user."""

    superuser: str = field(repr=False)
    owner: str = field(repr=False)
    app: str = field(repr=False)


DRILL_USERS = Users(
    before_backup=("drill-admin@example.com", "before-backup-1@example.com", "before-backup-2@example.com"),
    after_backup=("after-backup-1@example.com", "after-backup-2@example.com"),
    deleted=("before-backup-1@example.com", "after-backup-1@example.com"),
    after_mistake=("after-mistake-1@example.com",),
)


@dataclass(frozen=True)
class Pace:
    """How the drill reads elapsed seconds and pauses: the real clock, or a test's."""

    elapsed: Callable[[], float] = time.monotonic
    pause: Callable[[float], None] = time.sleep


class Timer:
    """Times the drill's steps in order, announcing each on stderr as it starts."""

    def __init__(self, pace: Pace) -> None:
        self._pace = pace
        self.steps: list[Step] = []

    @contextlib.contextmanager
    def step(self, name: str, *, is_restore: bool = False) -> Generator[None]:
        """Times the block as the step `name`; raises DrillError naming the step when the block fails."""
        print(f"- {name}", file=sys.stderr, flush=True)
        started = self._pace.elapsed()
        try:
            yield
        except (DrillError, psycopg.Error, OSError, subprocess.SubprocessError) as err:
            raise DrillError(f"{name} failed: {err}") from err
        self.steps.append(Step(name, self._pace.elapsed() - started, is_restore=is_restore))


def new_names() -> Names:
    """Names no other run of the drill has."""
    return Names(f"fcon-drill-{secrets.token_hex(4)}")


def new_passwords() -> Passwords:
    """Random hex passwords, which go into a database address as they are (docs/deploy.md)."""
    return Passwords(secrets.token_hex(16), secrets.token_hex(16), secrets.token_hex(16))


def volume_command(names: Names) -> list[str]:
    """The command that makes the drill's volume, with its label."""
    return ["docker", "volume", "create", "--label", LABEL, names.volume]


def prepare_volume_command(names: Names) -> list[str]:
    """The command that gives Postgres's user the volume and its archive folder, in a container gone at once."""
    owned_by_postgres = ["install", "-d", "-o", "postgres", "-g", "postgres", "/drill", ARCHIVE]
    return ["docker", "run", "--rm", "--pull=never", "-v", f"{names.volume}:/drill", IMAGE, *owned_by_postgres]


def _server_command(name: str, volume: str, settings: Sequence[str], environment: Sequence[str]) -> list[str]:
    """A `docker run` of Postgres 18 as container `name`, reached on a free port of 127.0.0.1 only."""
    words = ["docker", "run", "-d", "--pull=never", "--name", name, "--label", LABEL, "-v", f"{volume}:/drill"]
    words += [word for each in environment for word in ("-e", each)]
    words += ["-p", "127.0.0.1::5432", IMAGE, "postgres"]
    return words + [word for each in settings for word in ("-c", each)]


def primary_command(names: Names, superuser_password: str) -> list[str]:
    """The command that starts the primary: WAL archived into the volume, commit times kept."""
    settings = [
        "wal_level=replica",
        "archive_mode=on",
        f"archive_timeout={ARCHIVE_TIMEOUT_S}",
        f"archive_command={ARCHIVE_COMMAND}",
        "track_commit_timestamp=on",  # gives the time of the last change before the mistake
    ]
    return _server_command(names.primary, names.volume, settings, [f"POSTGRES_PASSWORD={superuser_password}"])


def restored_command(names: Names, target: datetime) -> list[str]:
    """The command that starts the scratch server from the base backup, recovering to `target`, then promoting."""
    settings = [
        f"restore_command={RESTORE_COMMAND}",
        f"recovery_target_time={target.isoformat()}",
        "recovery_target_action=promote",
    ]
    return _server_command(names.restored, names.volume, settings, [f"PGDATA={BACKUP}"])


def base_backup_command(names: Names) -> list[str]:
    """The command that takes the base backup into the volume, with the WAL it needs to be consistent."""
    backup = ["pg_basebackup", "-U", "postgres", "-D", BACKUP, "-X", "stream", "--checkpoint=fast"]
    return ["docker", "exec", "-u", "postgres", names.primary, *backup]


def recovery_signal_command(names: Names) -> list[str]:
    """The command that marks the base backup to recover from the archive when a server starts on it."""
    return ["docker", "exec", "-u", "postgres", names.primary, "touch", f"{BACKUP}/recovery.signal"]


def port_command(container: str) -> list[str]:
    """The command that says which port of this machine reaches the container's Postgres."""
    return ["docker", "port", container, "5432/tcp"]


def cleanup_commands(names: Names) -> list[list[str]]:
    """The commands that remove the drill's containers, with their anonymous volumes, then its volume."""
    return [
        ["docker", "rm", "-f", "-v", names.primary, names.restored],
        ["docker", "volume", "rm", "-f", names.volume],
    ]


def published_port(output: str) -> int:
    """The port in `docker port`'s output, such as 127.0.0.1:32768; raises DrillError when there is none."""
    lines = output.split()
    if not lines:
        raise DrillError("Docker published no port for Postgres")
    return int(lines[0].rsplit(":", 1)[1])


def superuser_url(port: int, passwords: Passwords, database: str = "postgres") -> str:
    """The address of `database` on the server at `port`, as Postgres's superuser."""
    return f"postgresql://postgres:{passwords.superuser}@127.0.0.1:{port}/{database}"


def product_urls(port: int, passwords: Passwords) -> tuple[str, str]:
    """The owner user's and the app user's addresses of the product's database, as docs/deploy.md names them."""
    return (
        f"postgresql://fcon:{passwords.owner}@127.0.0.1:{port}/fcon",
        f"postgresql://fcon_app:{passwords.app}@127.0.0.1:{port}/fcon",
    )


def one_time_sql(passwords: Passwords) -> list[sql.SQL | sql.Composed]:
    """The administrator's one-time SQL of docs/deploy.md: the owner user, the app user and the database."""
    return [
        sql.SQL("CREATE ROLE fcon LOGIN PASSWORD {}").format(sql.Literal(passwords.owner)),
        sql.SQL("CREATE ROLE fcon_app LOGIN PASSWORD {}").format(sql.Literal(passwords.app)),
        sql.SQL("CREATE DATABASE fcon OWNER fcon"),
    ]


def fcon_env(base: Mapping[str, str], owner_url: str, app_url: str) -> dict[str, str]:
    """The product's settings for the drill's database: `base` without its own FCON_ settings, plus the drill's."""
    kept = {name: value for name, value in base.items() if not name.startswith("FCON_")}
    return kept | {
        "FCON_MIGRATION_DATABASE_URL": owner_url,
        "FCON_DATABASE_URL": app_url,
        "FCON_SECRET_KEY": secrets.token_urlsafe(32),
        "FCON_LOG_FORMAT": "json",
    }


def fcon_command(*words: str) -> list[str]:
    """The workspace's `fcon` with `words`, run by this Python, as the server's own tests run it."""
    return [sys.executable, "-m", "fcon_cli", *words]


def wait_until(condition: Callable[[], bool], what: str, pace: Pace, timeout_s: float = WAIT_S) -> None:
    """Returns once `condition` holds; raises DrillError, saying `what` it waited for, after `timeout_s`."""
    deadline = pace.elapsed() + timeout_s
    while not condition():
        if pace.elapsed() >= deadline:
            raise DrillError(f"gave up after {timeout_s:g} s waiting until {what}")
        pace.pause(0.2)


def answer(url: str, query: LiteralString) -> Any:
    """The first column of the first row `query` gives on `url`; None while the server can't be reached."""
    try:
        with psycopg.connect(url, autocommit=True, connect_timeout=2) as connection:
            row = connection.execute(query).fetchone()
    except psycopg.OperationalError:
        return None
    return None if row is None else row[0]


def required[T](value: T | None, what: str) -> T:
    """`value`, which the drill needs to go on; raises DrillError saying `what` it could not read when it is None."""
    if value is None:
        raise DrillError(f"could not read {what}: the server did not answer")
    return value


def is_archived(last_archived: str | None, segment: str) -> bool:
    """Whether the archiver's last archived file shows `segment` archived; a .backup or .history file never does."""
    return last_archived is not None and len(last_archived) == SEGMENT_NAME_LENGTH and last_archived >= segment


def with_logs(error: DrillError, container: str, run: Run) -> DrillError:
    """`error` with the container's last log lines added, which say why a server did not come up."""
    lines = run(["docker", "logs", "--tail", "5", container]).strip()
    return DrillError(f"{error}; its last log lines:\n{lines}")


def run_command(
    args: Sequence[str], env: Mapping[str, str] | None = None, stdin: str = "", cwd: Path | None = None
) -> str:
    """Runs a command to its end and gives its output; raises DrillError with its last error line when it fails."""
    done = subprocess.run(  # noqa: S603 - the drill's own commands, never a typed string
        list(args), input=stdin, capture_output=True, text=True, env=env, cwd=cwd, check=False, timeout=WAIT_S
    )
    if done.returncode != 0:
        said = (done.stderr.strip().splitlines() or ["no error output"])[-1]
        raise DrillError(f"`{' '.join(args[:3])}` failed with exit code {done.returncode}: {said}")
    return done.stdout


def remove_drill_objects(names: Names, run: Run) -> None:
    """Removes the drill's containers and volume, whichever of them were made."""
    for command in cleanup_commands(names):
        # An object never made, as when the drill failed early, or Docker missing or stuck: the next removal still runs.
        with contextlib.suppress(DrillError, OSError, subprocess.SubprocessError):
            run(command)


def free_port() -> int:
    """A port on 127.0.0.1 that nothing listens on right now, for the product's server."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _log_end(log: Path) -> str:
    """The last lines of the server's log, or a note that there are none."""
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.exists() else []
    return "\n".join(lines[-5:]) or "(empty)"


def server_answer(server: subprocess.Popen[bytes], base_url: str, log: Path) -> Mapping[str, Any] | None:
    """What the server's /readyz answers, or None while it does not listen; raises DrillError once it stopped."""
    if (code := server.poll()) is not None:
        raise DrillError(f"fcon server stopped with exit code {code}; its log ends:\n{_log_end(log)}")
    try:
        with urllib.request.urlopen(f"{base_url}/readyz", timeout=2) as response:  # noqa: S310 - our own local server
            return json.loads(response.read())
    except urllib.error.HTTPError as refused:  # 503 while not ready: its body says so
        with refused:
            return json.loads(refused.read())
    except OSError:
        return None


@contextlib.contextmanager
def running_server(env: Mapping[str, str], workdir: Path) -> Generator[tuple[subprocess.Popen[bytes], str, Path]]:
    """`fcon server` on a free port of 127.0.0.1, in `workdir` (no .env), logging there; stopped when the block ends."""
    port, log = free_port(), workdir / "server.log"
    with log.open("wb") as output:
        server = subprocess.Popen(  # noqa: S603 - the workspace's own fcon
            fcon_command("server", "--host", "127.0.0.1", "--port", str(port)),
            cwd=workdir,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        yield server, f"http://127.0.0.1:{port}", log
    finally:
        server.terminate()
        server.wait(timeout=30)


@dataclass
class Drill:
    """One run of the drill: its names, passwords, users, the commands it runs and how it keeps time."""

    names: Names
    workdir: Path
    run: Run = run_command
    pace: Pace = field(default_factory=Pace)
    passwords: Passwords = field(default_factory=new_passwords)
    users: Users = DRILL_USERS

    def fcon(self, env: Mapping[str, str], *words: str, stdin: str = "") -> str:
        """Runs the workspace's `fcon` with `words` and the settings `env`, in the drill's folder (no .env).

        Through `run_command` itself, not `run`: the product's commands need settings and a folder, Docker's don't.
        """
        return run_command(fcon_command(*words), env=env, stdin=stdin, cwd=self.workdir)

    def start_server(self, command: list[str], container: str) -> int:
        """Starts a Postgres container with `command` and gives the port of this machine that reaches it."""
        self.run(command)
        return published_port(self.run(port_command(container)))

    def wait_answering(self, port: int, container: str) -> None:
        """Waits until the server at `port` takes connections and is out of recovery; names its last log lines if not."""
        url = superuser_url(port, self.passwords)
        try:
            wait_until(lambda: answer(url, "SELECT NOT pg_is_in_recovery()") is True, f"{container} is up", self.pace)
        except DrillError as err:
            raise with_logs(err, container, self.run) from err

    def start_primary(self) -> int:
        """Makes the volume and starts the primary, archiving its WAL; gives its port once it takes connections."""
        self.run(volume_command(self.names))
        self.run(prepare_volume_command(self.names))
        port = self.start_server(primary_command(self.names, self.passwords.superuser), self.names.primary)
        self.wait_answering(port, self.names.primary)
        return port

    def make_product_database(self, port: int) -> dict[str, str]:
        """Runs the one-time SQL and `fcon db upgrade`; gives the product's settings for that database."""
        with psycopg.connect(superuser_url(port, self.passwords), autocommit=True) as connection:
            for statement in one_time_sql(self.passwords):
                connection.execute(statement)
        env = fcon_env(os.environ, *product_urls(port, self.passwords))
        self.fcon(env, "db", "upgrade")
        return env

    def add_users(self, env: Mapping[str, str], names: Sequence[str]) -> None:
        """Adds each user with `fcon users add`, its password on stdin; the first user of all is an administrator."""
        for name in names:
            self.fcon(env, "users", "add", name, stdin=f"{secrets.token_hex(16)}\n")

    def delete_users(self, port: int, names: Sequence[str]) -> None:
        """The mistake: deletes the users by hand, as the owner user, outside the product."""
        owner_url, _ = product_urls(port, self.passwords)
        with psycopg.connect(owner_url, autocommit=True) as connection:
            connection.execute('DELETE FROM fcon."user" WHERE name = ANY(%s)', (list(names),))

    def wait_archived(self, port: int) -> None:
        """Waits until the archive holds the WAL written so far, the mistake's included."""
        url = superuser_url(port, self.passwords)
        segment = required(answer(url, "SELECT pg_walfile_name(pg_current_wal_lsn())"), "the current WAL segment")
        last = "SELECT last_archived_wal FROM pg_stat_archiver"
        wait_until(lambda: is_archived(answer(url, last), segment), f"WAL segment {segment} is archived", self.pace)

    def restored_users(self, port: int) -> frozenset[str]:
        """The user names the restored database holds."""
        owner_url, _ = product_urls(port, self.passwords)
        with psycopg.connect(owner_url) as connection:
            return frozenset(str(row[0]) for row in connection.execute('SELECT name FROM fcon."user"'))

    def wait_ready(self, env: Mapping[str, str]) -> Mapping[str, Any]:
        """Starts `fcon server` on the restored database and gives /readyz's answer once it says ready."""
        with running_server(env, self.workdir) as (server, base_url, log):
            answers: list[Mapping[str, Any]] = []

            def is_ready() -> bool:
                """Whether /readyz now says ready, keeping its answer."""
                found = server_answer(server, base_url, log)
                answers.append(found or {})
                return found is not None and found.get("status") == "ready"

            wait_until(is_ready, "fcon server's /readyz says ready", self.pace)
            return answers[-1]


def _backed_up(drill: Drill, timer: Timer) -> tuple[int, dict[str, str]]:
    """The primary started, the product's database made, users added and a base backup taken; its port and settings."""
    with timer.step(f"start a Postgres 18 that archives its WAL (archive_timeout {ARCHIVE_TIMEOUT_S} s)"):
        port = drill.start_primary()
    with timer.step("make the product's database (one-time SQL) and fcon db upgrade"):
        env = drill.make_product_database(port)
    with timer.step("add users with fcon users add"):
        drill.add_users(env, drill.users.before_backup)
    with timer.step("take a base backup (pg_basebackup)"):
        drill.run(base_backup_command(drill.names))
    return port, env


def _damaged(drill: Drill, timer: Timer, port: int, env: Mapping[str, str]) -> tuple[datetime, datetime]:
    """Users added after the backup, the point noted, the mistake made and archived; the last change and the point."""
    url = superuser_url(port, drill.passwords, "fcon")
    with timer.step("add more users after the base backup"):
        drill.add_users(env, drill.users.after_backup)
        last_change = required(
            answer(url, 'SELECT max(pg_xact_commit_timestamp(xmin)) FROM fcon."user"'), "the last change's time"
        )
        point = required(answer(url, "SELECT clock_timestamp()"), "the restore point")
    with timer.step("the mistake: delete users by hand, then add one more"):
        drill.delete_users(port, drill.users.deleted)
        drill.add_users(env, drill.users.after_mistake)
    with timer.step("wait until the WAL past the mistake is archived"):
        drill.wait_archived(port)
    return last_change, point


def _restored(drill: Drill, timer: Timer, point: datetime) -> list[Check]:
    """The scratch server restored to `point`, checked with fcon db status and fcon server; the checks."""
    with timer.step("start a scratch Postgres from the base backup, recovering to the point", is_restore=True):
        drill.run(recovery_signal_command(drill.names))
        port = drill.start_server(restored_command(drill.names, point), drill.names.restored)
    with timer.step("wait until it has recovered and is promoted", is_restore=True):
        drill.wait_answering(port, drill.names.restored)
    env = fcon_env(os.environ, *product_urls(port, drill.passwords))
    with timer.step("fcon db status on the restored database", is_restore=True):
        status = drill.fcon(env, "db", "status")
    with timer.step("start fcon server on it and wait for /readyz", is_restore=True):
        ready = drill.wait_ready(env)
    with timer.step("read the users the restored database holds"):
        found = drill.restored_users(port)
    return [status_check(status), readiness_check(ready), *data_checks(drill.users, found)]


def rehearse(names: Names) -> Report:
    """Runs the whole drill with Docker under `names`, in a folder of its own, and reports it.

    Its containers and volume are left for the caller to remove (`remove_drill_objects`), whatever happens.
    """
    with tempfile.TemporaryDirectory(prefix="fcon-restore-drill-") as folder:
        drill, timer = Drill(names, Path(folder)), Timer(Pace())
        port, env = _backed_up(drill, timer)
        last_change, point = _damaged(drill, timer, port, env)
        checks = _restored(drill, timer, point)
    return Report(tuple(timer.steps), last_change, point, tuple(checks), ARCHIVE_TIMEOUT_S)


def main(argv: Sequence[str], drill: Callable[[Names], Report] = rehearse, run: Run = run_command) -> int:
    """Runs the drill and prints its report; 0 when every check passed, 1 when one failed, 2 when it could not finish.

    The drill's containers and volume are removed through `run` whatever happens, Ctrl+C included (exit code 130).
    """
    parser = argparse.ArgumentParser(prog="restore_drill.py", description="Rehearse a restore to a point in time.")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    names = new_names()
    try:
        report = drill(names)
    except DrillError as problem:
        print(f"restore_drill.py: {problem}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("restore_drill.py: stopped; its containers and volume are removed.", file=sys.stderr)
        return 130
    finally:
        remove_drill_objects(names, run)
    print(report_json(report) if args.json else format_report(report))
    return 0 if report.passed else 1


if __name__ == "__main__":  # pragma: no cover - the command a person runs; main() is tested
    sys.exit(main(sys.argv[1:]))
