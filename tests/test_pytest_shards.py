"""`scripts/pytest_shards.py`: the Python test suite's files shared out among parallel CI jobs (#193)."""

import json
from pathlib import Path

import pytest
import pytest_shards


def test_files_are_balanced_by_their_seconds_not_their_count():
    seconds = {"long.py": 100, "a.py": 40, "b.py": 30, "c.py": 30}
    shards = pytest_shards.assign(["a.py", "b.py", "c.py", "long.py"], seconds, 2)
    assert shards == [["long.py"], ["a.py", "b.py", "c.py"]]


def test_several_new_files_do_not_all_land_on_one_shard():
    shards = pytest_shards.assign(["x.py", "y.py"], {}, 2)
    assert sorted(len(shard) for shard in shards) == [1, 1]


def make_project(root: Path) -> None:
    """A project with two test folders in its testpaths, and a test file outside them."""
    (root / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["one", "two"]\n', encoding="utf-8")
    for name in ("one/test_a.py", "one/deep/b_test.py", "one/helper.py", "two/test_c.py", "elsewhere/test_d.py"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("", encoding="utf-8")


def test_the_test_files_are_those_under_the_testpaths(tmp_path: Path):
    make_project(tmp_path)
    assert pytest_shards.test_files(tmp_path) == ["one/deep/b_test.py", "one/test_a.py", "two/test_c.py"]


def test_every_test_file_of_this_repo_runs_on_exactly_one_shard():
    files = pytest_shards.test_files()
    shards = pytest_shards.assign(files, {}, 4)
    assert "tests/test_pytest_shards.py" in files
    assert sorted(name for shard in shards for name in shard) == files


LOG_LINES = [
    "Tests (shard 1/2)\tRun\t2026-12-24T14:53:49.0000000Z ===== test session starts =====",
    "Tests (shard 1/2)\tRun\t2026-12-24T14:53:50.0000000Z collected 9 items",
    "Tests (shard 1/2)\tRun\t2026-12-24T14:53:52.0000000Z one/test_a.py ^[[32m.^[[0m^[[32m.^[[0m",
    "Tests (shard 2/2)\tRun\t2026-12-24T14:53:52.4000000Z collected 4 items",
    "Tests (shard 2/2)\tRun\t2026-12-24T14:53:52.5000000Z two/test_c.py \x1b[32m.\x1b[0m",
    "Tests (shard 1/2)\tRun\t2026-12-24T14:53:55.0000000Z ^[[0m^[[32m.^[[0m            [ 50%]",
    "Tests (shard 1/2)\tRun\t2026-12-24T14:53:55.5000000Z one/deep/b_test.py .",
    "Tests (shard 2/2)\tRun\t2026-12-24T14:54:00.0000000Z ______ coverage: platform linux ______",
    "Tests (shard 1/2)\tRun\t2026-12-24T14:53:56.0000000Z ^[[32m===== 3 passed in 6.00s =====^[[0m",
    "Tests (shard 2/2)\tRun\t2026-12-24T14:54:01.0000000Z packages/x/src/x/y.py     10      2      4      1    75%   3-4",
    "Tests (windows-latest, no database)\tRun\t2026-12-24T14:53:40.0000000Z collected 9 items",
    "Tests (windows-latest, no database)\tRun\t2026-12-24T14:54:40.0000000Z one/test_a.py ..",
    "a line that is not from a job",
]


def test_each_line_of_the_linux_tests_jobs_progress_counts_for_its_test_file_since_the_line_before():
    seconds = pytest_shards.seconds_from_log("\n".join(LOG_LINES))
    assert seconds == {"one/deep/b_test.py": 0.5, "one/test_a.py": 5.0, "two/test_c.py": 0.1}


def test_the_refresh_writes_the_seconds_file_in_utf8(tmp_path: Path):
    log = tmp_path / "run.log"
    log.write_text("\n".join(LOG_LINES), encoding="utf-8")
    out = tmp_path / "pytest-file-seconds.json"
    assert pytest_shards.main(["--refresh", str(log)], out) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["one/test_a.py"] == 5.0


def test_a_log_saved_by_windows_powershell_in_utf16_is_read(tmp_path: Path):
    log = tmp_path / "run.log"
    log.write_text("\n".join(LOG_LINES), encoding="utf-16")
    out = tmp_path / "pytest-file-seconds.json"
    assert pytest_shards.main(["--refresh", str(log)], out) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["one/test_a.py"] == 5.0


def test_a_log_with_no_tests_job_leaves_the_seconds_file_as_it_was(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    log = tmp_path / "run.log"
    log.write_text("Checks\tRun\t2026-12-24T14:53:50.0000000Z All checks passed!", encoding="utf-8")
    out = tmp_path / "pytest-file-seconds.json"
    out.write_text('{"one/test_a.py": 5.0}\n', encoding="utf-8")
    assert pytest_shards.main(["--refresh", str(log)], out) == 1
    assert out.read_text(encoding="utf-8") == '{"one/test_a.py": 5.0}\n'
    assert "merge-queue run" in capsys.readouterr().err


def test_a_shard_prints_its_test_files_one_per_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    make_project(tmp_path)
    seconds = tmp_path / "seconds.json"
    seconds.write_text(json.dumps({"one/test_a.py": 50}), encoding="utf-8")
    assert pytest_shards.main(["1/2"], seconds, tmp_path) == 0
    assert capsys.readouterr().out == "one/test_a.py\n"
    assert pytest_shards.main(["2/2"], seconds, tmp_path) == 0
    assert capsys.readouterr().out == "one/deep/b_test.py\ntwo/test_c.py\n"


@pytest.mark.parametrize("argv", [["5/4"], [], ["--refresh"], ["1/4", "2/4"]])
def test_anything_else_is_refused_with_how_to_call_it(argv: list[str], capsys: pytest.CaptureFixture[str]):
    assert pytest_shards.main(argv) == 2
    assert capsys.readouterr().err
