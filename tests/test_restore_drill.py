"""`scripts/restore_drill.py`: the rehearsed restore to a point in time (R15.5, #128).

The pure parts are tested with values: command lines, settings, timing and waiting. Docker sits
behind `run`, which a test fakes; the checks and the report have tests of their own
(test_restore_report.py). The last test runs the
whole drill for real, with Docker and the image postgres:18: it is marked `docker`, and fails,
never skips, without them.
"""

import http.server
import json
import subprocess
import sys
import threading
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import restore_drill
from restore_drill import DrillError, Names, Pace, Timer
from restore_report import Check, Report, Step

NAMES = Names("fcon-drill-0a1b2c3d")
POINT = datetime(2026, 12, 27, 10, 0, 1, 250000, tzinfo=UTC)


class FakeClock:
    """Elapsed seconds that move only when the drill pauses, or when a test says."""

    def __init__(self) -> None:
        self.now = 0.0

    def elapsed(self) -> float:
        return self.now

    def pause(self, seconds: float) -> None:
        self.now += seconds


class FakeRun:
    """Records each command it is given; fails those whose first words a test names."""

    def __init__(self, failing: Sequence[str] = (), output: str = "") -> None:
        self.commands: list[list[str]] = []
        self.failing = failing
        self.output = output

    def __call__(self, args: Sequence[str]) -> str:
        self.commands.append(list(args))
        if " ".join(args).startswith(tuple(self.failing)):
            raise DrillError(f"{args[1]} failed")
        return self.output


def _report(*, passed: bool = True) -> Report:
    return Report(
        steps=(Step("start a Postgres", 3.25, is_restore=False), Step("restore", 4.5, is_restore=True)),
        last_change_at=POINT - timedelta(seconds=0.75),
        restore_point=POINT,
        checks=(Check("users are back", passed=passed, detail="2 of 2 there"),),
        archive_timeout_s=10,
    )


# The names of the drill's own Docker objects


def test_each_run_has_names_of_its_own():
    assert restore_drill.new_names() != restore_drill.new_names()


def test_the_names_say_what_each_object_is():
    assert (NAMES.primary, NAMES.restored, NAMES.volume) == (
        "fcon-drill-0a1b2c3d-primary",
        "fcon-drill-0a1b2c3d-restored",
        "fcon-drill-0a1b2c3d",
    )


# Command lines


def test_the_volume_is_made_with_the_drills_label():
    assert restore_drill.volume_command(NAMES) == [
        "docker",
        "volume",
        "create",
        "--label",
        "fcon-restore-drill",
        "fcon-drill-0a1b2c3d",
    ]


def test_the_volume_gives_postgres_its_archive_folder():
    command = restore_drill.prepare_volume_command(NAMES)

    assert command[-8:] == ["install", "-d", "-o", "postgres", "-g", "postgres", "/drill", "/drill/archive"]
    assert "--pull=never" in command
    assert "--rm" in command


def test_the_primary_archives_its_wal_within_the_drills_timeout():
    command = restore_drill.primary_command(NAMES, "pw")

    settings = [command[index + 1] for index, word in enumerate(command) if word == "-c"]
    assert settings == [
        "wal_level=replica",
        "archive_mode=on",
        "archive_timeout=10",
        (
            "archive_command=test ! -f /drill/archive/%f && cp %p /drill/archive/%f.part"
            " && mv /drill/archive/%f.part /drill/archive/%f"
        ),
        "track_commit_timestamp=on",
    ]


def test_the_primary_is_reached_only_from_this_machine():
    command = restore_drill.primary_command(NAMES, "pw")

    assert command[command.index("-p") + 1] == "127.0.0.1::5432"


def test_the_restored_server_recovers_to_the_point_then_promotes():
    command = restore_drill.restored_command(NAMES, POINT)

    settings = [command[index + 1] for index, word in enumerate(command) if word == "-c"]
    assert settings == [
        "restore_command=cp /drill/archive/%f %p",
        "recovery_target_time=2026-12-27T10:00:01.250000+00:00",
        "recovery_target_action=promote",
    ]


def test_the_restored_server_starts_from_the_base_backup():
    command = restore_drill.restored_command(NAMES, POINT)

    assert "PGDATA=/drill/backup" in command
    assert "fcon-drill-0a1b2c3d:/drill" in command


def test_the_base_backup_streams_the_wal_it_needs():
    assert restore_drill.base_backup_command(NAMES)[-8:] == [
        "pg_basebackup",
        "-U",
        "postgres",
        "-D",
        "/drill/backup",
        "-X",
        "stream",
        "--checkpoint=fast",
    ]


def test_the_backup_is_marked_to_recover():
    assert restore_drill.recovery_signal_command(NAMES)[-2:] == ["touch", "/drill/backup/recovery.signal"]


def test_the_port_docker_published_is_read():
    assert restore_drill.published_port("127.0.0.1:32768\n") == 32768


def test_a_port_docker_did_not_publish_is_refused():
    with pytest.raises(DrillError, match="no port"):
        restore_drill.published_port("")


# The product's settings


def test_the_addresses_follow_the_one_time_sql():
    owner, app = restore_drill.product_urls(5544, restore_drill.Passwords("s", "o", "a"))

    assert owner == "postgresql://fcon:o@127.0.0.1:5544/fcon"
    assert app == "postgresql://fcon_app:a@127.0.0.1:5544/fcon"


def test_the_product_runs_with_the_drills_database_and_no_other_fcon_setting():
    env = restore_drill.fcon_env({"PATH": "/bin", "FCON_DATABASE_URL": "elsewhere", "FCON_PORT": "1"}, "owner", "app")

    assert env == {
        "PATH": "/bin",
        "FCON_MIGRATION_DATABASE_URL": "owner",
        "FCON_DATABASE_URL": "app",
        "FCON_SECRET_KEY": env["FCON_SECRET_KEY"],
        "FCON_LOG_FORMAT": "json",
    }
    assert len(env["FCON_SECRET_KEY"]) >= 32


def test_the_one_time_sql_makes_the_owner_the_app_user_and_the_database():
    statements = [each.as_string() for each in restore_drill.one_time_sql(restore_drill.Passwords("s", "o", "a"))]

    assert statements == [
        "CREATE ROLE fcon LOGIN PASSWORD 'o'",
        "CREATE ROLE fcon_app LOGIN PASSWORD 'a'",
        "CREATE DATABASE fcon OWNER fcon",
    ]


def test_the_product_commands_run_the_workspaces_fcon():
    assert restore_drill.fcon_command("db", "status") == [sys.executable, "-m", "fcon_cli", "db", "status"]


# Timing and waiting


def test_each_step_is_timed_in_order():
    clock = FakeClock()
    timer = Timer(Pace(clock.elapsed, clock.pause))

    with timer.step("first"):
        clock.now += 2.5
    with timer.step("second", is_restore=True):
        clock.now += 1.0

    assert timer.steps == [Step("first", 2.5, is_restore=False), Step("second", 1.0, is_restore=True)]


def test_each_step_is_announced_as_it_starts(capsys: pytest.CaptureFixture[str]):
    clock = FakeClock()

    with Timer(Pace(clock.elapsed, clock.pause)).step("take a base backup"):
        pass

    assert capsys.readouterr().err == "- take a base backup\n"


@pytest.mark.parametrize("error", [DrillError("refused"), OSError("refused"), subprocess.TimeoutExpired("x", 1)])
def test_a_failing_step_is_named(error: Exception):
    clock = FakeClock()

    with (
        pytest.raises(DrillError, match="take a base backup failed: "),
        Timer(Pace(clock.elapsed, clock.pause)).step("take a base backup"),
    ):
        raise error


def test_a_wait_ends_once_its_condition_holds():
    clock = FakeClock()
    answers = iter([False, False, True])

    restore_drill.wait_until(lambda: next(answers), "it is up", Pace(clock.elapsed, clock.pause))

    assert clock.now == pytest.approx(0.4)


def test_a_wait_gives_up_saying_what_it_waited_for():
    clock = FakeClock()

    with pytest.raises(DrillError, match="gave up after 3 s waiting until it is up"):
        restore_drill.wait_until(lambda: False, "it is up", Pace(clock.elapsed, clock.pause), timeout_s=3)


def test_an_unreachable_server_gives_no_answer(free_port: int):
    assert restore_drill.answer(f"postgresql://x:y@127.0.0.1:{free_port}/x", "SELECT 1") is None


@pytest.mark.parametrize(
    ("last", "expected"),
    [
        (None, False),
        ("000000010000000000000002", False),
        ("000000010000000000000003.00000028.backup", False),
        ("000000010000000000000003", True),
        ("000000010000000000000004", True),
    ],
)
def test_a_segment_counts_as_archived_once_it_or_a_later_one_is(last: str | None, expected: bool):
    assert restore_drill.is_archived(last, "000000010000000000000003") is expected


def test_a_failed_wait_brings_the_servers_last_log_lines():
    run = FakeRun(output="FATAL:  recovery ended before configured recovery target was reached\n")

    error = restore_drill.with_logs(DrillError("gave up"), "fcon-drill-x-restored", run)

    assert (
        str(error)
        == "gave up; its last log lines:\nFATAL:  recovery ended before configured recovery target was reached"
    )
    assert run.commands == [["docker", "logs", "--tail", "5", "fcon-drill-x-restored"]]


def test_a_server_that_stopped_stops_the_wait(tmp_path: Path):
    log = tmp_path / "server.log"
    log.write_text("first\nlast\n", encoding="utf-8")
    stopped = subprocess.Popen([sys.executable, "-c", "raise SystemExit(2)"])
    stopped.wait()

    with pytest.raises(DrillError, match="fcon server stopped with exit code 2; its log ends:\nfirst\nlast"):
        restore_drill.server_answer(stopped, "http://127.0.0.1:9", log)


def test_a_server_not_listening_yet_gives_no_answer(running: subprocess.Popen[bytes], tmp_path: Path, free_port: int):
    assert restore_drill.server_answer(running, f"http://127.0.0.1:{free_port}", tmp_path / "log") is None


class _ReadinessServer(http.server.HTTPServer):
    """A stand-in for `fcon server`'s /readyz, answering with the status code a test sets."""

    status = 200


class _Readiness(http.server.BaseHTTPRequestHandler):
    """Answers /readyz with the status code of the server it belongs to."""

    def do_GET(self) -> None:
        assert isinstance(self.server, _ReadinessServer)
        status = self.server.status
        body = json.dumps({"status": "ready" if status == 200 else "not ready"}).encode()
        self.send_response(status)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass  # quiet: the test reads the answer, not the log


@pytest.fixture
def readyz() -> Iterator[_ReadinessServer]:
    server = _ReadinessServer(("127.0.0.1", 0), _Readiness)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def running() -> Iterator[subprocess.Popen[bytes]]:
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    yield process
    process.kill()
    process.wait()


@pytest.mark.parametrize(("status", "said"), [(200, "ready"), (503, "not ready")])
def test_the_servers_readiness_answer_is_read(
    readyz: _ReadinessServer, running: subprocess.Popen[bytes], tmp_path: Path, status: int, said: str
):
    readyz.status = status
    base_url = f"http://127.0.0.1:{readyz.server_address[1]}"

    assert restore_drill.server_answer(running, base_url, tmp_path / "log") == {"status": said}


def _no_answer(url: str, query: str) -> None:
    """What `answer` gives while the server can't be reached."""


def test_a_postgres_that_never_comes_up_is_named_with_its_last_log_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # No real connections: a refused one takes about 2 s on Windows, and the wait makes 600 of them.
    monkeypatch.setattr(restore_drill, "answer", _no_answer)
    clock = FakeClock()
    run = FakeRun(output="FATAL:  recovery ended before configured recovery target was reached\n")
    drill = restore_drill.Drill(NAMES, tmp_path, run=run, pace=Pace(clock.elapsed, clock.pause))

    with pytest.raises(DrillError, match="waiting until scratch is up; its last log lines:\nFATAL:  recovery ended"):
        drill.wait_answering(5432, "scratch")


# Running commands


def test_a_command_gives_its_output():
    assert restore_drill.run_command([sys.executable, "-c", "print('out')"]) == "out\n"


def test_a_command_reads_what_it_is_given():
    assert restore_drill.run_command([sys.executable, "-c", "print(input())"], stdin="typed\n") == "typed\n"


def test_a_failing_command_says_its_last_error_line():
    script = "import sys; sys.stderr.write('first\\nlast\\n'); sys.exit(3)"

    with pytest.raises(DrillError, match="failed with exit code 3: last"):
        restore_drill.run_command([sys.executable, "-c", script])


def test_the_drills_objects_are_removed_even_when_one_was_never_made():
    run = FakeRun(failing=["docker rm"])

    restore_drill.remove_drill_objects(NAMES, run)

    assert run.commands == [
        ["docker", "rm", "-f", "-v", "fcon-drill-0a1b2c3d-primary", "fcon-drill-0a1b2c3d-restored"],
        ["docker", "volume", "rm", "-f", "fcon-drill-0a1b2c3d"],
    ]


@pytest.mark.parametrize("error", [FileNotFoundError("docker"), subprocess.TimeoutExpired("docker", 120)])
def test_the_removal_goes_on_when_docker_cannot_be_run(error: Exception):
    commands: list[list[str]] = []

    def cannot_run(args: Sequence[str]) -> str:
        commands.append(list(args))
        raise error

    restore_drill.remove_drill_objects(NAMES, cannot_run)

    assert [command[:3] for command in commands] == [["docker", "rm", "-f"], ["docker", "volume", "rm"]]


def test_a_value_the_drill_needs_is_given_back():
    assert restore_drill.required("000000010000000000000003", "the current WAL segment") == "000000010000000000000003"


def test_a_value_the_drill_could_not_read_stops_it_saying_which():
    with pytest.raises(DrillError, match="could not read the restore point: the server did not answer"):
        restore_drill.required(None, "the restore point")


# The command


def test_a_drill_whose_checks_pass_exits_0(capsys: pytest.CaptureFixture[str]):
    code = restore_drill.main([], drill=lambda names: _report(), run=FakeRun())

    assert code == 0
    assert "Result: passed" in capsys.readouterr().out


def test_a_drill_with_a_failed_check_exits_1():
    assert restore_drill.main([], drill=lambda names: _report(passed=False), run=FakeRun()) == 1


def test_json_is_printed_when_asked(capsys: pytest.CaptureFixture[str]):
    restore_drill.main(["--json"], drill=lambda names: _report(), run=FakeRun())

    assert json.loads(capsys.readouterr().out)["passed"] is True


def _fails(names: Names) -> Report:
    raise DrillError("take a base backup failed: refused")


def test_a_drill_that_cannot_finish_says_why_and_exits_2(capsys: pytest.CaptureFixture[str]):
    code = restore_drill.main([], drill=_fails, run=FakeRun())

    assert code == 2
    assert capsys.readouterr().err == "restore_drill.py: take a base backup failed: refused\n"


def test_the_drills_objects_are_removed_after_a_failure():
    run = FakeRun()

    restore_drill.main([], drill=_fails, run=run)

    assert [command[:3] for command in run.commands] == [["docker", "rm", "-f"], ["docker", "volume", "rm"]]


def _interrupted(names: Names) -> Report:
    raise KeyboardInterrupt


def test_a_drill_stopped_with_ctrl_c_removes_its_objects(capsys: pytest.CaptureFixture[str]):
    run = FakeRun()

    code = restore_drill.main([], drill=_interrupted, run=run)

    assert code == 130
    assert len(run.commands) == 2
    assert "stopped" in capsys.readouterr().err


# The whole drill, for real


def _leftovers() -> str:
    containers = restore_drill.run_command(["docker", "ps", "-aq", "--filter", "label=fcon-restore-drill"])
    volumes = restore_drill.run_command(["docker", "volume", "ls", "-q", "--filter", "label=fcon-restore-drill"])
    return containers + volumes


@pytest.mark.docker
def test_the_whole_drill_passes_and_leaves_nothing_behind(capsys: pytest.CaptureFixture[str]):
    code = restore_drill.main(["--json"])

    facts = json.loads(capsys.readouterr().out)
    assert (code, [check for check in facts["checks"] if not check["passed"]]) == (0, [])
    assert _leftovers() == ""
