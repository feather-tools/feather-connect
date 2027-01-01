"""What a load run found: each speed beside its target and the last runs, and whether one is too slow (#283).

`scripts/load_run.py` measures and hands its numbers here. A number is too slow when it misses its target in
docs/requirements.md § 9, or is 20% worse than the middle of the last 4 runs on the same kind of processor; with fewer
than 3 of those, only the target counts. A slow run's numbers are compared with later on too, so a slowdown that is accepted
stops failing after about three runs. A target the product is known to miss names its issue in `KNOWN_MISSES`: the
report says so first, and the run fails for it only when it is 20% worse than usual, if it is steady enough to tell. Plain values in, text out; nothing here reaches Docker,
a database or the network. What to do about a slow run is in docs/runbook.md, How fast is it.
"""

import json
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

WORSE = 0.2  # of the middle of the last runs: a number worse by more is too slow
COMPARED, LEAST = 4, 3  # the last runs compared with, and how few are too few to say anything


@dataclass(frozen=True)
class Speed:
    """One number a run measures: what it is, its unit, its target, and whether more of it is better."""

    title: str
    unit: str
    requirement: str
    target: float | None = None  # None for one that is only reported
    is_more_better: bool = False

    def misses(self, value: float) -> bool:
        """Whether the value is worse than the target."""
        if self.target is None:
            return False
        return value < self.target if self.is_more_better else value > self.target

    def worse_by(self, value: float, usual: float) -> float:
        """How much worse the value is than the usual one, as a share of it; below 0 when it is better."""
        return (usual - value) / usual if self.is_more_better else (value - usual) / usual


SPEEDS = {
    "first-load": Speed("First load of new records, until sealed", "records a second", "Q-02", 15_000, True),
    "arrival": Speed("Webhook to destination, 95 in 100 within", "s", "Q-01", 30),
    "answer": Speed("Webhook answered, 99 in 100 within", "ms", "Q-18", 200),
    "day": Speed("Records a day on the smallest setup", "records", "Q-03", 5_000_000, True),
    "plain": Speed("100,000 changes sent with no approval rule", "s", "#185"),
    "gated": Speed("100,000 changes sent with an approval rule", "s", "#185"),
}


@dataclass(frozen=True)
class KnownMiss:
    """A target the product is known to miss: the issue whose fix reaches it, and takes this mark out.

    `is_steady` is False for a number that varies so much from run to run until then that being worse says nothing.
    """

    issue: int
    is_steady: bool = True


KNOWN_MISSES = {  # the owner, 1-Jan-2027
    "first-load": KnownMiss(48),
    "answer": KnownMiss(148, is_steady=False),  # from 216 ms to 2.3 s on two of GitHub's machines
}


@dataclass(frozen=True)
class Measured:
    """What a run measured, with what it must share with a run it is compared with."""

    processor: str
    load: Mapping[str, Any]  # how much the run did: a changed load starts a new comparison
    values: Mapping[str, float]  # by the names of `SPEEDS`
    notes: Mapping[str, str] = field(default_factory=dict[str, str])  # more about a number, for the reader
    at: str = ""  # when the run began, in UTC; and the commit it ran on
    commit: str = ""


@dataclass(frozen=True)
class Line:
    """One number of the report: its name, its value, the usual one where there is one, and what is said of it."""

    name: str
    value: float
    usual: float | None
    verdict: str
    is_too_slow: bool


def earlier_runs(folder: Path) -> list[Measured]:
    """The runs whose JSON reports are anywhere in the folder, the newest last; a file of another shape is an error."""
    found = [json.loads(each.read_text(encoding="utf-8")) for each in folder.rglob("*.json")]
    fields = ("processor", "load", "values", "notes", "at", "commit")
    return sorted((Measured(**{name: each[name] for name in fields}) for each in found), key=lambda each: each.at)


def alike(run: Measured, earlier: Sequence[Measured]) -> list[Measured]:
    """The earlier runs this one can be compared with: the same load on the same kind of processor."""
    return [each for each in earlier if (each.processor, each.load) == (run.processor, run.load)]


def usual(name: str, run: Measured, earlier: Sequence[Measured]) -> float | None:
    """The middle of the number in the last runs like this one; None with too few of them."""
    last = [each.values[name] for each in alike(run, earlier) if name in each.values][-COMPARED:]
    return statistics.median(last) if len(last) >= LEAST else None


def _line(name: str, run: Measured, earlier: Sequence[Measured]) -> Line:
    """The number judged."""
    speed, value, middle = SPEEDS[name], run.values[name], usual(name, run, earlier)
    known = KNOWN_MISSES.get(name)
    if speed.misses(value) and known is None:
        return Line(name, value, middle, "TOO SLOW: misses its target", True)
    if speed.target is None:
        return Line(name, value, middle, "reported only", False)
    is_steady = known is None or known.is_steady
    if middle is not None and is_steady and (worse := speed.worse_by(value, middle)) > WORSE:
        return Line(name, value, middle, f"TOO SLOW: {worse:.0%} worse than usual", True)
    if known is None:
        return Line(name, value, middle, "ok", False)
    return Line(
        name, value, middle, f"{'missed, known' if speed.misses(value) else 'met, still marked'}: #{known.issue}", False
    )


def judged(run: Measured, earlier: Sequence[Measured]) -> list[Line]:
    """Each number the run measured, judged; what is missed and known comes first."""
    lines = [_line(name, run, earlier) for name in SPEEDS if name in run.values]
    return sorted(lines, key=lambda each: each.name not in KNOWN_MISSES)


def _written(value: float | None) -> str:
    """A number as a person reads it."""
    if value is None:
        return "-"
    return f"{value:,.0f}" if abs(value) >= 100 else f"{value:,.1f}"


def format_report(run: Measured, lines: Sequence[Line], earlier: Sequence[Measured]) -> str:
    """The report as text a person reads."""
    verdict = "FAIL" if any(each.is_too_slow for each in lines) else "PASS"
    text = [f"Load run of {run.at} on {run.processor}: {verdict}"]
    text.append(f"  earlier runs: {len(earlier)}, of which {len(alike(run, earlier))} can be compared with this one")
    for each in lines:
        speed = SPEEDS[each.name]
        text.append(f"  {speed.requirement:<5} {speed.title}: {_written(each.value)} {speed.unit}  {each.verdict}")
        text.append(f"        target {_written(speed.target)}, usual {_written(each.usual)}")
        if each.name in run.notes:
            text.append(f"        {run.notes[each.name]}")
    return "\n".join(text)


def report_json(run: Measured, lines: Sequence[Line]) -> str:
    """The same report as JSON, which a later run compares itself with."""
    return json.dumps(
        {
            "passed": not any(each.is_too_slow for each in lines),
            "at": run.at,
            "commit": run.commit,
            "processor": run.processor,
            "load": dict(run.load),
            "values": dict(run.values),
            "notes": dict(run.notes),
            "verdicts": {each.name: each.verdict for each in lines},
        },
        indent=2,
    )
