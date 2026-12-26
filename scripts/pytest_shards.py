"""Split the Python test suite's files into shards that take about the same time (#193).

CI runs the suite (`pytest`, the Tests job) as several parallel jobs, and the
job named Tests combines their coverage. Job i of n asks this module which test
files it runs:

    uv run scripts/pytest_shards.py 2/4

prints them, one per line. A test file stays whole, and files go to shards by
their recorded seconds, in `scripts/pytest-file-seconds.json`; a file with no
recorded time goes to the lightest shard. Every test file under the
`testpaths` of pyproject.toml runs on exactly one shard.

Refresh the recorded seconds from a merge-queue run's log, after test files are
added or grow (it rewrites pytest-file-seconds.json, in UTF-8 on every system):

    gh run view <run id> --log > run.log
    uv run scripts/pytest_shards.py --refresh run.log

A file's seconds are read from the timestamps GitHub puts on each line of
pytest's progress output: each line's time since the line before it counts for
the test file that line belongs to. Only the Linux Tests jobs' lines count.
"""

import json
import re
import sys
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path

from acceptance_shards import parse_shard

ROOT = Path(__file__).resolve().parent.parent
SECONDS_FILE = ROOT / "scripts" / "pytest-file-seconds.json"

# What a test file with no recorded time is counted as, so that several new
# files do not all land on the same shard.
UNKNOWN_SECONDS = 5.0
# `gh run view --log` lines: job name, step, then a timestamp and pytest's output.
# Only the Linux Tests jobs count: a run's log also holds the other systems' and
# the simulator's pytest output.
_TESTS_JOB = re.compile(r"^Tests(?: \(shard \d+/\d+\))?$")
_LINE = re.compile(r"^([^\t]+)\t[^\t]*\t(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?)\S* (.*)$")
# pytest's colours, written into the log either as escape codes or as a literal "^[".
_COLOUR = re.compile(r"(?:\x1b|\^\[)\[[0-9;]*m")
_FILE_START = re.compile(r"^(\S+\.py) ")
# The end of the progress output: the coverage table, a section of failures or
# the summary; not the header that opens the session.
_PROGRESS_END = re.compile(r"^(?:_{3,} |={3,} (?!test session starts))")


def test_files(root: Path = ROOT) -> list[str]:
    """Every test file under pyproject.toml's `testpaths`, relative to `root`, with forward slashes, sorted."""
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    found: set[str] = set()
    for folder in config["tool"]["pytest"]["ini_options"]["testpaths"]:
        for pattern in ("test_*.py", "*_test.py"):
            found.update(path.relative_to(root).as_posix() for path in (root / folder).rglob(pattern))
    return sorted(found)


def assign(files: Sequence[str], seconds: Mapping[str, float], count: int) -> list[list[str]]:
    """Share the test files out among `count` shards, longest first, each to the lightest shard.

    Each shard keeps the files in the order given.
    """
    loads = [0.0] * count
    shard_of: dict[str, int] = {}
    for name in sorted(files, key=lambda n: (-seconds.get(n, UNKNOWN_SECONDS), n)):
        lightest = loads.index(min(loads))
        shard_of[name] = lightest
        loads[lightest] += seconds.get(name, UNKNOWN_SECONDS)
    return [[name for name in files if shard_of[name] == shard] for shard in range(count)]


def seconds_from_log(log: str) -> dict[str, float]:
    """Seconds per test file, from a CI run's log; each job's progress output is timed apart."""
    totals: dict[str, float] = {}
    current: dict[str, str] = {}  # job -> the test file its progress output is in
    last_at: dict[str, datetime] = {}  # job -> the time of its last line
    finished: set[str] = set()  # jobs past their progress output, whose coverage table lists source files
    for line in log.splitlines():
        match = _LINE.match(line)
        if not match or not _TESTS_JOB.match(match[1]) or match[1] in finished:
            continue
        job, at, text = match[1], datetime.fromisoformat(match[2]), _COLOUR.sub("", match[3])
        since, last_at[job] = last_at.get(job), at
        if _PROGRESS_END.match(text):
            finished.add(job)
            continue
        if start := _FILE_START.match(text):
            current[job] = start[1]
        if job in current and since is not None:
            name = current[job]
            totals[name] = totals.get(name, 0.0) + (at - since).total_seconds()
    return {name: round(totals[name], 1) for name in sorted(totals)}


def _write_lines(lines: Iterable[str]) -> None:
    sys.stdout.write("".join(f"{line}\n" for line in lines))


def _read_log(path: str) -> str:
    """A saved log's text: UTF-8, or UTF-16 as Windows PowerShell 5.1's `>` writes it."""
    data = Path(path).read_bytes()
    return data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")


def _refresh(paths: Sequence[str], out: Path) -> int:
    """Write the seconds file from CI run logs; refuse, keeping the file, when they hold no Tests job."""
    seconds = seconds_from_log("\n".join(_read_log(path) for path in paths))
    if not seconds:
        sys.stderr.write(
            "no Tests job's progress in that log: name a merge-queue run's log, whose Tests shards ran"
            f" (a pull request's own run has none); {out} is unchanged\n"
        )
        return 1
    out.write_text(json.dumps(seconds, indent=2) + "\n", encoding="utf-8")
    sys.stderr.write(f"wrote {out}\n")
    return 0


def main(argv: Sequence[str], out: Path = SECONDS_FILE, root: Path = ROOT) -> int:
    """Print shard i of n's test files, or with --refresh write the seconds file from CI run logs."""
    if argv[:1] == ["--refresh"] and argv[1:]:
        return _refresh(argv[1:], out)
    if len(argv) == 1:
        try:
            index, count = parse_shard(argv[0])
        except ValueError as problem:
            sys.stderr.write(f"{problem}\n")
            return 2
        seconds = json.loads(out.read_text(encoding="utf-8"))
        _write_lines(assign(test_files(root), seconds, count)[index - 1])
        return 0
    sys.stderr.write("usage: pytest_shards.py i/n, or pytest_shards.py --refresh run.log [run.log ...]\n")
    return 2


if __name__ == "__main__":  # pragma: no cover - the command a person runs; main() is tested
    sys.exit(main(sys.argv[1:]))
