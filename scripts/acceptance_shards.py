"""Split the acceptance suite's features into shards that take about the same time (#152).

CI runs the suite as several parallel jobs; `acceptance-tests/run_acceptance.py
--shard i/n` asks this module which feature files job i of n runs. A feature
stays whole, and features go to shards by their recorded seconds, in
`acceptance-tests/feature-seconds.json`; a feature with no recorded time goes
to the lightest shard.

Refresh the recorded seconds from the HTML reports CI uploads, one per shard
(it rewrites feature-seconds.json, in UTF-8 on every system):

    uv run scripts/acceptance_shards.py report1.html report2.html ...
"""

import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

SECONDS_FILE = Path(__file__).resolve().parent.parent / "acceptance-tests" / "feature-seconds.json"

# What a feature with no recorded time is counted as, so that several new
# features do not all land on the same shard.
UNKNOWN_SECONDS = 60.0
_MARK = '<span class="scenario_file">'
_STEP_SECONDS = re.compile(r"\((\d+(?:\.\d+)?)s\)")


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


def assign(locations: Sequence[str], seconds: Mapping[str, float], count: int) -> list[list[str]]:
    """Share the feature files out among `count` shards, longest first, each to the lightest shard.

    Features of the same capability (a spec and a change's delta) go together.
    Each shard keeps the files in the order given.
    """
    groups: dict[str, list[str]] = {}
    for location in locations:
        groups.setdefault(capability_of(location), []).append(location)
    loads = [0.0] * count
    shard_of: dict[str, int] = {}
    for name in sorted(groups, key=lambda n: (-seconds.get(n, UNKNOWN_SECONDS), n)):
        lightest = loads.index(min(loads))
        shard_of[name] = lightest
        loads[lightest] += seconds.get(name, UNKNOWN_SECONDS)
    return [[loc for loc in locations if shard_of[capability_of(loc)] == shard] for shard in range(count)]


def seconds_from_reports(reports: Sequence[str]) -> dict[str, int]:
    """Seconds per capability, summed from the steps of behave's HTML reports."""
    totals: dict[str, float] = {}
    for report in reports:
        for chunk in report.split(_MARK)[1:]:
            name = capability_of(chunk.split(":", 1)[0])
            totals[name] = totals.get(name, 0.0) + sum(float(s) for s in _STEP_SECONDS.findall(chunk))
    return {name: round(totals[name]) for name in sorted(totals)}


def main(argv: Sequence[str], out: Path = SECONDS_FILE) -> int:
    """Write the seconds file made from the HTML reports named on the command line."""
    if not argv:
        sys.stderr.write("name one or more behave HTML reports (acceptance-tests/reports/behave-report.html)\n")
        return 2
    reports = [Path(path).read_text(encoding="utf-8") for path in argv]
    out.write_text(json.dumps(seconds_from_reports(reports), indent=2) + "\n", encoding="utf-8")
    sys.stderr.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":  # pragma: no cover - the command a person runs; main() is tested
    sys.exit(main(sys.argv[1:]))
