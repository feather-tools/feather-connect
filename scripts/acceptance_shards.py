"""Split the acceptance suite's features into shards that take about the same time (#152).

CI runs the suite as several parallel jobs; `acceptance-tests/run_acceptance.py
--shard i/n` asks this module what job i of n runs. Features go to shards by
their recorded seconds, in `acceptance-tests/feature-seconds.json`; a feature
with no recorded time goes to the lightest shard. A feature stays whole unless
it takes longer than a fair share of the suite: then its scenarios are dealt out
among as many parts as bring each under that share.

Refresh the recorded seconds from a full CI run's log, after features are added
or grow (it rewrites feature-seconds.json, in UTF-8 on every system):

    gh run view <run id> --log > run.log
    uv run scripts/acceptance_shards.py run.log

A feature's seconds are wall-clock, from the time it starts in the log to the
time the next feature starts (or the suite ends), so the hooks around each
scenario are counted too; the parts of a split feature are added up.
"""

import json
import math
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path, PurePosixPath

SECONDS_FILE = Path(__file__).resolve().parent.parent / "acceptance-tests" / "feature-seconds.json"

# What a feature with no recorded time is counted as, so that several new
# features do not all land on the same shard.
UNKNOWN_SECONDS = 60.0
# `gh run view --log` lines: job name, step, then a timestamp and behave's output.
_LINE = re.compile(r"^([^\t]+)\t[^\t]*\t(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\S* (.*)$")
_FEATURE_START = re.compile(r"^(\S+spec\.feature)\s+Feature:")
_SCENARIO = re.compile(r"^\s*Scenario(?: Outline)?:")
_SUITE_END = re.compile(r"^\d+ features? passed")


def capability_of(location: str) -> str:
    """The capability a feature file belongs to: the folder that holds its spec.feature.

    `.extracted/specs/deliveries/spec.feature` and a change's
    `.extracted/changes/x/specs/deliveries/spec.feature` both give `deliveries`.
    """
    return PurePosixPath(location.replace("\\", "/")).parent.name


def parse_shard(text: str) -> tuple[int, int]:
    """Read `i/n` (1 <= i <= n) into (i, n); refuse anything else."""
    match = re.fullmatch(r"(\d+)/(\d+)", text)
    if not match or not 1 <= int(match[1]) <= int(match[2]):
        raise ValueError(f"--shard takes i/n with 1 <= i <= n, such as 2/4, not {text!r}")
    return int(match[1]), int(match[2])


def scenario_places(location: str, text: str) -> list[str]:
    """Where each scenario of a feature file is, as behave takes it: `<file>:<line>`."""
    return [f"{location}:{number}" for number, line in enumerate(text.splitlines(), 1) if _SCENARIO.match(line)]


def assign(
    locations: Sequence[str], seconds: Mapping[str, float], count: int, places: Mapping[str, Sequence[str]]
) -> list[list[str]]:
    """Share the feature files out among `count` shards, longest first, each to the lightest shard.

    Features of the same capability (a spec and a change's delta) go together, unless the capability
    takes longer than a fair share: then it goes in parts, each some of its scenarios. `places` gives
    each file's scenarios (`scenario_places`); a file it does not name is never split.
    Each shard keeps the files, and a file's scenarios, in the order given.
    """
    groups: dict[str, list[str]] = {}
    for location in locations:
        groups.setdefault(capability_of(location), []).append(location)
    fair_share = sum(seconds.get(name, UNKNOWN_SECONDS) for name in groups) / count
    parts: list[tuple[float, list[str]]] = []  # what goes to one shard, with its seconds
    for name in sorted(groups):
        needed = seconds.get(name, UNKNOWN_SECONDS)
        split = _split(groups[name], places, math.ceil(needed / fair_share) if needed > fair_share else 1)
        parts += [(needed / len(split), part) for part in split]
    loads = [0.0] * count
    shards: list[list[str]] = [[] for _ in range(count)]
    for needed, part in sorted(parts, key=lambda each: -each[0]):
        lightest = loads.index(min(loads))
        loads[lightest] += needed
        shards[lightest] += part
    given = [place for location in locations for place in (location, *places.get(location, ()))]
    return [sorted(shard, key=given.index) for shard in shards]


def _split(files: Sequence[str], places: Mapping[str, Sequence[str]], count: int) -> list[list[str]]:
    """The files whole when `count` is 1, else their scenarios dealt out in turn among at most `count` parts."""
    scenarios = [place for file in files for place in places.get(file, [file])]
    count = min(count, len(scenarios))
    return [list(files)] if count <= 1 else [scenarios[part::count] for part in range(count)]


def seconds_from_log(log: str) -> dict[str, int]:
    """Wall-clock seconds per capability, from a CI run's log; each job's features are timed apart."""
    totals: dict[str, float] = {}
    running: dict[str, tuple[str, datetime]] = {}  # job -> the feature it is in, and since when
    for line in log.splitlines():
        match = _LINE.match(line)
        if not match:
            continue
        job, at, text = match[1], datetime.fromisoformat(match[2]), match[3]
        start, end = _FEATURE_START.match(text), _SUITE_END.match(text)
        if (start or end) and job in running:
            name, since = running.pop(job)
            totals[name] = totals.get(name, 0.0) + (at - since).total_seconds()
        if start:
            running[job] = (capability_of(start[1]), at)
    return {name: round(totals[name]) for name in sorted(totals)}


def main(argv: Sequence[str], out: Path = SECONDS_FILE) -> int:
    """Write the seconds file made from the CI run logs named on the command line."""
    if not argv:
        sys.stderr.write("name a full CI run's log: gh run view <run id> --log > run.log\n")
        return 2
    log = "\n".join(Path(path).read_text(encoding="utf-8") for path in argv)
    out.write_text(json.dumps(seconds_from_log(log), indent=2) + "\n", encoding="utf-8")
    sys.stderr.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":  # pragma: no cover - the command a person runs; main() is tested
    sys.exit(main(sys.argv[1:]))
